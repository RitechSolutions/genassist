import json
from datetime import date, datetime
from typing import Annotated, Optional
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.utils.enums.conversation_status_enum import ConversationStatus
from app.core.utils.enums.sentiment_enum import Sentiment
from app.core.utils.enums.sort_direction_enum import SortDirection
from app.core.utils.enums.sort_field_enum import SortField
from app.schemas.agent_knowledge import KnowledgeBaseType


class PageFilter(BaseModel):
    skip: int = Field(0, ge=0, description="The number of rows to skip before returning results")
    limit: int = Field(20, ge=1, le=100, description="The number of rows to return per page")


class BaseFilterModel(PageFilter):
    from_date: Optional[date] = Field(None, description="Start date (YYYY-MM-DD)")
    to_date: Optional[datetime] = Field(None, description="End datetime (YYYY-MM-DD 23:59)")
    operator_id: Optional[UUID] = Field(None, description="Operator who made the conversation")
    order_by: Optional[SortField] = Field(SortField.CREATED_AT, description="Order by column name")
    sort_direction: Optional[SortDirection] = Field(SortDirection.DESC, description="Order by direction")


class UserListFilter(BaseFilterModel):
    deleted_only: bool = Field(False, description="Return only soft-deleted users")


class ConversationFilter(BaseFilterModel):
    conversation_status: Optional[list[ConversationStatus]] = Field(Query(None, description="Conversation statuses"))
    conversation_topics: Optional[list[str]] = Field(
        Query(
            None,
        ),
        description="Conversation topics decided by llm",
    )
    conversation_subtopics: Optional[list[str]] = Field(
        Query(None, description="Sub-topics decided by llm, only finalized conversations have one")
    )
    sentiment: Optional[Sentiment] = Field(None, description="Sentiment of the conversation")
    agent_id: Optional[UUID] = Field(None, description="Filter by agent ID")
    customer_satisfaction_min: Optional[int] = Field(None, ge=0, le=10, description="Min customer satisfaction score")
    customer_satisfaction_max: Optional[int] = Field(None, ge=0, le=10, description="Max customer satisfaction score")
    quality_of_service_min: Optional[int] = Field(None, ge=0, le=10, description="Min quality of service score")
    quality_of_service_max: Optional[int] = Field(None, ge=0, le=10, description="Max quality of service score")
    resolution_rate_min: Optional[int] = Field(None, ge=0, le=10, description="Min resolution rate score")
    resolution_rate_max: Optional[int] = Field(None, ge=0, le=10, description="Max resolution rate score")
    efficiency_min: Optional[int] = Field(None, ge=0, le=10, description="Min efficiency score")
    efficiency_max: Optional[int] = Field(None, ge=0, le=10, description="Max efficiency score")
    hostility_positive_max: Optional[int] = Field(
        None,
        ge=0,
        le=30,
        description="Sentiment intervals to decide based on hostility score if a live "
        "conversation should be considered neutral, positive or negative",
    )
    hostility_neutral_max: Optional[int] = Field(
        None,
        ge=0,
        le=49,
        description="Sentiment intervals to decide based on hostility score if a live "
        "conversation should be considered neutral, positive or negative",
    )

    minimum_hostility_score: Optional[int] = None
    include_messages: Optional[bool] = Field(True)
    customer_id: Optional[UUID] = Field(None, description="Customer ID")
    exclude_empty: Optional[bool] = Field(None, description="Exclude conversations with zero word count")
    from_create_datetime_messages: Optional[datetime] = Field(None, description="Start datetime message was created")
    to_create_datetime_messages: Optional[datetime] = Field(None, description="End datetime message was created")
    workflow_id: Optional[UUID] = Field(None, description="Filter conversations by the workflow used by the agent")
    search: Optional[str] = Field(None, description="Search conversations by topic or message (case-insensitive)")
    email: Optional[str] = Field(
        None,
        description=(
            "Search conversations by an email address: matches "
            "custom_attributes.pii.requester_email exactly (case-insensitive) and "
            "falls back to full-text search over transcript_messages.text. Used "
            "primarily for GDPR Right-to-Erasure flows."
        ),
    )
    id_suffix: Optional[str] = Field(None, description="Filter conversations by any substring of the UUID (e.g. the displayed '#').")
    custom_attributes: Optional[str] = Field(
        None,
        description='JSON-encoded custom attribute filters, e.g. {"region": "Germany"}',
    )
    failed_step: Optional[bool] = Field(None, description="Only conversations with a failed reply")
    slow_over: Optional[int] = Field(
        None, ge=1, le=86400, description="Only conversations with a reply the user waited longer than this many seconds for"
    )
    cost_over: Optional[float] = Field(
        None, ge=0, allow_inf_nan=False, description="Only conversations whose total cost in dollars is over this"
    )
    tool: Optional[str] = Field(None, max_length=255, description="Only conversations where this tool was called")
    tool_failed: Optional[bool] = Field(None, description="With tool: only when that call failed")

    @property
    def custom_attributes_dict(self) -> dict[str, str] | None:
        if not self.custom_attributes:
            return None
        try:
            parsed = json.loads(self.custom_attributes)
            return parsed if isinstance(parsed, dict) else None
        except (json.JSONDecodeError, TypeError):
            return None


class MessageIssueSummaryFilter(BaseModel):
    from_date: Optional[date] = Field(None, description="Start date (YYYY-MM-DD)")
    to_date: Optional[datetime] = Field(None, description="End datetime (YYYY-MM-DD 23:59)")
    agent_id: Optional[UUID] = Field(None, description="Filter by agent ID")
    topic: Optional[str] = Field(None, description="Conversation topic, as shown in the list")
    subtopic: Optional[str] = Field(None, description="Conversation sub-topic, as shown in the list")
    search: Optional[Annotated[str, StringConstraints(strip_whitespace=True)]] = Field(
        None,
        description="Case-insensitive match on the comment or any of its notes",
    )


class ToolOptionsFilter(BaseModel):
    from_date: Optional[date] = Field(None, description="Start date (YYYY-MM-DD)")
    to_date: Optional[datetime] = Field(None, description="End datetime (YYYY-MM-DD 23:59)")
    agent_id: Optional[UUID] = Field(None, description="Filter by agent ID")


class MessageIssueFilter(BaseFilterModel, MessageIssueSummaryFilter):
    status: Optional[list[Annotated[str, StringConstraints(max_length=50)]]] = Field(
        Query(None, description="Filter by tracked resolution status; repeat the param to match any of several")
    )
    feedback_id: Optional[UUID] = Field(None, description="Only this comment, for a shared link")


class ApiKeysFilter(BaseFilterModel):
    user_id: Optional[UUID] = Field(None, description="Agent who's user owns the api key")


class RecordingFilter(BaseFilterModel):
    operator_id: Optional[UUID] = None


class OperatorListFilter(PageFilter):
    """Query params for the paginated operator list"""
    search: Optional[str] = Field(None, description="Case-insensitive substring match on operator first or last name")


class ApiKeyListFilter(PageFilter):
    """Query params for the paginated API key list"""
    search: Optional[str] = Field(None, description="Case-insensitive substring match on API key name")


class KnowledgeBaseListFilter(PageFilter):
    """Query params for the paginated knowledge base list"""
    search: Optional[str] = Field(None, description="Case-insensitive substring match on name or description")
    type: Optional[KnowledgeBaseType] = Field(None, description="Exact knowledge base type, e.g. file or url")


class AgentResponseLogFilter(BaseModel):
    conversation_id: UUID
    node_type: Optional[str] = Field(None, description="Filter by node type found in state.nodeExecutionStatus[*].type")


class AuditLogFilter(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    start_date: Optional[datetime] = Field(None, alias="date_from", description="Filter logs from this date")
    end_date: Optional[datetime] = Field(None, alias="date_to", description="Filter logs until this date")
    action: Optional[str] = Field(None, description="Filter by action type (Insert, Update, Delete)")
    table_name: Optional[str] = Field(None, description="Filter by table name")
    entity_id: Optional[UUID] = Field(None, description="Filter by record UUID")
    modified_by: Optional[UUID] = Field(None, alias="user", description="Filter by user UUID who made the change")
    limit: Optional[int] = Field(None, ge=1, le=500, description="Max number of rows to return")
    offset: Optional[int] = Field(None, ge=0, description="Number of rows to skip before returning results")
    before_modified_at: Optional[datetime] = Field(
        None, description="Cursor: modified_at of the last row already shown, exactly as the API returned it"
    )
    before_id: Optional[int] = Field(
        None, description="Cursor: id of the last row already shown; used only with before_modified_at"
    )
