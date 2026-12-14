from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel


class ReplySlowestStep(BaseModel):
    name: str
    ms: int


class ReplyToolCall(BaseModel):
    name: str
    status: Optional[str] = None


class AgentResponseLogSummaryRead(BaseModel):
    transcript_message_id: UUID
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    status: Optional[str] = None
    response_time_ms: Optional[int] = None
    step_count: Optional[int] = None
    slowest_step: Optional[ReplySlowestStep] = None
    failed_steps: Optional[List[str]] = None
    tool_calls: Optional[List[ReplyToolCall]] = None
    knowledge_articles: Optional[int] = None
