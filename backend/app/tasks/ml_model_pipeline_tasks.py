"""
Celery tasks for ML model pipeline execution.
"""

import asyncio
import logging
from contextlib import ExitStack
from uuid import UUID
from typing import Dict, Any

from celery import shared_task
from app.auth.run_user import owner_of
from app.auth.utils import run_as_user
from app.dependencies.injector import injector
from app.db.multi_tenant_session import multi_tenant_manager
from app.core.tenant_scope import get_tenant_context
from app.repositories.ml_model_pipeline import (
    MLModelPipelineRunRepository,
    MLModelPipelineArtifactRepository,
)
from app.core.utils.uuid_utils import coerce_uuid
from app.db.models.ml_model_pipeline import PipelineRunStatus
from app.modules.workflow import training_jobs
from app.modules.workflow.usage_context import WorkflowUsageContext
from app.repositories.workflow import WorkflowRepository
from app.repositories.ml_models import MLModelsRepository
from app.services.ml_pipeline_run_files import (  # noqa: F401  (re-exported for callers)
    allow_run_thread,
    detect_artifact_type,
    record_run_files,
    reset_run_thread,
    run_thread_id,
    scan_for_artifacts,
)
from app.tasks.base import (
    ABANDONED_RUN_ERROR,
    TERMINAL_RUN_STATUSES,
    run_async_in_celery,
    run_task_for_all_tenants,
    should_execute_run,
    was_abandoned_by_worker,
)
from app.core.exceptions.exception_classes import AppException
from app.core.exceptions.error_messages import ErrorKey
from app.dependencies.injector import injector
from app.modules.websockets.socket_connection_manager import SocketConnectionManager
from app.services.realtime_notifications import emit_notification, notification_payload

logger = logging.getLogger(__name__)

RUN_TIMEOUT_SECONDS = 2 * 60 * 60
TIME_LIMIT_ERROR = (
    f"The run reached its {RUN_TIMEOUT_SECONDS // 3600}-hour time limit and was stopped before it finished."
)


def _training_succeeded(execution_output: Dict[str, Any]) -> bool:
    """
    Whether the run's actual training result succeeded.

    `execution_output["output"]` is the *final* node's output (see
    WorkflowState.format_state_as_response) - for these pipelines, that's
    TrainModelNode's result, which always includes "success": True on a
    normal completion. This is deliberately NOT based on the workflow-wide
    "has_failures" flag: a pipeline graph can have an unrelated, disconnected
    node (e.g. a leftover chat "Start" node that was never wired into the
    training chain) fail independently while the actual Train Data Source ->
    Train Model chain still completes and produces real metrics - has_failures
    would be true there even though training succeeded.

    When a Train Model node failed, though, the final output says nothing
    about training: it can be an upstream node's own success (e.g. Data
    Preprocessing's) with no model trained, or a node after a Train Model
    that did train (e.g. a Chat Output). The run then passes only if some
    Train Model node trained a model - so a broken leftover Train Model next
    to the real one doesn't fail it.
    """
    failed_nodes = execution_output.get("failed_nodes") or []
    train_model_failed = any(
        isinstance(node, dict) and node.get("type") == training_jobs.TRAIN_MODEL_NODE_TYPE for node in failed_nodes
    )
    if train_model_failed:
        return training_jobs.a_train_model_trained(execution_output)
    output = execution_output.get("output")
    return isinstance(output, dict) and output.get("success") is True


def _summarize_run_failure(execution_output: Dict[str, Any]) -> str:
    """Build a readable error message for a run whose final output didn't succeed."""
    output = execution_output.get("output")
    if isinstance(output, dict) and output.get("error"):
        return str(output["error"])

    failed_nodes = execution_output.get("failed_nodes") or []
    if not failed_nodes:
        return "Workflow execution completed without producing a successful result"
    return "; ".join(
        f"{node.get('name', node.get('node_id', 'unknown node'))}: {node.get('error', 'unknown error')}"
        for node in failed_nodes
    )


def _notify_run_failed(tenant_id: str, run_id: UUID) -> None:
    emit_notification(
        socket_connection_manager=injector.get(SocketConnectionManager),
        tenant_id=tenant_id,
        payload=notification_payload(
            notification_id=f"workflow_failed:pipeline:{run_id}",
            title="Workflow Run Failed",
            description=f"Pipeline run {str(run_id)[:8]}... failed.",
            level="error",
            action_url="/ml-models",
            entity_kind="pipeline_run",
            entity_id=run_id,
            event_key=f"workflow_failed:pipeline:{run_id}",
        ),
    )


async def _commit_run_writes(run_id: UUID) -> bool:
    """Commit what the run's nodes wrote (Train Model's candidate version and
    file record) before the run is marked COMPLETED or FAILED.

    The nodes write through the task's request-scoped session, which otherwise
    commits only after this task returns: the run would show as completed before
    its candidate exists (a Promote then would find none), and a failed run's
    candidates would not yet be visible to be retired.

    Returns False when they could not be saved (they are rolled back), so the
    run is marked FAILED rather than COMPLETED without its model.
    """
    from app.core.utils.db_connection_utils import commit_scope_session, rollback_scope_session

    try:
        await commit_scope_session(context="ml_pipeline_run")
        return True
    except Exception as e:
        logger.error(f"Could not save what pipeline run {run_id} wrote: {e}")
        await rollback_scope_session(context="ml_pipeline_run")
        return False


async def _retire_failed_run_candidates(session, run_id: UUID) -> None:
    """Retire the candidate versions a failed or stopped run registered, in the
    session's transaction: such a run can't be promoted, so its model is not offered."""
    from app.repositories.ml_model_versions import MLModelVersionsRepository
    from app.services.ml_model_versions import MLModelVersionsService

    try:
        # A savepoint, so a failure here can't stop the run being marked failed.
        async with session.begin_nested():
            retired = await MLModelVersionsService(MLModelVersionsRepository(session)).retire_run_candidates(run_id)
    except Exception as e:
        logger.error(f"Could not retire the candidate versions of failed pipeline run {run_id}: {e}")
        return
    if retired:
        logger.info(f"Retired {retired} candidate version(s) of failed pipeline run {run_id}")


async def _fail_abandoned_run(run_repository, session, run_id: UUID, tenant_id: str) -> None:
    """Fail a run whose worker was lost instead of running it a second time."""
    await run_repository.update_status(
        run_id, PipelineRunStatus.FAILED, error_message=ABANDONED_RUN_ERROR
    )
    await _retire_failed_run_candidates(session, run_id)
    await session.commit()
    _notify_run_failed(tenant_id, run_id)


async def _alert_if_scheduled(scheduled: bool, session, run_id: UUID) -> None:
    """Tell the team when a scheduled run ends as kept, stopped or failed (GEN-95).

    Never raises: the run's status is already saved, and an alert problem must
    not turn a finished run into a failed one.
    """
    if not scheduled:
        return
    try:
        from app.services.ml_run_alerts import alert_scheduled_run

        await alert_scheduled_run(session, run_id)
    except Exception:
        logger.warning("Scheduled run alert for run %s failed", run_id, exc_info=True)


def _being_stopped() -> bool:
    """Whether this run itself is being cancelled (its time limit), not only a call one of its steps made."""
    task = asyncio.current_task()
    return bool(task and task.cancelling())


async def _stop_run(session, session_factory, run_id: UUID, scheduled: bool) -> None:
    """Save a run ended before it finished as stopped (CANCELLED), and alert if it was scheduled (GEN-175).

    Never raises, so the cancellation that stopped the run goes on afterwards.
    """
    from app.core.utils.db_connection_utils import rollback_scope_session

    try:
        # Whatever the run was writing is undone first: it may hold locks on
        # the rows changed below.
        try:
            await session.rollback()
        except Exception as e:
            logger.warning(f"Could not roll back stopped pipeline run {run_id}: {e}")
        await rollback_scope_session(context="ml_pipeline_run")

        # A new session: the run's own was interrupted, perhaps in mid-query.
        async with session_factory() as stop_session:
            run_repository = MLModelPipelineRunRepository(stop_session)
            run = await run_repository.get_by_id(run_id)
            # Stopped after its result was saved (e.g. during its alert): that result stands.
            if getattr(run.status, "value", run.status) in TERMINAL_RUN_STATUSES:
                return
            await run_repository.update_status(
                run_id, PipelineRunStatus.CANCELLED, error_message=TIME_LIMIT_ERROR
            )
            await _retire_failed_run_candidates(stop_session, run_id)
            await stop_session.commit()
            logger.error(f"Pipeline run {run_id} was stopped: {TIME_LIMIT_ERROR}")
            await _alert_if_scheduled(scheduled, stop_session, run_id)
    except AppException as e:
        if e.error_key == ErrorKey.NOT_FOUND:
            logger.debug(f"Pipeline run {run_id} not found when stopping it, skipping")
        else:
            logger.error(f"Could not save pipeline run {run_id} as stopped: {e}")
    except Exception as e:
        logger.error(f"Could not save pipeline run {run_id} as stopped: {e}", exc_info=True)


async def execute_pipeline_run_async(run_id: UUID, scheduled: bool = False):
    """
    Async function to execute a pipeline run.
    This is called from the Celery task. ``scheduled`` is True for a run the
    scheduler started, so its end can be alerted.
    """
    # Get tenant session factory based on current tenant context
    tenant_id = get_tenant_context()
    session_factory = multi_tenant_manager.get_tenant_session_factory(tenant_id)

    async with session_factory() as session:
        # Holds the run's user while it executes; released in the finally below.
        run_user = ExitStack()
        try:
            run_repository = MLModelPipelineRunRepository(session)
            artifact_repository = MLModelPipelineArtifactRepository(session)
            workflow_repository = WorkflowRepository(session)
            model_repository = MLModelsRepository(session)

            try:
                # Get the pipeline run
                # If run doesn't exist in this tenant's database, skip execution
                # (this happens when run_task_for_all_tenants queries all tenants)
                try:
                    run = await run_repository.get_by_id(run_id)
                except AppException as e:
                    if e.error_key == ErrorKey.NOT_FOUND:
                        logger.debug(
                            f"Pipeline run {run_id} not found in tenant {tenant_id}, skipping execution"
                        )
                        return None  # Skip this tenant - run doesn't belong to it
                    raise
                # Rows this run writes (the trained model, its artifacts, the
                # run's status) record the user the run belongs to: whoever
                # pressed Run, or for a scheduled run whoever last set up the
                # pipeline (see owner_of). Audit rows still show the
                # changes as made by no person.
                run_user.enter_context(run_as_user(run.created_by))

                if not should_execute_run("Pipeline run", run_id, run.status):
                    if was_abandoned_by_worker(run.status):
                        await _fail_abandoned_run(run_repository, session, run_id, tenant_id)
                        # A redelivered task keeps its kwargs, so a scheduled
                        # run whose worker died is alerted too.
                        await _alert_if_scheduled(scheduled, session, run_id)
                    return None

                # Update status to running
                await run_repository.update_status(run_id, PipelineRunStatus.RUNNING)
                # Commit the RUNNING marker so it is visible during the long run
                # below (repos only flush now; this session owns its commit).
                await session.commit()

                # Get workflow
                workflow = await workflow_repository.get_by_id(run.workflow_id)
                if not workflow:
                    raise Exception(f"Workflow {run.workflow_id} not found")

                # Get model
                model = await model_repository.get_by_id(run.model_id)

                # Prepare workflow execution input
                workflow_config = {
                    "id": str(run.workflow_id),
                    "nodes": workflow.nodes or [],
                    "edges": workflow.edges or [],
                }

                # Imported lazily so the worker master never loads ML libs before forking
                from app.modules.workflow.engine.workflow_engine import WorkflowEngine

                workflow_engine = WorkflowEngine(workflow_config)

                # Prepare input data with model context. Every ML pipeline
                # workflow is scaffolded with a chatInputNode Start whose
                # inputSchema requires a "message" - without one, that node
                # (and everything downstream of it) fails validation before
                # any training can run. Required fields don't fall back to
                # their schema defaultValue (see validate_input_schema), so
                # this has to be supplied explicitly.
                input_data = {
                    "model_id": str(run.model_id),
                    "model_name": model.name,
                    "pipeline_run_id": str(run_id),
                    "message": f"Scheduled pipeline run for model '{model.name}'",
                }

                # Execute workflow
                thread_id = run_thread_id(run_id)
                # The run's nested executions (Tool Builder, Workflow
                # Executor) may use its thread id too.
                run_thread_token = allow_run_thread(run_id)
                try:
                    state = await workflow_engine.execute_from_node(
                        input_data=input_data,
                        thread_id=thread_id,
                        pipeline_run_id=run_id,
                        usage_context=WorkflowUsageContext(
                            source="ml", workflow_id=coerce_uuid(workflow_engine.workflow_id)
                        ),
                    )
                finally:
                    reset_run_thread(run_thread_token)

                if not await _commit_run_writes(run_id):
                    raise Exception("Could not save the model this run trained")

                # Extract execution results
                execution_output = state.format_state_as_response()

                # The files the run saved, from the folders its nodes write to
                # under its thread id (GEN-88): the model and the data files.
                try:
                    # In a savepoint, so a database error here (a lock wait, a
                    # timeout) is undone alone and the run's status still saves.
                    async with session.begin_nested():
                        await record_run_files(run_id, artifact_repository)
                except Exception as files_error:  # the run's result doesn't depend on its file list
                    logger.warning(f"Could not record the files of run {run_id}: {files_error}", exc_info=True)

                # A workflow can fail node-by-node without raising - the engine
                # catches per-node errors and reports them in the returned state
                # instead of propagating an exception. Treat that the same as a
                # raised exception when the actual training result didn't
                # succeed: without this check, a run whose Train Model node
                # never produced output (e.g. a broken Train Data Source path)
                # still gets stamped COMPLETED with no metrics and no error,
                # which silently drops the model out of the Evaluate Model page
                # instead of surfacing the failure.
                if not _training_succeeded(execution_output):
                    error_message = _summarize_run_failure(execution_output)
                    await run_repository.update_status(
                        run_id,
                        PipelineRunStatus.FAILED,
                        error_message=error_message,
                        execution_output=execution_output,
                        execution_id=UUID(state.execution_id) if state.execution_id else None,
                    )
                    await _retire_failed_run_candidates(session, run_id)
                    await session.commit()
                    _notify_run_failed(tenant_id, run_id)
                    logger.error(f"Pipeline run {run_id} failed: {error_message}")
                    await _alert_if_scheduled(scheduled, session, run_id)
                else:
                    # Update run status to completed
                    await run_repository.update_status(
                        run_id,
                        PipelineRunStatus.COMPLETED,
                        execution_output=execution_output,
                        execution_id=UUID(state.execution_id) if state.execution_id else None,
                    )
                    # Persist artifacts + completed status for this run.
                    await session.commit()

                    logger.info(f"Pipeline run {run_id} completed successfully")
                    # Kept when the quality gate left the live version live.
                    await _alert_if_scheduled(scheduled, session, run_id)

            except (Exception, asyncio.CancelledError) as e:
                if isinstance(e, asyncio.CancelledError) and _being_stopped():
                    # run_async_in_celery's time limit; `except Exception` misses it.
                    await _stop_run(session, session_factory, run_id, scheduled)
                    from app.tasks.ml_training_job_tasks import free_worker_if_still_fitting

                    free_worker_if_still_fitting(f"Pipeline run {run_id}")
                    raise
                logger.error(
                    f"Error executing pipeline run {run_id}: {str(e)}", exc_info=True
                )

                # Update run status to failed
                # Skip if run doesn't exist in this tenant's database
                try:
                    # Clear any failed-transaction state before writing FAILED.
                    await session.rollback()
                    await _commit_run_writes(run_id)
                    await run_repository.update_status(
                        run_id, PipelineRunStatus.FAILED, error_message=str(e) or type(e).__name__
                    )
                    await _retire_failed_run_candidates(session, run_id)
                    await session.commit()
                    _notify_run_failed(tenant_id, run_id)
                    await _alert_if_scheduled(scheduled, session, run_id)
                except AppException as update_error:
                    if update_error.error_key == ErrorKey.NOT_FOUND:
                        logger.debug(
                            f"Pipeline run {run_id} not found in tenant {tenant_id} when updating status, skipping"
                        )
                    else:
                        logger.error(f"Error updating run status: {str(update_error)}")
                except Exception as update_error:
                    logger.error(f"Error updating run status: {str(update_error)}")
        finally:
            run_user.close()
            # Ensure session is properly closed
            await session.close()


async def execute_pipeline_run_async_with_scope(run_id: UUID, scheduled: bool = False):
    """Wrapper to run pipeline execution for all tenants"""
    from app.tasks.base import create_task_wrapper, run_task_for_all_tenants
    
    # Create a wrapper that handles the UUID conversion
    async def task_with_uuid_conversion(**kwargs):
        task_run_id = kwargs.get("run_id", run_id)
        if isinstance(task_run_id, str):
            task_run_id = UUID(task_run_id)
        return await execute_pipeline_run_async(task_run_id, scheduled=scheduled)
    
    try:
        logger.info(f"Starting pipeline run execution task for all tenants: {run_id}")
        wrapper = create_task_wrapper(task_with_uuid_conversion)
        results = await run_task_for_all_tenants(wrapper, run_id=str(run_id))
        
        logger.info(f"Pipeline run execution completed for {len(results)} tenant(s)")
        return {
            "status": "success",
            "results": results,
        }
    except Exception as e:
        logger.error(f"Error in pipeline run execution task: {str(e)}")
        return {
            "status": "failed",
            "error": str(e),
        }
    finally:
        logger.debug("Pipeline run execution task completed.")


@shared_task(name="execute_pipeline_run")
def execute_pipeline_run_task(run_id: str, scheduled: bool = False):
    """
    Celery task to execute a pipeline run asynchronously.

    Args:
        run_id: UUID string of the pipeline run to execute
        scheduled: True when the scheduler started it (GEN-95 alerts)
    """
    logger.info(f"Starting pipeline run execution: {run_id}")

    try:
        run_async_in_celery(
            execute_pipeline_run_async_with_scope(UUID(run_id), scheduled=scheduled),
            timeout=RUN_TIMEOUT_SECONDS,
            task_name=f"execute_pipeline_run_task[{run_id}]",
        )

    except Exception as e:
        logger.error(f"Error in pipeline run task {run_id}: {str(e)}", exc_info=True)
        raise


async def check_and_execute_scheduled_pipelines_async():
    """
    Check all pipeline configs with cron schedules and execute them if needed.
    This runs periodically to check for scheduled executions.
    """
    from croniter import croniter
    from datetime import datetime, timezone
    from app.repositories.ml_model_pipeline import MLModelPipelineConfigRepository
    from app.schemas.ml_model_pipeline import MLModelPipelineRunCreate

    # Get tenant session factory based on current tenant context
    tenant_id = get_tenant_context()
    session_factory = multi_tenant_manager.get_tenant_session_factory(tenant_id)

    async with session_factory() as session:
        try:
            config_repository = MLModelPipelineConfigRepository(session)
            run_repository = MLModelPipelineRunRepository(session)

            # TODO: add a repository method that returns only configs with a cron schedule

            # For now, load all active configs and filter them here
            from sqlalchemy import select
            from app.db.models.ml_model_pipeline import MLModelPipelineConfig

            from app.db.models.workflow import WorkflowModel

            # Skip configs left on a deleted workflow (agents deleted before
            # MLP-6): every run they start would fail with "workflow not found".
            query = (
                select(MLModelPipelineConfig)
                .join(WorkflowModel, WorkflowModel.id == MLModelPipelineConfig.workflow_id)
                .where(
                    MLModelPipelineConfig.cron_schedule.isnot(None),
                    MLModelPipelineConfig.is_deleted == 0,
                    WorkflowModel.is_deleted == 0,
                )
            )
            result = await session.execute(query)
            configs = result.scalars().all()

            current_time = datetime.now(timezone.utc)
            executed_count = 0

            for config in configs:
                if not config.cron_schedule:
                    continue

                try:
                    # Check if it's time to run based on cron schedule
                    cron_iter = croniter(config.cron_schedule, current_time)
                    next_run_time = cron_iter.get_prev(datetime)

                    # Check if we should run (within the last minute)
                    time_diff = (current_time - next_run_time).total_seconds()

                    if 0 <= time_diff < 60:  # Within the last minute
                        # Check if we already ran this recently (avoid duplicates)
                        # Get the last run for this config
                        from sqlalchemy import select
                        from app.db.models.ml_model_pipeline import MLModelPipelineRun

                        last_run_query = (
                            select(MLModelPipelineRun)
                            .where(
                                MLModelPipelineRun.pipeline_config_id == config.id,
                                MLModelPipelineRun.is_deleted == 0,
                            )
                            .order_by(MLModelPipelineRun.created_at.desc())
                            .limit(1)
                        )
                        last_run_result = await session.execute(last_run_query)
                        last_run = last_run_result.scalar_one_or_none()

                        # Only run if last run was more than 1 minute ago or doesn't exist
                        should_run = True
                        if last_run and last_run.created_at:
                            time_since_last_run = (
                                current_time - last_run.created_at
                            ).total_seconds()
                            if time_since_last_run < 60:
                                should_run = False

                        if should_run:
                            # Create a new pipeline run
                            run_data = MLModelPipelineRunCreate(
                                model_id=config.model_id,
                                pipeline_config_id=config.id,
                                workflow_id=config.workflow_id,
                            )

                            # A scheduled run is credited to whoever last set up
                            # the pipeline, if still active, so the run (and what
                            # it trains) records them.
                            run_user_id = await owner_of(session, config)
                            with run_as_user(run_user_id):
                                run = await run_repository.create(run_data)
                                # Commit the run before dispatch so the executing worker
                                # (a separate session) can find it (repos only flush now).
                                await session.commit()

                            # Queue async execution (import here to avoid circular imports)
                            from app.tasks.ml_model_pipeline_tasks import (
                                execute_pipeline_run_task,
                            )

                            execute_pipeline_run_task.delay(str(run.id), scheduled=True)
                            executed_count += 1
                            logger.info(
                                f"Scheduled pipeline run created: {run.id} for config {config.id}"
                            )

                except Exception as e:
                    logger.error(
                        f"Error checking cron schedule for config {config.id}: {str(e)}"
                    )

            if executed_count > 0:
                logger.info(f"Executed {executed_count} scheduled pipeline runs")

        except Exception as e:
            logger.error(f"Error checking scheduled pipelines: {str(e)}", exc_info=True)
        finally:
            # Ensure session is properly closed
            await session.close()


async def check_and_execute_scheduled_pipelines_async_with_scope():
    """Wrapper to run scheduled pipeline check for all tenants"""
    from app.tasks.base import run_task_with_tenant_support
    return await run_task_with_tenant_support(
        check_and_execute_scheduled_pipelines_async,
        "scheduled pipeline check"
    )


@shared_task
def check_scheduled_pipeline_runs():
    """
    Celery beat task to check for scheduled pipeline runs and execute them.
    This should run every minute.
    """
    try:
        run_async_in_celery(
            check_and_execute_scheduled_pipelines_async_with_scope(),
            timeout=50,
            task_name="check_scheduled_pipeline_runs",
        )
    except Exception as e:
        logger.error(f"Error in scheduled pipeline check task: {str(e)}", exc_info=True)
        raise
