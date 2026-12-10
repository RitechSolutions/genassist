from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class AgentResponseLogModel(Base):
    """
    Stores the full raw agent response payload for a given transcript message.

    This is intended purely for debugging/traceability so we can later inspect
    exactly what the agent returned when a specific transcript message was created.
    """

    __tablename__ = "agent_response_logs"

    # Declared here so Alembic autogenerate knows these
    # partial indexes belong to the model and does not try to drop them
    __table_args__ = (
        Index(
            "uq_agent_response_logs_workflow_execution_id",
            "workflow_execution_id",
            unique=True,
            postgresql_where="workflow_execution_id IS NOT NULL",
        ),
        Index(
            "ix_agent_response_logs_logged_at",
            "logged_at",
            postgresql_where="is_deleted = 0",
        ),
        Index(
            "ix_agent_response_logs_failed_reply",
            "conversation_id",
            postgresql_where="is_deleted = 0 AND (status = 'failed' OR failed_steps <> '[]'::jsonb)",
        ),
        Index(
            "ix_agent_response_logs_response_time",
            "response_time_ms",
            "conversation_id",
            postgresql_where="is_deleted = 0 AND response_time_ms IS NOT NULL",
        ),
        Index(
            "ix_agent_response_logs_tool_calls",
            "tool_calls",
            postgresql_using="gin",
            postgresql_ops={"tool_calls": "jsonb_path_ops"},
            postgresql_where="is_deleted = 0 AND tool_calls IS NOT NULL",
        ),
    )

    transcript_message_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("transcript_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    conversation_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    raw_response: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="Full JSON-serialized agent_response as returned from the agent.",
    )

    input_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    workflow_execution_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    response_time_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    step_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    slowest_step: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True), nullable=True)
    failed_steps: Mapped[Optional[List[str]]] = mapped_column(JSONB(none_as_null=True), nullable=True)
    tool_calls: Mapped[Optional[List[dict]]] = mapped_column(JSONB(none_as_null=True), nullable=True)
    knowledge_articles: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    logged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    # Optional convenience relationships
    message = relationship("TranscriptMessageModel", lazy="joined")
    conversation = relationship("ConversationModel", lazy="joined")

