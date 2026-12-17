import logging
from datetime import date, datetime, time, timezone

from app.core.utils.analytics_agent_scope import (
    get_authorized_agents,
    get_authorized_agents_for_group,
    resolve_authorized_agent_ids,
    resolve_scoped_agent_ids,
)
from app.core.utils.date_time_utils import previous_period
from app.core.utils.enums.conversation_status_enum import ConversationStatus
from uuid import UUID

from injector import inject
from sqlalchemy import Integer, case, cast, extract, false, func, or_, select

from app.db.models.agent import AgentModel
from app.db.models.agent_execution_daily_stats import AgentExecutionDailyStatsModel
from app.db.models.agent_response_log import AgentResponseLogModel
from app.db.models.conversation import ConversationAnalysisModel, ConversationModel
from app.db.models.node_execution_daily_stats import NodeExecutionDailyStatsModel
from app.db.models.operator import OperatorModel
from app.db.session_types import ReadOnlySession

logger = logging.getLogger(__name__)


def _apply_agent_ids(stmt, column, agent_ids: list[UUID] | None):
    if agent_ids is None:
        return stmt
    if not agent_ids:
        return stmt.where(false())
    if len(agent_ids) == 1:
        return stmt.where(column == agent_ids[0])
    return stmt.where(column.in_(agent_ids))


class AnalyticsReadRepository:
    @inject
    def __init__(self, db: ReadOnlySession):
        self.db = db

    async def get_agents_for_group(self, group_id: UUID) -> list[dict]:
        return await get_authorized_agents_for_group(self.db, group_id)

    async def get_agents(self) -> list[dict]:
        return await get_authorized_agents(self.db)

    async def get_agent_daily_stats(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[AgentExecutionDailyStatsModel]:
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id, group_id)
        if agent_ids is not None and not agent_ids:
            return []

        stmt = select(AgentExecutionDailyStatsModel).where(
            AgentExecutionDailyStatsModel.is_deleted == 0
        )
        stmt = _apply_agent_ids(stmt, AgentExecutionDailyStatsModel.agent_id, agent_ids)
        if from_date is not None:
            stmt = stmt.where(AgentExecutionDailyStatsModel.stat_date >= from_date)
        if to_date is not None:
            stmt = stmt.where(AgentExecutionDailyStatsModel.stat_date <= to_date)
        stmt = stmt.order_by(AgentExecutionDailyStatsModel.stat_date)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_node_daily_stats(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        node_type: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[NodeExecutionDailyStatsModel]:
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id, group_id)
        if agent_ids is not None and not agent_ids:
            return []

        stmt = select(NodeExecutionDailyStatsModel).where(
            NodeExecutionDailyStatsModel.is_deleted == 0
        )
        stmt = _apply_agent_ids(stmt, NodeExecutionDailyStatsModel.agent_id, agent_ids)
        if node_type is not None:
            stmt = stmt.where(NodeExecutionDailyStatsModel.node_type == node_type)
        if from_date is not None:
            stmt = stmt.where(NodeExecutionDailyStatsModel.stat_date >= from_date)
        if to_date is not None:
            stmt = stmt.where(NodeExecutionDailyStatsModel.stat_date <= to_date)
        stmt = stmt.order_by(NodeExecutionDailyStatsModel.stat_date, NodeExecutionDailyStatsModel.node_type)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    def _conversations_with_activity_subquery(
        self,
        agent_ids: list[UUID] | None,
        from_date: date | None,
        to_date: date | None,
        group_id: UUID | None = None,
        activity_from_datetime: datetime | None = None,
        activity_to_datetime: datetime | None = None,
    ):
        """One row per (conversation, agent) with activity in the range."""
        if (activity_from_datetime is None) != (activity_to_datetime is None):
            raise ValueError("activity bounds must be supplied together")

        conditions = [AgentResponseLogModel.is_deleted == 0]
        if activity_from_datetime is not None and activity_to_datetime is not None:
            conditions.append(AgentResponseLogModel.logged_at >= activity_from_datetime)
            conditions.append(AgentResponseLogModel.logged_at < activity_to_datetime)
        else:
            if from_date is not None:
                start = datetime.combine(from_date, time.min, tzinfo=timezone.utc)
                conditions.append(AgentResponseLogModel.logged_at >= start)
            if to_date is not None:
                end = datetime.combine(to_date, time.max, tzinfo=timezone.utc)
                conditions.append(AgentResponseLogModel.logged_at <= end)

        stmt = (
            select(
                ConversationModel.id.label("conversation_id"),
                AgentModel.id.label("agent_id"),
                ConversationModel.status.label("status"),
            )
            .select_from(AgentResponseLogModel)
            .join(
                ConversationModel,
                AgentResponseLogModel.conversation_id == ConversationModel.id,
            )
            .join(OperatorModel, ConversationModel.operator_id == OperatorModel.id)
            .join(AgentModel, AgentModel.operator_id == OperatorModel.id)
            .where(*conditions)
            .distinct()
        )
        if group_id is not None:
            scope = [ConversationModel.group_id == group_id]
            if agent_ids is not None and len(agent_ids) == 1:
                scope.append(AgentModel.id == agent_ids[0])
            elif agent_ids:
                scope.append(AgentModel.id.in_(agent_ids))
            stmt = stmt.where(or_(*scope))
        else:
            stmt = _apply_agent_ids(stmt, AgentModel.id, agent_ids)
        return stmt.subquery()

    async def get_conversation_status_counts(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        *,
        group_by_agent: bool = False,
        activity_from_datetime: datetime | None = None,
        activity_to_datetime: datetime | None = None,
    ) -> list[dict]:
        """
        Distinct conversations with agent activity in the period, split by current status.

        Unlike summing daily stats rows, each conversation is counted once using its
        present status (finalized vs in_progress/takeover).
        """
        agent_ids = await resolve_scoped_agent_ids(self.db, agent_id, group_id)
        if agent_ids is not None and not agent_ids and group_id is None:
            if group_by_agent:
                return []
            return [
                {
                    "total_unique_conversations": 0,
                    "total_finalized_conversations": 0,
                    "total_in_progress_conversations": 0,
                }
            ]

        finalized = ConversationStatus.FINALIZED.value
        active_statuses = (
            ConversationStatus.IN_PROGRESS.value,
            ConversationStatus.TAKE_OVER.value,
        )
        activity = self._conversations_with_activity_subquery(
            agent_ids,
            from_date,
            to_date,
            group_id=group_id,
            activity_from_datetime=activity_from_datetime,
            activity_to_datetime=activity_to_datetime,
        )

        if group_by_agent:
            stmt = (
                select(
                    activity.c.agent_id,
                    func.count(activity.c.conversation_id).label("unique_conversations"),
                    func.coalesce(
                        func.sum(
                            case((activity.c.status == finalized, 1), else_=0)
                        ),
                        0,
                    ).label("finalized_conversations"),
                    func.coalesce(
                        func.sum(
                            case(
                                (activity.c.status.in_(active_statuses), 1),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("in_progress_conversations"),
                )
                .group_by(activity.c.agent_id)
            )
            result = await self.db.execute(stmt)
            return [dict(r) for r in result.mappings().all()]

        stmt = select(
            func.count(activity.c.conversation_id).label("total_unique_conversations"),
            func.coalesce(
                func.sum(case((activity.c.status == finalized, 1), else_=0)),
                0,
            ).label("total_finalized_conversations"),
            func.coalesce(
                func.sum(
                    case(
                        (activity.c.status.in_(active_statuses), 1),
                        else_=0,
                    )
                ),
                0,
            ).label("total_in_progress_conversations"),
        ).select_from(activity)

        result = await self.db.execute(stmt)
        row = result.mappings().one()
        return [dict(row)]

    async def get_agent_stats_summary(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        *,
        activity_from_datetime: datetime | None = None,
        activity_to_datetime: datetime | None = None,
        include_conversation_counts: bool = True,
    ) -> dict:
        """Daily-stat totals for the period, plus the conversation counts for the same window"""
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id, group_id)
        if agent_ids is not None and not agent_ids and group_id is None:
            return {
                "total_executions": 0,
                "total_success": 0,
                "total_errors": 0,
                "avg_response_ms": None,
                "avg_success_rate": None,
                "total_rag_used": 0,
                "total_thumbs_up": 0,
                "total_thumbs_down": 0,
                "total_unique_conversations": 0,
                "total_finalized_conversations": 0,
                "total_in_progress_conversations": 0,
            }

        row: dict
        if agent_ids is not None and not agent_ids:
            row = {
                "total_executions": 0,
                "total_success": 0,
                "total_errors": 0,
                "avg_response_ms": None,
                "avg_success_rate": None,
                "total_rag_used": 0,
                "total_thumbs_up": 0,
                "total_thumbs_down": 0,
            }
        else:
            stmt = select(
                func.coalesce(func.sum(AgentExecutionDailyStatsModel.execution_count), 0).label("total_executions"),
                func.coalesce(func.sum(AgentExecutionDailyStatsModel.success_count), 0).label("total_success"),
                func.coalesce(func.sum(AgentExecutionDailyStatsModel.error_count), 0).label("total_errors"),
                (
                    func.sum(
                        AgentExecutionDailyStatsModel.avg_response_ms
                        * AgentExecutionDailyStatsModel.execution_count
                    )
                    / func.nullif(func.sum(AgentExecutionDailyStatsModel.execution_count), 0)
                ).label("avg_response_ms"),
                func.avg(AgentExecutionDailyStatsModel.avg_success_rate).label("avg_success_rate"),
                func.coalesce(func.sum(AgentExecutionDailyStatsModel.rag_used_count), 0).label("total_rag_used"),
                func.coalesce(func.sum(AgentExecutionDailyStatsModel.thumbs_up_count), 0).label("total_thumbs_up"),
                func.coalesce(func.sum(AgentExecutionDailyStatsModel.thumbs_down_count), 0).label("total_thumbs_down"),
            ).where(AgentExecutionDailyStatsModel.is_deleted == 0)

            stmt = _apply_agent_ids(stmt, AgentExecutionDailyStatsModel.agent_id, agent_ids)
            if from_date is not None:
                stmt = stmt.where(AgentExecutionDailyStatsModel.stat_date >= from_date)
            if to_date is not None:
                stmt = stmt.where(AgentExecutionDailyStatsModel.stat_date <= to_date)

            result = await self.db.execute(stmt)
            row = dict(result.mappings().one())

        if include_conversation_counts:
            conv_rows = await self.get_conversation_status_counts(
                agent_id=agent_id,
                group_id=group_id,
                from_date=from_date,
                to_date=to_date,
                group_by_agent=False,
                activity_from_datetime=activity_from_datetime,
                activity_to_datetime=activity_to_datetime,
            )
            row.update(conv_rows[0])
        return row

    async def get_agent_stats_summary_with_comparison(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> dict:
        """Return current summary, previous-period summary, and computed deltas."""
        current = await self.get_agent_stats_summary(agent_id, group_id, from_date, to_date)

        if from_date is None or to_date is None:
            return {"current": current, "previous": None}

        prev_from, prev_to = previous_period(from_date, to_date)
        previous = await self.get_agent_stats_summary(agent_id, group_id, prev_from, prev_to)

        return {"current": current, "previous": previous}

    async def get_node_type_breakdown(
        self,
        agent_id: UUID,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[dict]:
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id=agent_id)
        if not agent_ids:
            return []

        stmt = select(
            NodeExecutionDailyStatsModel.node_type,
            func.sum(NodeExecutionDailyStatsModel.execution_count).label("execution_count"),
            func.sum(NodeExecutionDailyStatsModel.success_count).label("success_count"),
            func.sum(NodeExecutionDailyStatsModel.failure_count).label("failure_count"),
            (
                func.sum(NodeExecutionDailyStatsModel.total_execution_ms)
                / func.nullif(func.sum(NodeExecutionDailyStatsModel.execution_count), 0)
            ).label("avg_execution_ms"),
            func.sum(NodeExecutionDailyStatsModel.total_execution_ms).label("total_execution_ms"),
            func.coalesce(func.sum(NodeExecutionDailyStatsModel.unique_conversations), 0).label("unique_conversations"),
            func.coalesce(func.sum(NodeExecutionDailyStatsModel.thumbs_up_count), 0).label("thumbs_up_count"),
            func.coalesce(func.sum(NodeExecutionDailyStatsModel.thumbs_down_count), 0).label("thumbs_down_count"),
        ).where(
            NodeExecutionDailyStatsModel.agent_id == agent_id,
            NodeExecutionDailyStatsModel.is_deleted == 0,
        )

        if from_date is not None:
            stmt = stmt.where(NodeExecutionDailyStatsModel.stat_date >= from_date)
        if to_date is not None:
            stmt = stmt.where(NodeExecutionDailyStatsModel.stat_date <= to_date)

        stmt = stmt.group_by(NodeExecutionDailyStatsModel.node_type).order_by(
            func.sum(NodeExecutionDailyStatsModel.execution_count).desc()
        )

        result = await self.db.execute(stmt)
        rows = result.mappings().all()
        return [dict(r) for r in rows]

    async def get_escalation_node_type(self, agent_id: UUID) -> str | None:
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id=agent_id)
        if not agent_ids:
            return None
        stmt = select(AgentModel.escalation_node_type).where(AgentModel.id == agent_id, AgentModel.is_deleted == 0)
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def get_topic_counts(
        self,
        agent_id: UUID | None = None,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
    ) -> list[dict]:
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id=agent_id)
        if agent_ids is not None and not agent_ids:
            return []

        topic = func.initcap(func.trim(ConversationAnalysisModel.topic)).label("topic")
        stmt = select(topic, func.count(ConversationAnalysisModel.id).label("count")).join(
            ConversationModel, ConversationAnalysisModel.conversation_id == ConversationModel.id
        )
        if agent_id is not None:
            stmt = stmt.join(AgentModel, AgentModel.operator_id == ConversationModel.operator_id).where(
                AgentModel.id == agent_id
            )
        if from_date is not None:
            stmt = stmt.where(ConversationModel.conversation_date >= from_date)
        if to_date is not None:
            stmt = stmt.where(ConversationModel.conversation_date <= to_date)
        result = await self.db.execute(stmt.group_by(topic))
        return [dict(r) for r in result.mappings().all()]

    async def get_busy_hours(
        self,
        from_datetime: datetime,
        to_datetime: datetime,
        zone: str,
        agent_id: UUID | None = None,
    ) -> list[dict]:
        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id=agent_id)
        if agent_ids is not None and not agent_ids:
            return []

        started = func.timezone(zone, ConversationModel.conversation_date)
        weekday = cast(extract("isodow", started), Integer).label("weekday")
        hour = cast(extract("hour", started), Integer).label("hour")
        stmt = (
            select(weekday, hour, func.count().label("count"))
            .select_from(ConversationModel)
            .where(
                ConversationModel.conversation_date >= from_datetime,
                ConversationModel.conversation_date < to_datetime,
            )
        )
        if agent_id is not None:
            stmt = stmt.join(AgentModel, AgentModel.operator_id == ConversationModel.operator_id).where(
                AgentModel.id == agent_id
            )
        result = await self.db.execute(stmt.group_by(weekday, hour))
        return [dict(r) for r in result.mappings().all()]

    async def get_custom_attribute_keys(
        self,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
    ) -> list[str]:
        """Return custom attribute keys marked as useInFilter in the workflow."""
        from app.db.models.workflow import WorkflowModel
        from app.core.utils.custom_attributes import get_filterable_keys

        agent_ids = await resolve_authorized_agent_ids(self.db, agent_id, group_id)
        if agent_ids is not None and not agent_ids:
            return []

        if agent_ids is not None:
            stmt = (
                select(WorkflowModel.nodes)
                .join(AgentModel, AgentModel.workflow_id == WorkflowModel.id)
                .where(AgentModel.id.in_(agent_ids))
            )
        else:
            stmt = select(WorkflowModel.nodes)

        result = await self.db.execute(stmt)
        rows = result.all()

        keys: set[str] = set()
        for (nodes,) in rows:
            keys.update(get_filterable_keys(nodes))

        return sorted(keys)

    async def get_custom_attribute_breakdown(
        self,
        key: str,
        agent_id: UUID | None = None,
        group_id: UUID | None = None,
        from_date: date | datetime | None = None,
        to_date: date | datetime | None = None,
    ) -> list[dict]:
        """Group conversations by a custom attribute value with avg analysis scores."""
        agent_ids = await resolve_scoped_agent_ids(self.db, agent_id, group_id)
        if agent_ids is not None and not agent_ids and group_id is None:
            return []

        attr_value = ConversationModel.custom_attributes[key].astext.label("value")

        stmt = (
            select(
                attr_value,
                func.count(ConversationModel.id).label("conversation_count"),
                func.avg(ConversationAnalysisModel.customer_satisfaction).label("avg_satisfaction"),
                func.avg(ConversationAnalysisModel.resolution_rate).label("avg_resolution_rate"),
                func.avg(ConversationAnalysisModel.efficiency).label("avg_efficiency"),
                func.avg(ConversationAnalysisModel.quality_of_service).label("avg_quality"),
            )
            .outerjoin(ConversationAnalysisModel, ConversationAnalysisModel.conversation_id == ConversationModel.id)
            .join(OperatorModel, ConversationModel.operator_id == OperatorModel.id)
            .join(AgentModel, AgentModel.operator_id == OperatorModel.id)
            .where(ConversationModel.custom_attributes[key].astext.isnot(None))
        )

        if group_id is not None:
            scope = [ConversationModel.group_id == group_id]
            if agent_ids is not None and len(agent_ids) == 1:
                scope.append(AgentModel.id == agent_ids[0])
            elif agent_ids:
                scope.append(AgentModel.id.in_(agent_ids))
            stmt = stmt.where(or_(*scope))
        else:
            stmt = _apply_agent_ids(stmt, AgentModel.id, agent_ids)
        if from_date is not None:
            stmt = stmt.where(
                func.coalesce(ConversationModel.conversation_date, ConversationModel.created_at) >= from_date
            )
        if to_date is not None:
            stmt = stmt.where(
                func.coalesce(ConversationModel.conversation_date, ConversationModel.created_at) <= to_date
            )

        stmt = stmt.group_by(attr_value).order_by(func.count(ConversationModel.id).desc())

        result = await self.db.execute(stmt)
        rows = result.mappings().all()
        return [dict(r) for r in rows]
