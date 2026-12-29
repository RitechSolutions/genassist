from app.db.base import Base
from typing import TYPE_CHECKING, Optional
from uuid import UUID
from sqlalchemy import (
    UUID,
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    inspect as sa_inspect,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
import datetime
from app.db.models.message_model import TranscriptMessageModel

if TYPE_CHECKING:
    from app.db.models.user import UserModel


class ConversationAnalysisModel(Base):
    __tablename__ = "conversation_analysis"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id"], ["conversations.id"], name="conversation_id_fk"
        ),
        PrimaryKeyConstraint("id", name="conversation_analysis_pkey"),
        UniqueConstraint(
            "conversation_id", name="uq_conversation_analysis_conversation_id"
        ),
        # is_deleted keeps the soft-delete filter on an index-only scan
        Index("ix_conversation_analysis_topic_subtopic", "topic", "subtopic", "is_deleted"),
    )

    conversation_id: Mapped[UUID] = mapped_column(UUID)
    topic: Mapped[Optional[str]] = mapped_column(String(255))
    subtopic: Mapped[Optional[str]] = mapped_column(String(255))
    summary: Mapped[Optional[str]] = mapped_column(Text)
    negative_sentiment: Mapped[Optional[int]] = mapped_column(Integer)
    positive_sentiment: Mapped[Optional[int]] = mapped_column(Integer)
    neutral_sentiment: Mapped[Optional[int]] = mapped_column(Integer)
    tone: Mapped[Optional[str]] = mapped_column(String(255))
    customer_satisfaction: Mapped[Optional[int]] = mapped_column(Integer)
    efficiency: Mapped[Optional[int]] = mapped_column(Integer)
    response_time: Mapped[Optional[int]] = mapped_column(Integer)
    quality_of_service: Mapped[Optional[int]] = mapped_column(Integer)
    operator_knowledge: Mapped[Optional[int]] = mapped_column(Integer)
    resolution_rate: Mapped[Optional[int]] = mapped_column(Integer)

    llm_analyst_id: Mapped[Optional[UUID]] = mapped_column(UUID)

    conversation: Mapped["ConversationModel"] = relationship(
        "ConversationModel", back_populates="analysis", uselist=False
    )


from app.db.events.group_scope import GroupScopedMixin  # noqa: E402


class ConversationModel(Base, GroupScopedMixin):
    """
    Agent-facing conversations. ``group_id`` is the user group that owns the agent
    (resolved from the agent's ``created_by`` user). It scopes dashboard notifications
    and complements ``created_by``-based group filtering for legacy rows where
    ``group_id`` is null.
    """
    __tablename__ = "conversations"
    __table_args__ = (
        ForeignKeyConstraint(["operator_id"], ["operators.id"], name="operator_id_fk"),
        ForeignKeyConstraint(
            ["recording_id"], ["recordings.id"], name="recording_id_fk"
        ),
        PrimaryKeyConstraint("id", name="conversations_pkey"),
        # Non-partial by design: analytics discovery scans soft-deleted rows too.
        # Created CONCURRENTLY by its migration; declared so autogenerate keeps it.
        Index("ix_conversations_updated_at", "updated_at"),
    )

    zendesk_ticket_id: Mapped[Optional[int]] = mapped_column(
        Integer, unique=True, nullable=True
    )

    data_source_id: Mapped[Optional[UUID]] = mapped_column(UUID)
    group_id: Mapped[Optional[UUID]] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    operator_id: Mapped[UUID] = mapped_column(UUID)
    recording_id: Mapped[Optional[UUID]] = mapped_column(UUID)
    conversation_date: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(True)
    )
    # TODO: remove transcription once the migration to transcript messages is done
    transcription: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    topic: Mapped[Optional[str]] = mapped_column(Text)
    feedback: Mapped[Optional[str]] = mapped_column(Text)
    negative_reason: Mapped[Optional[str]] = mapped_column(Text)
    customer_id: Mapped[Optional[UUID]] = mapped_column(UUID)
    word_count: Mapped[Optional[int]] = mapped_column(Integer)
    customer_ratio: Mapped[Optional[int]] = mapped_column(Integer)
    agent_ratio: Mapped[Optional[int]] = mapped_column(Integer)
    duration: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    thread_id: Mapped[Optional[UUID]] = mapped_column(UUID, index=True, nullable=True)

    status: Mapped[str] = mapped_column(String(255), server_default="finalized")
    supervisor_id: Mapped[Optional[UUID]] = mapped_column(UUID)
    in_progress_hostility_score: Mapped[int] = mapped_column(
        Integer, server_default=text("0")
    )
    hostility_messages_since_check: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    conversation_type: Mapped[str] = mapped_column(String(50), nullable=False)
    thumbs_down_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    thumbs_up_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    finalize_llm_analyst_id: Mapped[Optional[UUID]] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    # Backfill retry bookkeeping
    analysis_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    analysis_last_attempt_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    analysis_last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    hostility_slack_alerted_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    hostility_email_alerted_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    custom_attributes: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    pii_redacted_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    messages: Mapped[list["TranscriptMessageModel"]] = relationship(
        "TranscriptMessageModel",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="TranscriptMessageModel.sequence_number",
    )

    analysis: Mapped["ConversationAnalysisModel"] = relationship(
        "ConversationAnalysisModel", back_populates="conversation", uselist=False
    )
    recording = relationship(
        "RecordingModel", back_populates="conversation", uselist=False
    )
    operator = relationship("OperatorModel", back_populates="conversations")
    supervisor: Mapped[Optional["UserModel"]] = relationship(
        "UserModel",
        primaryjoin="foreign(ConversationModel.supervisor_id) == UserModel.id",
        uselist=False,
        viewonly=True,
    )

    @property
    def agent_id(self) -> Optional[UUID]:
        """Resolved AI agent id (via operator); requires operator.agent to be loaded."""
        operator = getattr(self, "operator", None)
        if operator is None:
            return None
        agent = getattr(operator, "agent", None)
        return agent.id if agent is not None else None

    @property
    def agent_name(self) -> Optional[str]:
        """Resolved AI agent display name; requires operator.agent to be loaded."""
        operator = getattr(self, "operator", None)
        if operator is None:
            return None
        agent = getattr(operator, "agent", None)
        return agent.name if agent is not None else None

    @property
    def supervisor_username(self) -> Optional[str]:
        """Login name for ``supervisor_id``; requires ``supervisor`` relationship loaded."""
        if self.supervisor_id is None:
            return None
        state = sa_inspect(self)
        if "supervisor" in state.unloaded:
            return None
        sup = self.supervisor
        return sup.username if sup is not None else None