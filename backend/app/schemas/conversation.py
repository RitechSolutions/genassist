from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from datetime import datetime
from typing import Any, Optional

from app.schemas.conversation_analysis import ConversationAnalysisRead
from app.schemas.recording import RecordingRead
from app.schemas.transcript_message import TranscriptMessageRead
from app.schemas.agent_security_settings import AgentSecuritySettingsUpdate


class ConversationReadMarker(BaseModel):
    """Request body for marking a conversation read up to a message sequence.

    The reader's role (customer vs supervisor) is derived server-side from the
    authenticated principal, never trusted from the client — only the high-water
    ``last_read_sequence`` is supplied.
    """
    last_read_sequence: int = Field(..., ge=0)


class ConversationReadReceiptState(BaseModel):
    """Aggregate read state for a conversation: the last message sequence each
    human reader has seen. ``*_last_read_sequence`` is ``None`` when that reader
    has never sent a receipt. A message is "seen by role R" when its
    ``sequence_number <= R_last_read_sequence``."""
    customer_last_read_sequence: Optional[int] = None
    customer_last_read_at: Optional[datetime] = None
    supervisor_last_read_sequence: Optional[int] = None
    supervisor_last_read_at: Optional[datetime] = None
    supervisor_user_id: Optional[UUID] = None

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_receipts(cls, receipts) -> "ConversationReadReceiptState":
        """Fold the per-role receipt rows into a single flat state object."""
        state = cls()
        for receipt in receipts or []:
            if receipt.reader_role == "customer":
                state.customer_last_read_sequence = receipt.last_read_sequence
                state.customer_last_read_at = receipt.last_read_at
            elif receipt.reader_role == "supervisor":
                state.supervisor_last_read_sequence = receipt.last_read_sequence
                state.supervisor_last_read_at = receipt.last_read_at
                state.supervisor_user_id = receipt.reader_user_id
        return state


class InProgressPollResponse(BaseModel):
    """Lightweight response for in-progress conversation heartbeat polling (no WebSocket)."""
    status: str
    messages: list[TranscriptMessageRead] = []
    read_state: Optional[ConversationReadReceiptState] = None

    model_config = ConfigDict(from_attributes=True)


class AgentMinimalForCache(BaseModel):
    """Minimal agent schema for caching - contains only fields needed for security checks."""
    id: UUID
    name: str
    is_active: bool = False
    workflow_id: Optional[UUID] = None
    security_settings: Optional[AgentSecuritySettingsUpdate] = None

    model_config = ConfigDict(from_attributes=True)


class OperatorWithAgentForCache(BaseModel):
    """Operator schema with nested agent for caching."""
    id: UUID
    agent: Optional[AgentMinimalForCache] = None

    model_config = ConfigDict(from_attributes=True)


class ConversationWithOperatorAgentRead(BaseModel):
    """Conversation schema with operator and agent for caching in security dependencies."""
    id: UUID
    operator_id: UUID
    operator: Optional[OperatorWithAgentForCache] = None
    model_config = ConfigDict(from_attributes=True)


class ConversationBase(BaseModel):
    operator_id: UUID
    data_source_id: UUID | None = None
    recording_id: Optional[UUID]
    transcription: Optional[str] = None
    conversation_date: Optional[datetime]
    customer_id: Optional[UUID] | None = None
    thread_id: Optional[UUID] = None
    word_count: Optional[int] = None
    customer_ratio: Optional[int] = None
    agent_ratio: Optional[int] = None
    duration: Optional[int] = None
    status: Optional[str] = None
    conversation_type: Optional[str] = None
    finalize_llm_analyst_id: Optional[UUID] = None
    group_id: Optional[UUID] = None

    model_config = ConfigDict(
        from_attributes = True
    )


class ConversationCreate(ConversationBase):
    id: Optional[UUID] = None
    custom_attributes: Optional[dict[str, Any]] = None

class ConversationRead(ConversationBase):
    id: UUID
    created_at: datetime
    updated_at: datetime
    recording: Optional[RecordingRead] = None
    analysis: Optional[ConversationAnalysisRead] = None
    in_progress_hostility_score: Optional[int] = None
    supervisor_id: Optional[UUID] = None
    supervisor_username: Optional[str] = None
    topic: Optional[str] = None
    negative_reason: Optional[str] = None
    feedback: Optional[str] = None
    messages: Optional[list[TranscriptMessageRead]] = None
    thumbs_down_count: int = 0
    thumbs_up_count: int = 0
    custom_attributes: Optional[dict[str, Any]] = None
    agent_id: Optional[UUID] = None
    agent_name: Optional[str] = None
    read_state: Optional[ConversationReadReceiptState] = None
    slowest_reply_ms: Optional[int] = None
    total_cost_usd: Optional[float] = None
    cost_incomplete: Optional[bool] = None

    model_config = ConfigDict(
        from_attributes = True
    )


class ConversationFinalizedWithoutAnalysis(BaseModel):
    """Finalize answer when the conversation was closed but not analyzed. A finalize that
    did analyze answers the analysis itself; this one has no analysis fields."""
    conversation_id: UUID
    analysis_skipped: bool = True
    reason: str
    message: str
    agent_not_found: bool = False


class FinalizedConversationAnalysisRead(ConversationAnalysisRead):
    """Finalize answer with the analysis plus something the caller should be told, such as
    the conversation's agent no longer existing. Without such a note the plain analysis is
    answered."""
    message: str
    agent_not_found: bool = False


class ConversationPaginatedResponse(BaseModel):
    """Paginated response for conversations list."""
    items: list[ConversationRead]
    total: int
    page: int
    page_size: int
    has_more: bool

    model_config = ConfigDict(from_attributes=True)
