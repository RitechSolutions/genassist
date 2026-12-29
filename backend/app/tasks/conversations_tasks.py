from celery import shared_task
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import AsyncSession
from app.dependencies.injector import injector
from datetime import datetime, timedelta, timezone
import logging
from typing import Optional
from uuid import UUID
from app.core.utils.enums.conversation_status_enum import ConversationStatus
from app.db.seed.seed_data_config import seed_test_data
from app.services.conversations import ConversationService
from app.core.config.settings import settings
from app.tasks.base import run_async_in_celery

logger = logging.getLogger(__name__)

RETRY = "retry"


@shared_task
def backfill_missing_conversation_analyses():
    return run_async_in_celery(
        backfill_missing_conversation_analyses_with_scope(),
        timeout=9 * 60,
        task_name="backfill_missing_conversation_analyses",
    )


async def backfill_missing_conversation_analyses_with_scope():
    from app.tasks.base import run_task_with_tenant_support
    return await run_task_with_tenant_support(
        backfill_missing_conversation_analyses_async,
        "backfill missing conversation analyses",
    )


@asynccontextmanager
async def _conversation_scope():
    from app.core.utils.db_connection_utils import create_tenant_request_scope

    async with create_tenant_request_scope():
        session = injector.get(AsyncSession)
        try:
            yield
            await session.commit()
        finally:
            await session.close()


async def backfill_missing_conversation_analyses_async():
    """Re-run analysis for finalized conversations that have no analysis entry."""
    from app.core.utils.db_connection_utils import release_idle_connection
    from app.repositories.conversations import ConversationRepository

    max_attempts = settings.CONVERSATION_ANALYSIS_BACKFILL_MAX_ATTEMPTS
    conversation_repo = injector.get(ConversationRepository)
    conversations = await conversation_repo.get_finalized_without_analysis(
        max_attempts=max_attempts,
        max_age_days=settings.CONVERSATION_ANALYSIS_BACKFILL_MAX_AGE_DAYS,
        retry_delay_minutes=settings.CONVERSATION_ANALYSIS_BACKFILL_RETRY_DELAY_MINUTES,
        default_analyst_id=UUID(seed_test_data.llm_analyst_kpi_analyzer_id),
    )
    if not conversations:
        return None

    candidates = [(conv.id, conv.analysis_attempts) for conv in conversations]
    await release_idle_connection(context="backfill missing conversation analyses")

    success_count = 0
    failed_count = 0
    capped_count = 0
    for conv_id, attempts_before in candidates:
        # Committed before the LLM work, so a run cancelled by the task timeout still counts
        async with _conversation_scope():
            await injector.get(ConversationRepository).mark_analysis_attempt(conv_id)
        try:
            async with _conversation_scope():
                await injector.get(ConversationService).re_analyze_conversation(conv_id)
                await injector.get(ConversationRepository).set_analysis_last_error(conv_id, None)
            success_count += 1
            logger.debug(f"Backfilled analysis for conversation {conv_id}")
        except Exception as e:
            failed_count += 1
            error = f"{type(e).__name__}: {e}"
            logger.error(f"Failed to backfill analysis for conversation {conv_id}: {e}")
            if attempts_before + 1 >= max_attempts:
                capped_count += 1
                logger.warning(
                    f"Analysis backfill gave up on conversation {str(conv_id)[:8]} "
                    f"after {max_attempts} attempts: {error}"
                )
            async with _conversation_scope():
                await injector.get(ConversationRepository).set_analysis_last_error(conv_id, error)

    return {"backfilled": success_count, "failed": failed_count, "capped": capped_count}


@shared_task
def cleanup_stale_conversations():
    return run_async_in_celery(
        cleanup_stale_conversations_async_with_scope(),
        timeout=9 * 60,
        task_name="cleanup_stale_conversations",
    )


async def cleanup_stale_conversations_async_with_scope():
    """Wrapper to run cleanup for all tenants"""
    from app.tasks.base import run_task_with_tenant_support
    return await run_task_with_tenant_support(
        cleanup_stale_conversations_async,
        "cleanup of stale conversations"
    )


async def cleanup_stale_conversations_async():
    """Clean up conversations that have been in 'in_progress' status for more than 5 minutes without updates."""
    logger.info("Starting cleanup of stale conversations")
    conversation_srv = injector.get(ConversationService)

    # get the time cutoff from the settings
    time_cutoff = settings.CONVERSATION_CLEANUP_STALE_MINUTES or 30

    cutoff_time = datetime.now(timezone.utc) - timedelta(minutes=time_cutoff)
    cleanup_result = await conversation_srv.cleanup_stale_conversations(cutoff_time)

    result = {
        "status": "completed",
        "deleted_count": cleanup_result["deleted_count"],
        "finalized_count": cleanup_result["finalized_count"],
        "failed_count": cleanup_result["failed_count"],
    }

    logger.debug(f"Cleanup of stale conversations completed: {result}")
    return result


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def send_conversation_hostility_alert(self, conversation_id: str, tenant_id: str, score: Optional[int] = None):
    outcome = run_async_in_celery(
        send_conversation_hostility_alert_with_scope(conversation_id, tenant_id, score),
        task_name="send_conversation_hostility_alert",
    )
    if outcome.get("status") == "failed":
        raise self.retry()
    result = outcome.get("result")
    if isinstance(result, dict) and RETRY in result:
        raise self.retry(args=(conversation_id, tenant_id, result[RETRY]))
    return outcome


async def send_conversation_hostility_alert_with_scope(conversation_id: str, tenant_id: str, score: Optional[int]):
    from app.tasks.base import run_task_for_tenant
    return await run_task_for_tenant(
        send_conversation_hostility_alert_async,
        "conversation hostility alert",
        tenant_id,
        conversation_id=UUID(conversation_id),
        score=score,
    )


async def send_conversation_hostility_alert_async(conversation_id: UUID, score: Optional[int]):
    from app.core.utils.db_connection_utils import commit_scope_session
    from app.repositories.app_settings import AppSettingsRepository
    from app.repositories.conversations import ConversationRepository
    from app.schemas.dynamic_form_schemas.app_settings_schemas import CONVERSATION_ALERTS_TYPE
    from app.services import conversation_alerts as alerts
    from app.services.email import EmailService
    from app.services.ml_run_alerts import load_recipients

    conversation_repo = injector.get(ConversationRepository)
    app_settings_repo = injector.get(AppSettingsRepository)

    conversation = await conversation_repo.fetch_conversation_by_id_with_operator_agent(conversation_id)
    if conversation is None:
        return None
    pending = alerts.pending_channels(
        await app_settings_repo.get_by_type(CONVERSATION_ALERTS_TYPE), conversation.agent_id, conversation
    )
    if not pending:
        return None

    reason = conversation.negative_reason
    if score is None:
        attempted, rescored = await injector.get(ConversationService).rescore_hostility(conversation_id)
        if not attempted:
            return None
        if rescored is None:
            return {RETRY: None}
        score, reason = rescored["hostile_score"], rescored["negative_reason"]

    outcomes: dict[str, str] = {}
    for name, values in pending.items():
        if score < alerts.alert_limit(values):
            continue
        recipients = await load_recipients(app_settings_repo, values)
        if not recipients.any:
            logger.warning("Conversation alert: %s has nobody to tell or no Slack bot token", name)
            continue
        alert = alerts.ConversationAlert(
            conversation_id=str(conversation_id),
            live=conversation.status != ConversationStatus.FINALIZED.value,
            agent_name=conversation.agent_name,
            score=score,
            reason=alerts.reason_label(reason),
            url=alerts.conversation_url(recipients.app_link, conversation_id),
        )

        mark = alerts.CHANNELS[name].mark
        if not await conversation_repo.mark_hostility_alerted(conversation_id, mark):
            continue
        await commit_scope_session(context="conversation alert mark")

        outcomes[name] = (await alerts.deliver(alert, recipients, injector.get(EmailService)))[name]
        if outcomes[name] in (alerts.FAILED, alerts.OFF):
            await conversation_repo.clear_hostility_alerted(conversation_id, mark)
    if alerts.FAILED in outcomes.values():
        return {RETRY: score}
    return outcomes or None
