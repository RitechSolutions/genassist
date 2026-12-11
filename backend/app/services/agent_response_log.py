import json
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from injector import inject

from app.core.utils.sensitive_data_utils import mask_step_credentials
from app.db.models.agent_response_log import AgentResponseLogModel
from app.repositories.agent_response_log import AgentResponseLogRepository
from app.schemas.agent_response_log import AgentResponseLogSummaryRead
from app.schemas.filter import AgentResponseLogFilter
from app.schemas.dynamic_form_schemas.nodes import NODE_TYPE_LABELS
from app.services.reply_summary import summarize_reply

logger = logging.getLogger(__name__)


def _summary_or_empty(agent_response: Any) -> Dict[str, Any]:
    try:
        return summarize_reply(agent_response)
    except Exception:
        logger.warning("Failed to summarise an agent response", exc_info=True)
        return {}


def _summary_from_raw(raw_response: str) -> Dict[str, Any]:
    try:
        return _summary_or_empty(json.loads(raw_response))
    except json.JSONDecodeError:
        return {}


def _with_fallback(fields: Dict[str, Any]) -> Dict[str, Any]:
    raw_response = fields.pop("unsummarised_raw_response", None)
    if raw_response is None:
        return fields
    stored = {key: value for key, value in fields.items() if value is not None}
    return {**_summary_from_raw(raw_response), **stored}


_REPLY_STATUS_FIELDS = ("status", "failed_steps", "tool_calls")


@inject
class AgentResponseLogService:
    """
    Service layer for agent response logging.
    """

    def __init__(self, repo: AgentResponseLogRepository):
        self.repo = repo

    async def log_response_for_message(
        self,
        conversation_id: UUID,
        transcript_message_id: UUID,
        agent_response: Dict[str, Any],
        workflow_execution_id: str | None = None,
        response_time_ms: int | None = None,
    ):
        """
        Persist the raw agent response for later debugging.
        Extracts token_usage and cost_usd when present.
        ``workflow_execution_id`` correlates the log to the usage ledger.
        """
        token_usage = agent_response.get("token_usage") or {}
        input_tokens = token_usage.get("input_tokens")
        output_tokens = token_usage.get("output_tokens")
        total_tokens = token_usage.get("total_tokens")
        cost_usd = agent_response.get("cost_usd")

        return await self.repo.log_response(
            conversation_id=conversation_id,
            transcript_message_id=transcript_message_id,
            raw_response=mask_step_credentials(agent_response),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            workflow_execution_id=workflow_execution_id,
            summary={**_summary_or_empty(agent_response), "response_time_ms": response_time_ms},
        )

    async def get_log_for_message(
        self,
        transcript_message_id: UUID,
    ):
        """
        Get the stored agent response log for a given transcript message id.
        """
        return await self.repo.get_by_transcript_message_id(transcript_message_id)

    def get_reply_status(self, log_entry: AgentResponseLogModel) -> Dict[str, Any]:
        fields = {key: getattr(log_entry, key) for key in _REPLY_STATUS_FIELDS}
        if log_entry.status is None:
            fields["unsummarised_raw_response"] = log_entry.raw_response
        summary = _with_fallback(fields)
        return {key: summary.get(key) for key in _REPLY_STATUS_FIELDS}

    async def get_reply_summaries(self, conversation_id: UUID) -> List[AgentResponseLogSummaryRead]:
        rows = await self.repo.get_reply_summary_rows(conversation_id)
        return [AgentResponseLogSummaryRead.model_validate(_with_fallback(dict(row))) for row in rows]

    async def get_logs_by_filter(
        self,
        agent_response_log_filter: AgentResponseLogFilter,
    ) -> List:
        """
        Get agent response logs matching the given filter.
        """
        return await self.repo.get_by_filter(agent_response_log_filter)

    async def build_enrichment_context(
        self,
        conversation_id: Optional[UUID],
        enrichment_keys: List[str],
    ) -> str:
        """
        Build a context string from enabled enrichment keys for prompt injection.
        Each enabled key is resolved by querying the agent response logs for the
        relevant node type and appending a human-readable fact line.
        """
        if not conversation_id or not enrichment_keys:
            return ""

        lines = []

        if "zendesk_ticket_created" in enrichment_keys:
            logs = await self.get_logs_by_filter(
                AgentResponseLogFilter(
                    conversation_id=conversation_id,
                    node_type="zendeskTicketNode",
                )
            )
            lines.append(f"- Zendesk ticket created: {'Yes' if logs else 'No'}")

        if "knowledge_base_used" in enrichment_keys:
            logs = await self.get_logs_by_filter(
                AgentResponseLogFilter(
                    conversation_id=conversation_id,
                    node_type="knowledgeBaseNode",
                )
            )
            lines.append(f"- Knowledge base queried: {'Yes' if logs else 'No'}")

        for key in enrichment_keys:
            if key.startswith("node:"):
                node_type = key[5:]
                label = NODE_TYPE_LABELS.get(node_type, node_type)
                logs = await self.get_logs_by_filter(
                    AgentResponseLogFilter(
                        conversation_id=conversation_id,
                        node_type=node_type,
                    )
                )
                lines.append(f"- {label} node used: {'Yes' if logs else 'No'}")

        return "\n".join(lines)

