from typing import Any, Dict, List
from uuid import UUID
import json

from injector import inject
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import case, select, update

from app.db.models.agent_response_log import AgentResponseLogModel
from app.repositories.db_repository import DbRepository
from app.schemas.filter import AgentResponseLogFilter


@inject
class AgentResponseLogRepository(DbRepository[AgentResponseLogModel]):
    """
    Repository for persisting and querying agent response logs.
    """

    def __init__(self, db: AsyncSession):
        super().__init__(AgentResponseLogModel, db)

    async def log_response(
        self,
        conversation_id: UUID,
        transcript_message_id: UUID,
        raw_response: Dict[str, Any],
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        total_tokens: int | None = None,
        cost_usd: float | None = None,
        workflow_execution_id: str | None = None,
        summary: Dict[str, Any] | None = None,
    ) -> AgentResponseLogModel:
        """
        Create a log entry for a given transcript message with the full agent response.
        """
        entry = AgentResponseLogModel(
            conversation_id=conversation_id,
            transcript_message_id=transcript_message_id,
            raw_response=json.dumps(raw_response),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            workflow_execution_id=workflow_execution_id,
            **(summary or {}),
        )
        # A replayed execution hits the partial unique index on workflow_execution_id.
        # The savepoint rolls back alone, so the first row and the outer transaction
        # survive, but the IntegrityError still re-raises to the caller
        async with self.db.begin_nested():
            self.db.add(entry)
            await self.db.flush()
        # The request/task transaction boundary owns the commit; the savepoint above
        # has already flushed the row (and isolates the partial-unique-index conflict).
        await self.db.refresh(entry)
        return entry

    async def get_by_transcript_message_id(
        self,
        transcript_message_id: UUID,
    ) -> AgentResponseLogModel | None:
        """
        Fetch a log entry by the transcript (message) id.
        """
        stmt = select(AgentResponseLogModel).where(
            AgentResponseLogModel.transcript_message_id == transcript_message_id
        )
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def get_reply_summary_rows(self, conversation_id: UUID) -> List[Any]:
        log = AgentResponseLogModel
        stmt = select(
            log.transcript_message_id,
            log.input_tokens,
            log.output_tokens,
            log.total_tokens,
            log.cost_usd,
            log.status,
            log.response_time_ms,
            log.step_count,
            log.slowest_step,
            log.failed_steps,
            log.tool_calls,
            log.knowledge_articles,
            case((log.status.is_(None), log.raw_response)).label("unsummarised_raw_response"),
        ).where(log.conversation_id == conversation_id)
        return list((await self.db.execute(stmt)).mappings().all())

    async def get_by_conversation_ids(
        self,
        conversation_ids: List[UUID],
    ) -> List[AgentResponseLogModel]:
        """Fetch all agent response logs for a list of conversation IDs in a single query."""
        stmt = select(AgentResponseLogModel).where(
            AgentResponseLogModel.conversation_id.in_(conversation_ids)
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_by_filter(
        self,
        agent_response_log_filter: AgentResponseLogFilter,
    ) -> List[AgentResponseLogModel]:
        """
        Fetch log entries matching the given filter.
        conversation_id is applied at the DB level; node_type is applied
        in Python by inspecting raw_response.row_agent_response.state.nodeExecutionStatus[*].type.
        """
        stmt = select(AgentResponseLogModel).where(
            AgentResponseLogModel.conversation_id == agent_response_log_filter.conversation_id
        )
        result = await self.db.execute(stmt)
        rows = result.scalars().all()

        if agent_response_log_filter.node_type is None:
            return list(rows)

        matched = []
        for row in rows:
            try:
                payload = json.loads(row.raw_response)
                node_statuses = payload.get("row_agent_response", {}).get("state", {}).get("nodeExecutionStatus", [])
                if isinstance(node_statuses, dict):
                    node_statuses = node_statuses.values()
                if any(n.get("type") == agent_response_log_filter.node_type for n in node_statuses):
                    matched.append(row)
            except (json.JSONDecodeError, AttributeError):
                continue

        return matched

    async def get_raw_responses_by_conversation(self, conversation_id: UUID) -> Dict[UUID, str]:
        stmt = select(AgentResponseLogModel.id, AgentResponseLogModel.raw_response).where(
            AgentResponseLogModel.conversation_id == conversation_id
        )
        result = await self.db.execute(stmt)
        return {row[0]: row[1] for row in result.all()}

    async def update_raw_response(self, log_id: UUID, raw_response: str) -> None:
        stmt = (
            update(AgentResponseLogModel)
            .where(AgentResponseLogModel.id == log_id)
            .values(raw_response=raw_response)
        )
        await self.db.execute(stmt)
        await self.db.flush()
