import asyncio
from celery import Task, shared_task
from datetime import datetime
import logging
from typing import Callable, List, Any, Awaitable, Coroutine, Optional

from app.core.utils.task_deadline import set_time_limit
from app.services.tenant import TenantService
from app.core.tenant_scope import (
    set_tenant_context,
    clear_tenant_context,
    background_task_context,
)

logger = logging.getLogger(__name__)

TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")
ABANDONED_RUN_ERROR = (
    "The worker executing this run was lost before it finished. Start the run again to retry."
)


def run_status_value(status) -> str:
    return getattr(status, "value", status)


def was_abandoned_by_worker(status) -> bool:
    """A run still marked running when its message is redelivered lost its worker."""
    return run_status_value(status) == "running"


def should_execute_run(kind: str, run_id, status) -> bool:
    """Execute only runs that have not started; finished and abandoned runs are skipped."""
    status_value = run_status_value(status)
    if status_value in TERMINAL_RUN_STATUSES:
        logger.info("%s %s is already %s; skipping", kind, run_id, status_value)
        return False
    if was_abandoned_by_worker(status):
        logger.warning(
            "%s %s was left running by a lost worker; failing it instead of re-running",
            kind,
            run_id,
        )
        return False
    return True


def run_async_in_celery(
    coro: Coroutine[Any, Any, Any],
    timeout: Optional[float] = None,
    task_name: str = "celery task",
) -> Any:
    """
    Drive an async coroutine to completion inside a sync Celery task body.

    Always creates a fresh event loop via ``asyncio.run``. Process-wide pools
    that outlive it (async Redis, LangChain's cached model HTTP clients) are
    dropped when each task ends, and the model clients also when it starts, so
    no task reuses a connection bound to an earlier, closed loop.

    If ``timeout`` is provided, the coroutine is wrapped in ``asyncio.wait_for``
    so a hung downstream call raises ``asyncio.TimeoutError`` instead of
    wedging the worker indefinitely. Celery's own ``task_time_limit`` is
    unreliable with the solo pool — this is the actual enforcement point.
    """
    async def _runner() -> Any:
        # A client a previous task cached was bound to that task's loop, now closed.
        reset_cached_llm_http_clients()
        try:
            if timeout is None:
                return await coro
            set_time_limit(timeout)
            return await asyncio.wait_for(coro, timeout=timeout)
        except asyncio.TimeoutError:
            logger.error(
                "%s exceeded %ss timeout; cancelling. Worker recovers; "
                "next scheduled run will retry from current state.",
                task_name,
                timeout,
            )
            raise
        finally:
            # Before the pools go: sending a notification still needs Redis.
            await flush_pending_notifications()
            await disconnect_async_redis_pools()
            reset_cached_llm_http_clients()
            # Dropped clients schedule their own close on this loop; let it start before the loop ends.
            await asyncio.sleep(0)

    return asyncio.run(_runner())


# LangChain's chat models share one async HTTP client per process (an lru_cache in each
# integration), bound to the event loop that first used it. Every task here runs on a new
# loop, so the next task's first model call reused a connection of a closed loop and failed
# with "Connection error." (RuntimeError: Event loop is closed): in evaluation runs, the
# first case of every run after the first. Clearing the caches makes each task build its own.
_CACHED_ASYNC_LLM_HTTP_CLIENTS = (
    ("langchain_openai.chat_models._client_utils", "_cached_async_httpx_client"),
    ("langchain_anthropic._client_utils", "_get_default_async_httpx_client"),
)


def reset_cached_llm_http_clients() -> None:
    """Forget the async HTTP clients LangChain's chat model integrations cached in this process."""
    import sys

    for module_name, attribute in _CACHED_ASYNC_LLM_HTTP_CLIENTS:
        # Only integrations already imported can hold a client; nothing is imported here.
        module = sys.modules.get(module_name)
        cache_clear = getattr(getattr(module, attribute, None), "cache_clear", None)
        if cache_clear is None:
            continue
        try:
            cache_clear()
        except Exception as exc:  # cleanup must never fail the task
            logger.debug("Clearing cached %s.%s skipped: %s", module_name, attribute, exc)


async def flush_pending_notifications() -> None:
    """Let notifications emitted by the task finish; asyncio.run would cancel them on exit."""
    from app.services.realtime_notifications import flush_notifications

    try:
        await flush_notifications()
    except Exception as exc:  # cleanup must never fail the task
        logger.debug("Notification flush skipped: %s", exc)


def _async_redis_clients() -> List[Any]:
    """Process-wide async Redis clients whose pooled connections outlive a task's loop."""
    from app.dependencies.dependency_injection import RedisBinary, RedisString
    from app.dependencies.injector import injector

    clients = [injector.get(RedisString), injector.get(RedisBinary)]
    try:
        from fastapi_cache import FastAPICache

        clients.append(FastAPICache.get_backend().redis)
    except Exception:  # cache backend not initialized in this process
        pass
    return clients


async def disconnect_async_redis_pools() -> None:
    """Drop pooled Redis connections so the next task's event loop opens fresh ones."""
    for client in _async_redis_clients():
        try:
            await client.connection_pool.disconnect(inuse_connections=True)
        except Exception as exc:  # cleanup must never fail the task
            logger.debug("Async Redis pool disconnect skipped: %s", exc)


class BaseTaskWithLogging(Task):
    """Base task class that adds logging and error handling."""

    def on_success(self, retval, task_id, args, kwargs):
        logger.info(f"Task {task_id} completed successfully")
        return super().on_success(retval, task_id, args, kwargs)

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        logger.error(f"Task {task_id} failed: {exc}")
        return super().on_failure(exc, task_id, args, kwargs, einfo)

    def on_retry(self, exc, task_id, args, kwargs, einfo):
        logger.warning(f"Task {task_id} is being retried: {exc}")
        return super().on_retry(exc, task_id, args, kwargs, einfo)


@shared_task
def example_periodic_task():
    """Example periodic task that runs every hour."""
    logger.info(f"Running periodic task at {datetime.utcnow()}")
    # Add your task logic here
    return {"status": "completed", "timestamp": datetime.utcnow().isoformat()}


@shared_task
def long_running_task(duration: int = 60):
    """Example of a long-running task."""
    logger.info(f"Starting long running task for {duration} seconds")
    # Simulate work
    import time

    time.sleep(duration)
    return {"status": "completed", "duration": duration}


def create_task_wrapper(task_func: Callable[..., Awaitable[Any]]) -> Callable:
    """
    Creates a reusable wrapper function for tasks that need request scope and session cleanup.
    
    This helper eliminates code duplication by providing a standard pattern for:
    - Creating request scopes for dependency injection
    - Ensuring database sessions are properly closed
    - Handling errors gracefully
    
    Args:
        task_func: The actual async task function to wrap
        
    Returns:
        A wrapper function that can be used with run_task_for_all_tenants
        
    Example:
        async def my_task_async(param1: str):
            # Your task logic here
            return {"result": "success"}
            
        async def my_task_async_with_scope(param1: str = None):
            wrapper = create_task_wrapper(my_task_async)
            return await run_task_for_all_tenants(wrapper, param1=param1)
    """
    async def run_with_scope(**kwargs):
        """Inner wrapper that creates request scope and ensures cleanup"""
        from app.dependencies.injector import injector
        from fastapi_injector import RequestScopeFactory
        from sqlalchemy.ext.asyncio import AsyncSession
        
        request_scope_factory = injector.get(RequestScopeFactory)
        
        from app.core.utils.db_connection_utils import (
            commit_scope_session,
            rollback_scope_session,
        )

        async with request_scope_factory.create_scope():
            try:
                # Call the actual task function with the provided kwargs
                result = await task_func(**kwargs)
            except Exception:
                # Repos only flush; roll back this task's pending writes on error.
                await rollback_scope_session(context="celery_task")
                raise
            else:
                # Commit the task's unit of work (no-op if nothing was written).
                await commit_scope_session(context="celery_task")
                return result
            finally:
                # Ensure any sessions created via DI are closed
                try:
                    # Try to get and close session if it exists
                    try:
                        session = injector.get(AsyncSession)
                        if session:
                            await session.close()
                    except Exception:
                        pass  # Session might not exist or already closed
                except Exception:
                    pass
    
    return run_with_scope


async def run_task_with_tenant_support(
    task_func: Callable[..., Awaitable[Any]],
    task_name: str,
    **kwargs
) -> dict:
    """
    High-level helper that runs a task for all tenants with proper error handling.
    
    This is a convenience function that combines create_task_wrapper and 
    run_task_for_all_tenants with consistent error handling and logging.
    
    Args:
        task_func: The actual async task function to run
        task_name: Name of the task for logging purposes
        **kwargs: Arguments to pass to the task function
        
    Returns:
        Dictionary with status and results
        
    Example:
        async def my_task_async(param1: str):
            # Your task logic here
            return {"result": "success"}
            
        async def my_task_async_with_scope(param1: str = None):
            return await run_task_with_tenant_support(
                my_task_async,
                "my_task",
                param1=param1
            )
    """
    try:
        logger.debug(f"Starting {task_name} task for all tenants...")

        wrapper = create_task_wrapper(task_func)
        results = await run_task_for_all_tenants(wrapper, **kwargs)

        logger.info(f"{task_name} completed for {len(results)} tenant(s)")
        return {
            "status": "success",
            "results": results,
        }
    except Exception as e:
        logger.error(f"Error in {task_name} task: {str(e)}")
        return {
            "status": "failed",
            "error": str(e),
        }
    finally:
        logger.debug(f"{task_name} task finished.")


async def run_task_for_tenant(
    task_func: Callable[..., Awaitable[Any]],
    task_name: str,
    tenant_id: str,
    **kwargs,
) -> dict:
    """Run a task for a SINGLE tenant (the caller's), not every tenant.

    Mirrors ``run_task_with_tenant_support`` but scopes execution to one tenant:
    the tenant context is set to ``tenant_id`` (slug) before the task runs inside a
    fresh request scope, then cleared. Pass ``"master"`` (or empty) to run with no
    tenant context against the master database.

    Args:
        task_func: The actual async task function to run.
        task_name: Name of the task for logging purposes.
        tenant_id: Tenant slug to scope execution to (from ``get_tenant_context()``).
        **kwargs: Arguments forwarded to the task function.
    """
    with background_task_context():
        try:
            logger.debug(f"Starting {task_name} task for tenant '{tenant_id}'...")

            if tenant_id and tenant_id != "master":
                set_tenant_context(tenant_id)
            else:
                clear_tenant_context()

            wrapper = create_task_wrapper(task_func)
            result = await wrapper(**kwargs)

            logger.info(f"{task_name} completed for tenant '{tenant_id}'")
            return {"status": "success", "tenant_id": tenant_id, "result": result}
        except Exception as e:
            logger.error(
                f"Error in {task_name} task for tenant '{tenant_id}': {str(e)}",
                exc_info=True,
            )
            return {"status": "failed", "tenant_id": tenant_id, "error": str(e)}
        finally:
            clear_tenant_context()
            logger.debug(f"{task_name} task finished for tenant '{tenant_id}'.")


async def run_task_for_all_tenants(task_func: Callable, **kwargs) -> List[dict]:
    """
    Helper to run a task function for all active tenants and master database.

    Args:
        task_func: Async function that runs the task logic
        **kwargs: Arguments to pass to the task function

    Returns:
        List of results for each tenant and master
    """
    results = []

    with background_task_context():
        try:
            from app.db.multi_tenant_session import multi_tenant_manager
            from app.repositories.tenant import TenantRepository

            session_factory = multi_tenant_manager.get_tenant_session_factory("master")
            async with session_factory() as session:
                try:
                    repository = TenantRepository(session)
                    tenant_service = TenantService(repository=repository)
                    tenants = await tenant_service.get_all_tenants()

                    # First, run for master database (no tenant context)
                    try:
                        logger.debug("Running task for master database")
                        clear_tenant_context()  # Ensure no tenant context

                        result = await task_func(**kwargs)
                        if result:
                            results.append(
                                {
                                    "tenant_id": "master",
                                    "tenant_name": "Master Database",
                                    "tenant_slug": "master",
                                    "result": result,
                                }
                            )
                    except Exception as e:
                        logger.error(
                            f"Error running task for master database: {e}", exc_info=True
                        )
                        results.append(
                            {
                                "tenant_id": "master",
                                "tenant_name": "Master Database",
                                "tenant_slug": "master",
                                "error": str(e),
                            }
                        )
                    finally:
                        # Ensure tenant context is cleared after master run
                        clear_tenant_context()

                    if not tenants:
                        logger.info("No active tenants found")
                        return results

                    logger.info(f"Running task for {len(tenants)} tenant(s)")

                    for tenant in tenants:
                        try:
                            # Set tenant context for this tenant
                            set_tenant_context(str(tenant.slug))
                            logger.debug(
                                f"Running task for tenant: {tenant.name} ({tenant.slug})"
                            )

                            # Run the task function with tenant context
                            result = await task_func(**kwargs)
                            if result:
                                results.append(
                                    {
                                        "tenant_id": str(tenant.id),
                                        "tenant_name": tenant.name,
                                        "tenant_slug": tenant.slug,
                                        "result": result,
                                    }
                                )

                        except Exception as e:
                            logger.error(
                                f"Error running task for tenant {tenant.name}: {e}",
                                exc_info=True,
                            )
                            results.append(
                                {
                                    "tenant_id": str(tenant.id),
                                    "tenant_name": tenant.name,
                                    "tenant_slug": tenant.slug,
                                    "error": str(e),
                                }
                            )
                finally:
                    # Clear tenant context after each tenant
                    clear_tenant_context()
                # Session is automatically closed by the async context manager

        except Exception as e:
            logger.error(f"Error in run_task_for_all_tenants: {e}", exc_info=True)
        finally:
            # Ensure context is cleared
            clear_tenant_context()

    return results
