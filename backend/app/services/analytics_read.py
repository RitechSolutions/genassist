import logging
from datetime import date, datetime
from uuid import UUID

from injector import inject

from app.repositories.analytics_read import AnalyticsReadRepository
from app.schemas.analytics import (
    AgentConversationStatusByAgent,
    AgentDailyStatsItem,
    AgentDailyStatsListResponse,
    AgentStatsSummaryResponse,
    NodeDailyStatsItem,
    NodeDailyStatsListResponse,
    NodeTypeBreakdownItem,
    NodeTypeBreakdownResponse,
)

logger = logging.getLogger(__name__)


class AnalyticsReadService:
    @inject
    def __init__(self, repo: AnalyticsReadRepository):
        self.repo = repo

    async def get_agents_for_group(self, group_id: UUID) -> list[dict]:
        return await self.repo.get_agents_for_group(group_id)

    async def get_agents(self) -> list[dict]:
        return await self.repo.get_agents()

    async def get_topic_counts(
        self,
        agent_id: UUID | None = None,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
    ) -> list[dict]:
        return await self.repo.get_topic_counts(agent_id=agent_id, from_date=from_date, to_date=to_date)

    async def get_busy_hours(
        self,
        from_datetime: datetime,
        to_datetime: datetime,
        zone: str,
        agent_id: UUID | None = None,
    ) -> list[dict]:
        return await self.repo.get_busy_hours(
            from_datetime=from_datetime, to_datetime=to_datetime, zone=zone, agent_id=agent_id
        )

    async def get_agent_daily_stats(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> AgentDailyStatsListResponse:
        rows = await self.repo.get_agent_daily_stats(
            agent_id=agent_id, group_id=group_id, from_date=from_date, to_date=to_date
        )
        items = [AgentDailyStatsItem.model_validate(r) for r in rows]
        return AgentDailyStatsListResponse(items=items, total=len(items))

    async def get_agent_stats_summary(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        *,
        activity_from_datetime: datetime | None = None,
        activity_to_datetime: datetime | None = None,
    ) -> AgentStatsSummaryResponse:
        summary = await self.repo.get_agent_stats_summary(
            agent_id=agent_id,
            group_id=group_id,
            from_date=from_date,
            to_date=to_date,
            activity_from_datetime=activity_from_datetime,
            activity_to_datetime=activity_to_datetime,
            include_conversation_counts=agent_id is not None,
        )
        by_agent: list[AgentConversationStatusByAgent] = []
        if agent_id is None:
            rows = await self.repo.get_conversation_status_counts(
                agent_id=agent_id,
                group_id=group_id,
                from_date=from_date,
                to_date=to_date,
                group_by_agent=True,
                activity_from_datetime=activity_from_datetime,
                activity_to_datetime=activity_to_datetime,
            )
            by_agent = [AgentConversationStatusByAgent.model_validate(r) for r in rows]
            derived = {
                "total_unique_conversations": sum(r["unique_conversations"] for r in rows),
                "total_finalized_conversations": sum(r["finalized_conversations"] for r in rows),
                "total_in_progress_conversations": sum(r["in_progress_conversations"] for r in rows),
            }
            for key, value in derived.items():
                summary.setdefault(key, value)
        return self._dict_to_summary(
            summary, agent_id, from_date, to_date, conversation_status_by_agent=by_agent
        )

    async def get_conversation_status_by_agent(
        self,
        from_date: date | None = None,
        to_date: date | None = None,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
    ) -> list[AgentConversationStatusByAgent]:
        rows = await self.repo.get_conversation_status_counts(
            agent_id=agent_id,
            group_id=group_id,
            from_date=from_date,
            to_date=to_date,
            group_by_agent=True,
        )
        return [AgentConversationStatusByAgent.model_validate(r) for r in rows]

    def _dict_to_summary(
        self,
        raw: dict,
        agent_id: UUID | None,
        from_date: date | None,
        to_date: date | None,
        *,
        conversation_status_by_agent: list[AgentConversationStatusByAgent] | None = None,
    ) -> AgentStatsSummaryResponse:
        return AgentStatsSummaryResponse(
            agent_id=agent_id,
            from_date=from_date,
            to_date=to_date,
            total_executions=raw["total_executions"],
            total_success=raw["total_success"],
            total_errors=raw["total_errors"],
            avg_response_ms=raw.get("avg_response_ms"),
            avg_success_rate=raw.get("avg_success_rate"),
            total_rag_used=raw["total_rag_used"],
            total_unique_conversations=raw["total_unique_conversations"],
            total_finalized_conversations=raw.get("total_finalized_conversations", 0),
            total_in_progress_conversations=raw.get("total_in_progress_conversations", 0),
            total_thumbs_up=raw.get("total_thumbs_up", 0),
            total_thumbs_down=raw.get("total_thumbs_down", 0),
            conversation_status_by_agent=conversation_status_by_agent or [],
        )

    async def get_agent_stats_summary_with_comparison(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> dict:
        data = await self.repo.get_agent_stats_summary_with_comparison(
            agent_id=agent_id, group_id=group_id, from_date=from_date, to_date=to_date
        )
        by_agent: list[AgentConversationStatusByAgent] = []
        if agent_id is None:
            rows = await self.repo.get_conversation_status_counts(
                agent_id=agent_id,
                group_id=group_id,
                from_date=from_date,
                to_date=to_date,
                group_by_agent=True,
            )
            by_agent = [AgentConversationStatusByAgent.model_validate(r) for r in rows]

        return {
            "current": self._dict_to_summary(
                data["current"],
                agent_id,
                from_date,
                to_date,
                conversation_status_by_agent=by_agent,
            ),
            "previous": self._dict_to_summary(data["previous"], agent_id, from_date, to_date)
            if data["previous"] is not None
            else None,
        }

    async def get_node_daily_stats(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        node_type: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> NodeDailyStatsListResponse:
        rows = await self.repo.get_node_daily_stats(
            agent_id=agent_id,
            group_id=group_id,
            node_type=node_type,
            from_date=from_date,
            to_date=to_date,
        )
        items = [NodeDailyStatsItem.model_validate(r) for r in rows]
        return NodeDailyStatsListResponse(items=items, total=len(items))

    async def get_node_type_breakdown(
        self,
        agent_id: UUID,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> NodeTypeBreakdownResponse:
        rows = await self.repo.get_node_type_breakdown(
            agent_id=agent_id, from_date=from_date, to_date=to_date
        )
        items = []
        for r in rows:
            exec_count = r["execution_count"] or 0
            success_count = r["success_count"] or 0
            success_rate = (success_count / exec_count) if exec_count > 0 else None
            items.append(
                NodeTypeBreakdownItem(
                    node_type=r["node_type"],
                    execution_count=exec_count,
                    success_count=success_count,
                    failure_count=r["failure_count"] or 0,
                    unique_conversations=r.get("unique_conversations", 0),
                    thumbs_up_count=r.get("thumbs_up_count", 0),
                    thumbs_down_count=r.get("thumbs_down_count", 0),
                    success_rate=success_rate,
                    avg_execution_ms=r.get("avg_execution_ms"),
                    total_execution_ms=r.get("total_execution_ms"),
                )
            )
        return NodeTypeBreakdownResponse(
            agent_id=agent_id,
            from_date=from_date,
            to_date=to_date,
            escalation_node_type=await self.repo.get_escalation_node_type(agent_id),
            items=items,
        )

    async def get_custom_attribute_keys(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
    ) -> list[str]:
        return await self.repo.get_custom_attribute_keys(agent_id=agent_id, group_id=group_id)

    async def get_custom_attribute_breakdown(
        self,
        key: str,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | datetime | None = None,
        to_date: date | datetime | None = None,
    ) -> list[dict]:
        return await self.repo.get_custom_attribute_breakdown(
            key=key,
            agent_id=agent_id,
            group_id=group_id,
            from_date=from_date,
            to_date=to_date,
        )
