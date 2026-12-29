import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from fastapi import Depends
from fastapi_cache.coder import PickleCoder
from fastapi_cache.decorator import cache
from fastapi_injector import Injected
from injector import inject

from app.auth.utils import (
    get_current_auth_mode,
    get_current_operator_id,
    get_current_user_id,
    is_current_user_supervisor_or_admin,
)
from starlette_context import context
from starlette_context.errors import ContextDoesNotExistError
from app.cache.redis_cache import invalidate_conversation_cache, make_key_builder
from app.cache.redis_cache import clear_conversation_memory_cache
from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.bi_utils import (
    calculate_duration_from_transcript,
    calculate_incremental_word_counts,
)
from app.core.utils.enums.conversation_status_enum import ConversationStatus
from app.core.utils.enums.conversation_type_enum import ConversationType
from app.core.utils.enums.gdpr_delete_mode_enum import GdprDeleteMode
from app.core.utils.enums.message_feedback_enum import Feedback
from app.core.utils.enums.transcript_message_type import TranscriptMessageType
from app.core.utils.sensitive_data_utils import redact_sensitive_substrings, redact_string_values
from app.core.utils.file_manager_url_utils import (
    collect_gdpr_file_manager_ids_from_custom_attributes,
    collect_gdpr_file_manager_ids_from_messages,
    collect_gdpr_file_manager_ids_from_transcription_field,
)
from app.core.utils.transcript_utils import (
    CONVERSATIONAL_MESSAGE_TYPES,
    count_scorable_customer_messages,
    schema_to_transcript_message,
    transcript_messages_to_lines,
)
from app.db.models.conversation import ConversationAnalysisModel, ConversationModel
from app.db.models.message_model import TranscriptMessageModel
from app.db.seed.seed_data_config import seed_test_data
from app.db.transaction_manager import run_after_commit
from app.db.utils.sql_alchemy_utils import null_unloaded_attributes
from app.repositories.agent_response_log import AgentResponseLogRepository
from app.repositories.app_settings import AppSettingsRepository
from app.repositories.conversations import ConversationRepository
from app.repositories.conversations_read import ConversationReadRepository
from app.repositories.audit_logs import AuditLogRepository
from app.repositories.conversation_read_receipt import ConversationReadReceiptRepository
from app.repositories.recordings import RecordingsRepository
from app.repositories.transcript_message import TranscriptMessageRepository
from app.schemas.conversation import (
    ConversationCreate,
    ConversationReadReceiptState,
    ConversationWithOperatorAgentRead,
    InProgressPollResponse,
)
from app.schemas.conversation_analysis import AnalysisResult, ConversationAnalysisRead
from app.schemas.conversation_transcript import (
    ConversationTranscriptCreate,
    InProgConvTranscrUpdate,
    TranscriptSegmentInput,
)
from app.schemas.filter import ConversationFilter, ToolOptionsFilter
from app.schemas.tool_options import ToolOptionsRead
from app.schemas.transcript_message import TranscriptMessageRead
from app.services.conversation_analysis import ConversationAnalysisService
from app.services.gpt_kpi_analyzer import GptKpiAnalyzer
from app.services.llm_analysts import LlmAnalystService
from app.services.operator_statistics import OperatorStatisticsService
from app.services.file_manager import FileManagerService
from app.services.zendesk import ZendeskClient
from app.modules.workflow.agents.rag import ThreadScopedRAG

logger = logging.getLogger(__name__)

# cache key builder for conversation by id with operator and agent eager-loaded
conversation_id_key_builder_full = make_key_builder("conversation_id")


@inject
class ConversationService:
    def __init__(self, operator_statistics_service: OperatorStatisticsService,
            conversation_repo: ConversationRepository,
            conversation_read_repo: ConversationReadRepository,
            transcript_message_repo: TranscriptMessageRepository,
            audit_log_repo: AuditLogRepository,
            recordings_repo: RecordingsRepository,
            conversation_read_receipt_repo: ConversationReadReceiptRepository,
            thread_rag: ThreadScopedRAG,
            file_manager_service: FileManagerService = Injected(FileManagerService),
            agent_response_log_repo: AgentResponseLogRepository = Injected(AgentResponseLogRepository),
            gpt_kpi_analyzer_service: GptKpiAnalyzer = Depends(),
            conversation_analysis_service: ConversationAnalysisService = Depends(),
            llm_analyst_service: LlmAnalystService = Injected(LlmAnalystService),
            app_settings_repo: AppSettingsRepository = Injected(AppSettingsRepository), ):
        self.conversation_repo = conversation_repo
        self.conversation_read_repo = conversation_read_repo
        self.gpt_kpi_analyzer_service = gpt_kpi_analyzer_service
        self.conversation_analysis_service = conversation_analysis_service
        self.operator_statistics_service = operator_statistics_service
        self.llm_analyst_service = llm_analyst_service
        self.transcript_message_repo = transcript_message_repo
        self.audit_log_repo = audit_log_repo
        self.recordings_repo = recordings_repo
        self.conversation_read_receipt_repo = conversation_read_receipt_repo
        self.thread_rag = thread_rag
        self.file_manager_service = file_manager_service
        self.agent_response_log_repo = agent_response_log_repo
        self.app_settings_repo = app_settings_repo

    async def _gdpr_purge_supporting_stores(
        self,
        *,
        conversation_id: UUID,
        message_ids: list[UUID],
        recording_id: UUID | None,
        note_ids: list[UUID],
    ) -> None:
        # Redis conversation memory (thread-scoped)
        await clear_conversation_memory_cache(conversation_id)

        # Vector store / embeddings (pgvector, qdrant, etc.) keyed by chat_id
        await self.thread_rag.purge_chat(str(conversation_id))

        # Local recordings (AudioService stores to RECORDINGS_DIR) + recording row
        if recording_id:
            rec = await self.recordings_repo.find_by_id(recording_id)
            if rec and rec.file_path:
                try:
                    p = Path(rec.file_path)
                    if p.exists():
                        p.unlink()
                except Exception as e:
                    logger.warning(
                        "gdpr.conversation_purge recording_delete_failed conversation_id=%s recording_id=%s err=%s",
                        conversation_id,
                        recording_id,
                        e,
                    )
            if rec:
                await self.recordings_repo.delete_recording(rec)

        # Audit log snapshots (delete both pre- and post-delete trail for these ids)
        record_ids: list[UUID] = [conversation_id, *message_ids, *note_ids]
        if recording_id:
            record_ids.append(recording_id)
        deleted = await self.audit_log_repo.delete_by_record_ids(record_ids)
        logger.info(
            "gdpr.conversation_purge audit_log_deleted conversation_id=%s deleted_rows=%s",
            conversation_id,
            deleted,
        )

    def _collect_gdpr_file_manager_attachment_ids(self, conversation: ConversationModel) -> set[UUID]:
        """UUIDs of File Manager objects referenced by transcript, legacy transcription, or attributes."""
        ids = collect_gdpr_file_manager_ids_from_messages(conversation.messages)
        ids |= collect_gdpr_file_manager_ids_from_transcription_field(
            getattr(conversation, "transcription", None)
        )
        ids |= collect_gdpr_file_manager_ids_from_custom_attributes(conversation.custom_attributes)
        return ids

    async def _gdpr_purge_file_manager_attachments(self, file_ids: set[UUID], *, conversation_id: UUID) -> None:
        """Best-effort delete of file rows and backing objects (idempotent)."""
        for file_id in file_ids:
            try:
                await self.file_manager_service.delete_file(file_id, delete_from_storage=True)
            except AppException as e:
                logger.warning(
                    "gdpr.file_purge_skipped conversation_id=%s file_id=%s err=%s",
                    conversation_id,
                    file_id,
                    e,
                )
            except Exception as e:
                logger.warning(
                    "gdpr.file_purge_failed conversation_id=%s file_id=%s err=%s",
                    conversation_id,
                    file_id,
                    e,
                )

    @staticmethod
    def _redact_file_transcript_message_text(message: TranscriptMessageModel) -> None:
        """Replace file-attachment JSON with a non-actionable placeholder after blob purge."""
        try:
            payload = json.loads(message.text or "{}")
        except (json.JSONDecodeError, TypeError):
            message.text = "[redacted]"
            return
        if not isinstance(payload, dict):
            message.text = "[redacted]"
            return
        message.text = json.dumps(
            {
                "type": payload.get("type", "file"),
                "name": "[redacted]",
                "url": "",
                "file_id": "",
            },
            ensure_ascii=False,
        )

    async def save_conversation(self, conversation: ConversationCreate):
        return await self.conversation_repo.save_conversation(conversation)


    async def update_conversation(self, conversation: ConversationModel):
        return await self.conversation_repo.update_conversation(conversation)

    async def update_custom_attributes(self, conversation_id: UUID, custom_attributes: dict):
        return await self.conversation_repo.update_custom_attributes(conversation_id, custom_attributes)

    async def get_conversation_by_id(self, conversation_id: UUID, raise_not_found: bool = True,
            include_messages: bool = False, ):
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id,
                include_messages=include_messages, )
        if not conversation and raise_not_found:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)
        return conversation


    @cache(expire=2, namespace="conversations:in_progress_poll", key_builder=make_key_builder("conversation_id"),
            coder=PickleCoder, )
    async def get_in_progress_poll_data(self, conversation_id: UUID) -> InProgressPollResponse:
        """
        Lightweight poll data for heartbeat when WebSocket is disabled.
        Cached 2s to avoid DB hammering; invalidate on conversation update/finalize.
        """
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id, include_messages=True, )
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)
        messages_raw = [TranscriptMessageRead.model_validate(m) for m in (conversation.messages or [])]

        # filter out messages with speaker 'customer'
        messages = [m for m in messages_raw if m.speaker != 'customer']

        read_state = await self.get_conversation_read_state(conversation_id)

        return InProgressPollResponse(
            status=conversation.status or "in_progress",
            messages=messages,
            read_state=read_state,
        )

    async def get_conversation_read_state(
        self, conversation_id: UUID
    ) -> ConversationReadReceiptState:
        """Aggregate the per-role read markers for a conversation into one object."""
        receipts = await self.conversation_read_receipt_repo.get_by_conversation(
            conversation_id
        )
        return ConversationReadReceiptState.from_receipts(receipts)

    async def mark_conversation_read(
        self,
        conversation_id: UUID,
        reader_role: str,
        reader_user_id: Optional[UUID],
        last_read_sequence: int,
    ) -> ConversationReadReceiptState:
        """Advance a reader's high-water mark, clamped to the newest message.

        The requested sequence is clamped to the conversation's latest
        ``sequence_number`` so a client can never mark past the end of the
        transcript, and the marker only ever moves forward (enforced in the
        repository). Returns the fresh aggregate read state so the caller can
        broadcast it to the other party.
        """
        conversation = await self.conversation_repo.fetch_conversation_by_id(
            conversation_id
        )
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)

        latest_sequence = await self.transcript_message_repo.get_latest_sequence_number(
            conversation_id
        )
        effective_sequence = min(int(last_read_sequence), int(latest_sequence))
        if effective_sequence >= 0:
            await self.conversation_read_receipt_repo.advance_read_marker(
                conversation_id=conversation_id,
                reader_role=reader_role,
                reader_user_id=reader_user_id,
                last_read_sequence=effective_sequence,
            )
        return await self.get_conversation_read_state(conversation_id)


    async def get_conversation_by_id_full(self, conversation_id: UUID, conversation_filter: ConversationFilter):
        conversation = await self.conversation_repo.fetch_conversation_by_id_full(conversation_id, conversation_filter)
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)
        return conversation


    async def is_conversation_visible(self, conversation_id: UUID) -> bool:
        return await self.conversation_repo.conversation_exists(
            conversation_id,
            bypass_group_scope=get_current_auth_mode() == "api_key",
        )


    async def get_conversations_by_customer_id(self, customer_id: UUID, raise_not_found: bool = True):
        conversations = await self.conversation_repo.fetch_conversations_by_customer_id(customer_id)
        if not conversations and raise_not_found:
            raise AppException(ErrorKey.CONVERSATIONS_NOT_FOUND, status_code=404)
        return conversations


    async def start_in_progress_conversation(self, model: ConversationTranscriptCreate) -> ConversationModel:
        """
        Creates a new conversation with 'status=in_progress' and saves messages to separate table
        """

        # Create conversation without transcription field
        new_conv_data = ConversationCreate(id=model.conversation_id, operator_id=model.operator_id,
                data_source_id=model.data_source_id, recording_id=None, transcription=None,
                # No longer storing JSON here
                conversation_date=datetime.now(timezone.utc), customer_id=model.customer_id, thread_id=model.thread_id,
                word_count=0, customer_ratio=0, agent_ratio=0, duration=0, status=ConversationStatus.IN_PROGRESS.value,
                conversation_type=ConversationType.PROGRESSIVE.value, )

        conversation = await self.conversation_repo.save_conversation(new_conv_data)

        return conversation


    async def update_in_progress_conversation(self, conversation_id: UUID,
            in_progress_conv_update: InProgConvTranscrUpdate) -> ConversationModel:
        """
        Appends new transcript segments to an existing conversation
        """
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id)
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)

        if conversation.status == ConversationStatus.FINALIZED.value:
            raise AppException(ErrorKey.CONVERSATION_FINALIZED)

        # Get only the count for sequence numbering
        next_sequence = await self.transcript_message_repo.get_message_count(conversation_id)

        new_messages = await self.save_new_messages(conversation_id, in_progress_conv_update.messages, next_sequence)

        # Convert new messages to schema format (filter MESSAGE type only)
        new_segment_inputs = [
            TranscriptSegmentInput(create_time=msg.create_time, start_time=msg.start_time, end_time=msg.end_time,
                    speaker=msg.speaker, text=msg.text, type=msg.type, ) for msg in new_messages if
            msg.type == TranscriptMessageType.MESSAGE.value]

        # Calculate updated word counts and ratios
        agent_ratio, customer_ratio, total_word_count = (
            calculate_incremental_word_counts(new_segment_inputs, conversation.word_count, conversation.agent_ratio,
                    conversation.customer_ratio, ))

        conversation.agent_ratio = agent_ratio
        conversation.customer_ratio = customer_ratio
        conversation.word_count = total_word_count

        # Calculate incremental duration and add to existing
        incremental_duration = calculate_duration_from_transcript(new_segment_inputs)
        conversation.duration = conversation.duration + incremental_duration

        customer_messages = count_scorable_customer_messages(new_messages)
        pending = conversation.hostility_messages_since_check + customer_messages
        score_now = customer_messages > 0 and pending >= settings.HOSTILITY_SCORE_EVERY_N_MESSAGES
        conversation.hostility_messages_since_check = 0 if score_now else pending

        # Update conversation
        conversation.updated_by = get_current_user_id()
        conversation = await self.conversation_repo.update_conversation(conversation)

        if score_now:
            conversation = await self._analyze_in_progress_tone_and_mark(conversation,
                    llm_analyst_id=in_progress_conv_update.llm_analyst_id, )
            await self._queue_hostility_alert_if_due(conversation, finalizing=False)

        full_conversation = await self.conversation_repo.fetch_conversation_by_id(conversation.id,
                include_messages=True)
        null_unloaded_attributes(full_conversation)
        return full_conversation


    async def save_new_messages(self, conversation_id: UUID, input_messages: list[TranscriptSegmentInput],
            next_sequence: int, ) -> list[TranscriptMessageModel]:
        """Save new messages and return them"""
        # Create new message models
        new_messages = [schema_to_transcript_message(segment, conversation_id, next_sequence + idx) for idx, segment in
            enumerate(input_messages)]

        await self.transcript_message_repo.save_messages(new_messages)
        return new_messages


    def _validate_in_progress(self, conversation):
        if conversation.status == ConversationStatus.FINALIZED.value:
            raise AppException(ErrorKey.CONVERSATION_FINALIZED)
        if conversation.status == ConversationStatus.TAKE_OVER.value:
            raise AppException(ErrorKey.CONVERSATION_TAKEN_OVER)


    async def finalize_in_progress_conversation(self, conversation_id: UUID,
            llm_analyst_id: Optional[UUID] = None) -> Optional[ConversationAnalysisRead]:
        """
        Finalize conversation and run GPT analysis.
        llm_analyst_id should be resolved by the caller (route) using: explicit override >
        agent's configured llm_analyst_id > default seed analyst.

        Returns None when the conversation was finalized without an analysis because its
        analyst is inactive: the analysis backfill task analyzes it once the analyst is active again.
        """
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id)
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND)

        if conversation.status == ConversationStatus.FINALIZED.value:
            raise AppException(ErrorKey.CONVERSATION_FINALIZED)

        hostility_at_finalize = int(conversation.in_progress_hostility_score or 0)

        resolved_analyst_id = llm_analyst_id or seed_test_data.llm_analyst_kpi_analyzer_id

        # Mark as finalized and record which analyst was used
        conversation.status = ConversationStatus.FINALIZED.value
        conversation.finalize_llm_analyst_id = resolved_analyst_id
        saved_conversation = await self.conversation_repo.update_conversation(conversation)
        await self._queue_hostility_alert_if_due(saved_conversation, finalizing=True)

        gpt_analysis = await self._analyze_unless_analyst_inactive(conversation_id, resolved_analyst_id)
        conversation_analysis = None
        if gpt_analysis is not None:
            conversation_analysis = await self._save_analysis(saved_conversation, gpt_analysis,
                    resolved_analyst_id)
            await self._store_in_zendesk_if_enabled(saved_conversation, conversation_analysis)

        await invalidate_conversation_cache(conversation_id)

        if hostility_at_finalize >= 50:
            self._notify_finalized_with_hostility(saved_conversation, hostility_at_finalize)

        if conversation_analysis is None:
            return None
        return ConversationAnalysisRead.model_validate(conversation_analysis)


    async def _analyze_unless_analyst_inactive(self, conversation_id: UUID,
            analyst_id: UUID | str) -> AnalysisResult | None:
        """
        Run the finalize analysis. An inactive analyst does not block the finalize: the reason is
        recorded and the backfill task analyzes the conversation once the analyst is active again.
        Nothing was tried, so it does not use up one of the backfill's attempts.
        """
        try:
            return await self._analyze_transcript(conversation_id, analyst_id)
        except AppException as exc:
            if exc.error_key != ErrorKey.LLM_ANALYST_INACTIVE:
                raise
            logger.warning(f"Finalized conversation {conversation_id} without an analysis: "
                           f"LLM analyst {analyst_id} is inactive")
            await self.conversation_repo.set_analysis_last_error(conversation_id, f"{type(exc).__name__}: {exc}")
            return None


    async def _save_analysis(self, conversation: ConversationModel, gpt_analysis: AnalysisResult,
            analyst_id: UUID | str) -> ConversationAnalysisModel:
        # Snapshot any pre-existing analysis so a replace (e.g. a concurrent backfill
        # already created one) adjusts operator stats instead of double-counting.
        previous_analysis = await self.conversation_analysis_service.get_by_conversation_id(conversation.id)

        conversation_analysis = (
            await self.conversation_analysis_service.create_conversation_analysis(gpt_analysis, analyst_id,
                    conversation.id))
        await self._fill_topic_from_analysis(conversation.id, conversation_analysis)

        # Update operator statistics
        await self.operator_statistics_service.update_from_analysis(conversation_analysis,
                conversation.operator_id, conversation.duration, previous_analysis=previous_analysis)

        return conversation_analysis


    async def _store_in_zendesk_if_enabled(self, conversation: ConversationModel,
            conversation_analysis: ConversationAnalysisModel) -> None:
        if os.getenv("STORE_CONVERSATIONS_IN_ZENDESK", "false").lower() == "true":
            await self.store_zendesk_analysis(conversation, conversation_analysis)


    def _notify_finalized_with_hostility(self, saved_conversation: ConversationModel,
            hostility_at_finalize: int) -> None:
        conversation_id = saved_conversation.id
        try:
            # Lazy imports avoid circular import: dependency_injection → … → ConversationService
            from app.core.tenant_scope import get_tenant_context
            from app.dependencies.injector import injector
            from app.modules.websockets.socket_connection_manager import (
                SocketConnectionManager,
            )
            from app.services.realtime_notifications import (
                emit_notification,
                notification_payload,
                transcript_conversation_notification_url,
            )

            socket_manager = injector.get(SocketConnectionManager)
            emit_notification(
                socket_connection_manager=socket_manager,
                tenant_id=get_tenant_context(),
                current_user_id=get_current_user_id(),
                payload=notification_payload(
                    notification_id=f"conversation_finalized_hostility:{conversation_id}",
                    title="Live conversation finalized",
                    description=(
                        f"Conversation {str(conversation_id)[:8]}... finalized with hostility score "
                        f"{hostility_at_finalize}%."
                    ),
                    level="warning",
                    action_url=transcript_conversation_notification_url(conversation_id),
                    timestamp=saved_conversation.updated_at
                    or datetime.now(timezone.utc),
                    group_id=getattr(saved_conversation, "group_id", None),
                    entity_kind="conversation",
                    entity_id=conversation_id,
                    event_key=f"conversation_finalized_hostility:{conversation_id}",
                ),
            )
        except Exception:
            logger.warning(
                "Emit finalized high-hostility notification failed",
                exc_info=True,
            )


    async def _queue_hostility_alert_if_due(self, conversation: ConversationModel, *, finalizing: bool) -> None:
        try:
            from app.core.tenant_scope import get_tenant_context
            from app.schemas.dynamic_form_schemas.app_settings_schemas import CONVERSATION_ALERTS_TYPE
            from app.services import conversation_alerts

            if all(getattr(conversation, channel.mark) is not None
                   for channel in conversation_alerts.CHANNELS.values()):
                return
            with_agent = None
            async with self.conversation_repo.db.begin_nested():
                rows = await self.app_settings_repo.get_by_type(CONVERSATION_ALERTS_TYPE)
                if any(row.is_active == 1 for row in rows):
                    with_agent = await self.conversation_repo.fetch_conversation_by_id_with_operator_agent(
                        conversation.id)
            pending = conversation_alerts.pending_channels(
                rows, with_agent.agent_id if with_agent else None, conversation)
            if not pending:
                return
            score = int(conversation.in_progress_hostility_score or 0)
            limits = [conversation_alerts.alert_limit(values) for values in pending.values()]
            queued_scores = [score] if score >= min(limits) else []
            # No later turn can bring a closing message's score to a channel with a higher limit.
            if finalizing and conversation.hostility_messages_since_check > 0 and score < max(limits):
                queued_scores.append(None)
            if not queued_scores:
                return
            conversation_id, tenant_id = str(conversation.id), get_tenant_context()

            async def queue() -> None:
                from app.tasks.conversations_tasks import send_conversation_hostility_alert

                for queued_score in queued_scores:
                    send_conversation_hostility_alert.delay(conversation_id, tenant_id, queued_score)

            run_after_commit(self.conversation_repo.db, queue)
        except Exception:
            logger.warning("Conversation alert check failed for conversation %s", conversation.id, exc_info=True)


    async def _analyze_transcript(self, conversation_id: UUID,
                                  resolved_analyst_id: UUID | None | str) -> AnalysisResult:
        messages = await self.transcript_message_repo.get_messages_by_type(conversation_id,
                TranscriptMessageType.MESSAGE.value)

        # Convert to format needed for analysis

        message_type_segments = transcript_messages_to_lines(messages, include_offset=True)

        if not message_type_segments:
            raise AppException(ErrorKey.EMPTY_MESSAGES_FOR_CONVERSATION)

        # Run GPT analysis
        llm_analyst = await self.llm_analyst_service.get_by_id(resolved_analyst_id)

        # Resolve the AI agent for analyst-cost attribution
        conversation = await self.conversation_repo.fetch_conversation_by_id_with_operator_agent(conversation_id)
        agent_id = conversation.agent_id if conversation else None

        gpt_analysis = await self.gpt_kpi_analyzer_service.analyze_transcript(message_type_segments,
                llm_analyst=llm_analyst, conversation_id=conversation_id, agent_id=agent_id)
        return gpt_analysis


    async def re_analyze_conversation(self, conversation_id: UUID) -> None:
        """
        Run analysis for an already-finalized conversation that has no analysis entry, with the
        analyst it was finalized with. The default analyst stands in when none was recorded or
        the recorded one was deleted.
        Skips the status update — conversation must already be FINALIZED.
        """
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id)
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND)

        analyst_id = conversation.finalize_llm_analyst_id
        if not analyst_id or not await self.llm_analyst_service.get_by_id(analyst_id, include_inactive=True,
                throw_not_found=False):
            analyst_id = seed_test_data.llm_analyst_kpi_analyzer_id

        gpt_analysis = await self._analyze_transcript(conversation_id, analyst_id)
        conversation_analysis = await self._save_analysis(conversation, gpt_analysis, analyst_id)
        try:
            await self._store_in_zendesk_if_enabled(conversation, conversation_analysis)
        except Exception:
            # Raising would roll back the analysis, and a Zendesk outage would use up its attempts
            logger.exception(f"Conversation {conversation_id} was analyzed but not stored in Zendesk")


    async def _fill_topic_from_analysis(self, conversation_id: UUID,
            conversation_analysis: ConversationAnalysisModel) -> None:
        if conversation_analysis.topic:
            await self.conversation_repo.fill_topic_if_missing(conversation_id, conversation_analysis.topic)


    async def store_zendesk_analysis(self, saved_conversation: ConversationModel,
            conversation_analysis: ConversationAnalysisModel, ):
        # Create or update a Zendesk ticket here
        zendesk = ZendeskClient()

        # Pull out the detailed fields for the ticket comment
        topic = conversation_analysis.topic or ""
        summary = conversation_analysis.summary or ""
        resolution_rate = conversation_analysis.resolution_rate or 0
        customer_satisfaction = conversation_analysis.customer_satisfaction or 0
        service_quality = conversation_analysis.quality_of_service or 0


        # Helper to convert 0–10 scale to percentage
        def to_percent(value: int) -> int:
            return int((value / 10) * 100)


        if saved_conversation.zendesk_ticket_id:
            comment_body = ("Ticket Closed\n"
                            f"🔹 Topic: {topic}\n"
                            f"🔹 Summary: {summary}\n"
                            f"🔹 Resolution Rate: {resolution_rate}%\n"
                            f"🔹 Customer Satisfaction: {to_percent(customer_satisfaction)}%\n"
                            f"🔹 Service Quality: {to_percent(service_quality)}%\n\n"
                            "For any follow‐up, please contact the customer by email "
                            "and ask about any remaining concerns.")
            await zendesk.update_ticket(ticket_id=saved_conversation.zendesk_ticket_id, comment=comment_body)
        else:
            subject = f"GenAssist Conversation {saved_conversation.id} – Needs review"
            description = ("GenAssist conversation was finalized. Please review metrics.\n\n"
                           f"🔹 Topic: {topic}\n"
                           f"🔹 Summary: {summary}\n"
                           f"🔹 Resolution Rate: {resolution_rate}%\n"
                           f"🔹 Customer Satisfaction: {to_percent(customer_satisfaction)}%\n"
                           f"🔹 Service Quality: {to_percent(service_quality)}%\n")
            requester_email = "customer@example.com"

            new_ticket_id = await zendesk.create_ticket(subject=subject, description=description,
                    requester_email=requester_email, conversation_id=str(saved_conversation.id),
                    tags=["genassist", "analyzed"], )

            if new_ticket_id:
                # Save that new ticket ID into `ConversationModel.zendesk_ticket_id`
                saved_conversation.zendesk_ticket_id = new_ticket_id
                await self.conversation_repo.update_conversation(saved_conversation)


    async def _score_hostility(self, conversation_id: UUID,
            llm_analyst_id: Optional[UUID] = None) -> tuple[bool, Optional[dict]]:
        #  Run GPT analysis
        if not llm_analyst_id:
            llm_analyst_id = seed_test_data.llm_analyst_in_progress_hostility_id

        llm_analyst = await self.llm_analyst_service.get_by_id(llm_analyst_id, throw_not_found=False)
        if not llm_analyst or not llm_analyst.is_active:
            return False, None

        messages = await self.transcript_message_repo.get_latest_messages_by_types(conversation_id,
                CONVERSATIONAL_MESSAGE_TYPES, settings.HOSTILITY_SCORE_MESSAGE_COUNT)
        transcript = transcript_messages_to_lines(messages)
        if not transcript:
            return False, None

        # Load the agent id for cost tracking
        conv_with_agent = await self.conversation_repo.fetch_conversation_by_id_with_operator_agent(
            conversation_id)
        agent_id = conv_with_agent.agent_id if conv_with_agent else None

        # Release the pooled connection before the tone-analysis GPT call so it
        # isn't held idle-in-transaction for the duration of the call (see
        # genassist-outage-report-2026-09-03.md, release point #3).
        # Import kept local: conversations.py loads early in app bootstrap
        # (injector -> dependency_injection -> services.audio -> here), and
        # db_connection_utils imports app.dependencies.injector itself, so a
        # top-level import here is circular.
        from app.core.utils.db_connection_utils import release_idle_connection
        await release_idle_connection(context=f"conversation {conversation_id}")

        return True, await self.gpt_kpi_analyzer_service.partial_hostility_analysis(transcript,
                llm_analyst=llm_analyst, conversation_id=conversation_id, agent_id=agent_id)


    async def _analyze_in_progress_tone_and_mark(self, conversation: ConversationModel,
            llm_analyst_id: Optional[UUID] = None, ) -> ConversationModel:
        _, analysis_result = await self._score_hostility(conversation.id, llm_analyst_id)
        if analysis_result is None:
            return conversation

        conversation.in_progress_hostility_score = analysis_result["hostile_score"]
        conversation.topic = analysis_result["topic"]
        conversation.negative_reason = analysis_result["negative_reason"]

        upd_conversation = await self.conversation_repo.update_conversation(conversation)
        return upd_conversation


    async def rescore_hostility(self, conversation_id: UUID) -> tuple[bool, Optional[dict]]:
        attempted, result = await self._score_hostility(conversation_id)
        if result is not None:
            await self.conversation_repo.save_hostility_rescore(
                conversation_id, result["hostile_score"], result["negative_reason"])
            await invalidate_conversation_cache(conversation_id)
        return attempted, result


    async def supervisor_takeover_conversation(self, conversation_id: UUID):
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id)
        self._validate_in_progress(conversation)
        segments = [TranscriptSegmentInput(create_time=datetime.now(), start_time=0, end_time=0, speaker="", text="",
                type="takeover", )]
        transcript_update = InProgConvTranscrUpdate(messages=segments)

        # Get only the count for sequence numbering
        next_sequence = await self.transcript_message_repo.get_message_count(conversation_id)
        await self.save_new_messages(conversation_id, transcript_update.messages, next_sequence)
        conversation.supervisor_id = get_current_user_id()
        conversation.status = ConversationStatus.TAKE_OVER.value
        conversation = await self.conversation_repo.update_conversation(conversation)
        null_unloaded_attributes(conversation)
        return conversation


    async def get_conversations(self, conversation_filter: ConversationFilter):
        try:
            group_id = context.get("group_id")
            supervised_group_ids = context.get("supervised_group_ids") or []
        except (LookupError, ContextDoesNotExistError):
            group_id = None
            supervised_group_ids = []

        has_group_context = bool(group_id or supervised_group_ids)

        # Group/supervisor users: group-scope clause applied at repository level.
        # No-group non-admin users: fall back to filtering by their own operator.
        if not is_current_user_supervisor_or_admin() and not has_group_context:
            if not get_current_operator_id():
                return []
            conversation_filter.operator_id = get_current_operator_id()

        models = await self.conversation_read_repo.fetch_conversations_with_relations(conversation_filter,
                include_messages=conversation_filter.include_messages)
        null_unloaded_attributes(models)
        return models


    async def count_conversations(self, conversation_filter: ConversationFilter) -> int:
        models = await self.conversation_read_repo.count_conversations(conversation_filter)
        return models

    async def get_tool_options(self, tool_filter: ToolOptionsFilter) -> ToolOptionsRead:
        return ToolOptionsRead(tools=await self.conversation_read_repo.get_tool_names(tool_filter))


    async def get_stale_conversations(self, cutoff_time: datetime) -> Sequence[ConversationModel]:
        models = await self.conversation_repo.get_stale_conversations(cutoff_time)
        return models


    async def delete_conversation(self, conversation_id: UUID):
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id)
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND)
        await self.conversation_repo.delete_conversation(conversation)
        return conversation


    async def gdpr_delete_conversation(
        self,
        conversation_id: UUID,
        mode: GdprDeleteMode,
    ) -> dict:
        """Admin-driven GDPR Right-to-Erasure operation on a single conversation.

        Behavior depends on ``mode``:

        - ``SOFT`` (default): scrub ``custom_attributes.pii`` and flip the
          existing ``is_deleted`` flag. File Manager blobs are left in place so
          a mistaken soft-delete can still be reconciled without data loss.
        - ``ANONYMIZE``: scrub ``custom_attributes.pii``, redact PII inside
          each ``transcript_messages.text`` via ``redact_sensitive_substrings``,
          purge File Manager objects referenced by the transcript (and related
          fields), replace ``type=file`` payloads with placeholders, and stamp
          ``conversations.pii_redacted_at`` for auditing. The row stays visible so
          per-conversation analytics drilldowns keep working.
        - ``HARD``: purge File Manager attachments, then delegate to the
          existing internal ``delete_conversation`` path, which cascades to
          ``transcript_messages`` and ``conversation_analysis``. Supporting
          stores (Redis memory, RAG, recordings, audit snapshots) are purged as
          before. Daily analytics are rebuilt from the remaining logs; see
          ``GdprDeleteMode.HARD``.

        Always emits a structured log line ``gdpr.conversation_deleted`` so the
        action is traceable without introducing a dedicated audit table.
        """

        include_messages = mode in (GdprDeleteMode.ANONYMIZE, GdprDeleteMode.HARD)
        conversation = await self.conversation_repo.fetch_conversation_by_id(
            conversation_id, include_messages=include_messages
        )
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)

        actor_user_id = get_current_user_id()

        if mode == GdprDeleteMode.HARD:
            message_ids = [m.id for m in (conversation.messages or []) if getattr(m, "id", None)]
            recording_id = getattr(conversation, "recording_id", None)
            notes = await self.transcript_message_repo.get_issue_notes_by_conversation_id(conversation_id)
            note_ids = [note.id for note in notes]
            fm_ids = self._collect_gdpr_file_manager_attachment_ids(conversation)
            await self._gdpr_purge_file_manager_attachments(
                fm_ids, conversation_id=conversation_id
            )
            await self.conversation_repo.delete_conversation(conversation)
            await self._gdpr_purge_supporting_stores(
                conversation_id=conversation_id,
                message_ids=message_ids,
                recording_id=recording_id,
                note_ids=note_ids,
            )
            await invalidate_conversation_cache(conversation_id)
            logger.info(
                "gdpr.conversation_deleted conversation_id=%s mode=hard actor_user_id=%s",
                conversation_id,
                actor_user_id,
            )
            return {"conversation_id": str(conversation_id), "mode": mode.value}

        scrubbed_attrs = self._scrub_pii_from_custom_attributes(
            conversation.custom_attributes
        )

        if mode == GdprDeleteMode.SOFT:
            conversation.custom_attributes = scrubbed_attrs
            conversation.is_deleted = 1
            await self.conversation_repo.update_conversation(conversation)
            await invalidate_conversation_cache(conversation_id)
            logger.info(
                "gdpr.conversation_deleted conversation_id=%s mode=soft actor_user_id=%s",
                conversation_id,
                actor_user_id,
            )
            return {"conversation_id": str(conversation_id), "mode": mode.value}

        # ANONYMIZE: remove File Manager blobs first, then redact DB text.
        fm_ids = self._collect_gdpr_file_manager_attachment_ids(conversation)
        await self._gdpr_purge_file_manager_attachments(
            fm_ids, conversation_id=conversation_id
        )
        for message in conversation.messages or []:
            msg_type = (getattr(message, "type", None) or "").lower()
            if msg_type == "file":
                self._redact_file_transcript_message_text(message)
            elif message.text:
                message.text = redact_sensitive_substrings(message.text)
        notes = await self.transcript_message_repo.get_issue_notes_by_conversation_id(
            conversation_id
        )
        for note in notes:
            note.body = redact_sensitive_substrings(note.body)
        await self._gdpr_redact_agent_response_logs(conversation_id)

        conversation.custom_attributes = scrubbed_attrs
        conversation.pii_redacted_at = datetime.now(timezone.utc)
        if conversation.feedback:
            conversation.feedback = redact_sensitive_substrings(conversation.feedback)
        if conversation.negative_reason:
            conversation.negative_reason = redact_sensitive_substrings(
                conversation.negative_reason
            )

        await self.conversation_repo.update_conversation(conversation)
        await invalidate_conversation_cache(conversation_id)
        logger.info(
            "gdpr.conversation_deleted conversation_id=%s mode=anonymize actor_user_id=%s",
            conversation_id,
            actor_user_id,
        )
        return {"conversation_id": str(conversation_id), "mode": mode.value}

    async def _gdpr_redact_agent_response_logs(self, conversation_id: UUID) -> None:
        raw_responses = await self.agent_response_log_repo.get_raw_responses_by_conversation(conversation_id)
        for log_id, raw_response in raw_responses.items():
            try:
                redacted = json.dumps(redact_string_values(json.loads(raw_response)))
            except json.JSONDecodeError:
                redacted = redact_sensitive_substrings(raw_response)
            await self.agent_response_log_repo.update_raw_response(log_id, redacted)
        await self.audit_log_repo.delete_by_record_ids(list(raw_responses))

    @staticmethod
    def _scrub_pii_from_custom_attributes(custom_attributes: Optional[dict]) -> Optional[dict]:
        """Return a new ``custom_attributes`` dict with the ``pii`` namespace
        removed. Non-PII keys are preserved so existing workflow filters keep
        functioning."""
        if not custom_attributes:
            return custom_attributes
        scrubbed = dict(custom_attributes)
        scrubbed.pop("pii", None)
        return scrubbed or None


    async def cleanup_stale_conversations(self, cutoff_time: datetime):
        stale_conversations = await self.get_stale_conversations(cutoff_time)
        print(f"Got {len(stale_conversations)} stale conversations for cutoff time {cutoff_time}")

        deleted_count = 0
        finalized_count = 0
        failed_count = 0

        # Process the stale conversations
        for conversation in stale_conversations:
            if len(conversation.messages) < 3:
                # soft delete the conversation
                conversation.is_deleted = True
                await self.update_conversation(conversation)
                deleted_count += 1
                logger.info(f"Deleted stale conversation {conversation.id} (last updated: {conversation.updated_at})")
            else:
                try:
                    # Use the default KPI analyzer for finalization
                    await self.finalize_in_progress_conversation(conversation_id=conversation.id,
                            llm_analyst_id=seed_test_data.llm_analyst_kpi_analyzer_id, )
                    finalized_count += 1
                    logger.info(f"Finalized conversation {conversation.id} (last updated: {conversation.updated_at})")
                except Exception as e:
                    logger.error(f"Failed to finalize conversation {conversation.id}: {str(e)}")
                    failed_count += 1
                    try:
                        await self.conversation_repo.mark_analysis_attempt(
                            conversation.id, error=f"{type(e).__name__}: {e}")
                    except Exception:
                        logger.debug("Could not record the failed analysis attempt", exc_info=True)

            await invalidate_conversation_cache(conversation.id)

        return {
            "deleted_count": deleted_count, "finalized_count": finalized_count, "failed_count": failed_count,
            }


    async def get_topics_count(self) -> Dict[str, int]:
        raw: List[Tuple[str, int]] = await self.conversation_repo.get_topics_count()

        topic_counts: Dict[str, int] = {}
        total_count = 0

        for topic, count in raw:
            normalized_topic = topic or "Other"
            topic_counts[normalized_topic] = count
            total_count += count

        return {"total": total_count, "details": topic_counts}


    async def add_conversation_feedback(self, conversation_id: UUID, feedback: Feedback,
            feedback_message: str) -> ConversationModel:
        conversation = await self.conversation_repo.fetch_conversation_by_id(conversation_id)
        if not conversation:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)

        current_user_id = str(get_current_user_id())

        # Create feedback object
        feedback_object = {
            "feedback": feedback.value, "feedback_timestamp": datetime.now(timezone.utc).isoformat(),
            "feedback_user_id": current_user_id, "feedback_message": feedback_message,
            }

        # Get existing feedback array or create new one
        existing_feedback = (json.loads(conversation.feedback) if conversation.feedback else [])

        # Ensure it's a list (for backwards compatibility)
        if not isinstance(existing_feedback, list):
            existing_feedback = []

        # Check if user already has feedback in the array
        user_feedback_found = False
        for i, existing_feedback_item in enumerate(existing_feedback):
            if existing_feedback_item.get("feedback_user_id") == current_user_id:
                # Update existing feedback
                existing_feedback[i] = feedback_object
                user_feedback_found = True
                break

        # If user doesn't have existing feedback, add new one
        if not user_feedback_found:
            existing_feedback.append(feedback_object)

        conversation.feedback = json.dumps(existing_feedback)
        updated_conversation = await self.conversation_repo.update_conversation(conversation)
        return updated_conversation


    @cache(expire=300, namespace="conversations:get_conversation_by_id_with_operator_agent",
            key_builder=conversation_id_key_builder_full, coder=PickleCoder)
    async def get_conversation_by_id_with_operator_agent(self, conversation_id: UUID) -> Optional[
        ConversationWithOperatorAgentRead]:
        model = await self.conversation_repo.fetch_conversation_by_id_with_operator_agent(conversation_id)
        if model is None:
            return None
        return ConversationWithOperatorAgentRead.model_validate(model)
