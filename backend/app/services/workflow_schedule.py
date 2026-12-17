import logging
from uuid import UUID
from typing import List, Optional

from injector import inject
from croniter import croniter, CroniterBadCronError

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.enums.workflow_schedule_enum import WorkflowScheduleRunStatus
from app.core.utils.uuid_utils import coerce_uuid
from app.repositories.agent import AgentRepository
from app.repositories.workflow import WorkflowRepository
from app.repositories.workflow_schedule import WorkflowScheduleRepository
from app.repositories.workflow_schedule_run import WorkflowScheduleRunRepository
from app.services.feature_flag import ML_REDESIGN_FLAG, FeatureFlagService
from app.schemas.workflow_schedule import (
    WorkflowScheduleCreate,
    WorkflowScheduleUpdate,
    WorkflowScheduleRead,
    WorkflowScheduleRunRead,
)

logger = logging.getLogger(__name__)

TRAIN_MODEL_NODE_TYPE = "trainModelNode"
WORKFLOW_EXECUTOR_NODE_TYPE = "workflowExecutorNode"
# How many Workflow Executor levels below the scheduled workflow are searched.
NESTED_WORKFLOW_DEPTH = 3

# With the ML redesign switch off, a retrain outside an ML Model
# Pipeline goes Active as soon as it finishes; with it on, it is a candidate.
TRAINING_GOES_ACTIVE_WARNING = (
    "This workflow trains a model. With the ML redesign switch off, a retrain of a model "
    "that already has an Active version goes Active as soon as it finishes. To keep it as "
    "a candidate for review, schedule it on the model's ML Model Pipeline instead."
)


def validate_cron_expression(cron: Optional[str]) -> bool:
    """Validate a 5-field cron expression. None/empty is treated as invalid here
    because a schedule requires a cron."""
    if cron is None or cron.strip() == "":
        return False
    try:
        return bool(croniter.is_valid(cron.strip()))
    except (CroniterBadCronError, ValueError):
        return False


@inject
class WorkflowScheduleService:
    """Business logic for workflow schedules and their run history."""

    def __init__(
        self,
        schedule_repository: WorkflowScheduleRepository,
        run_repository: WorkflowScheduleRunRepository,
        agent_repository: AgentRepository,
        feature_flags: FeatureFlagService,
        workflow_repository: WorkflowRepository,
    ):
        self.schedule_repository = schedule_repository
        self.run_repository = run_repository
        self.agent_repository = agent_repository
        self.feature_flags = feature_flags
        self.workflow_repository = workflow_repository

    async def _validate_agent(self, agent_id: UUID) -> None:
        agent = await self.agent_repository.get_by_id(agent_id)
        if not agent:
            raise AppException(
                error_key=ErrorKey.NOT_FOUND,
                error_detail="Agent not found",
            )

    async def _to_read(self, schedule) -> WorkflowScheduleRead:
        read = WorkflowScheduleRead.model_validate(schedule)
        last_run = await self.run_repository.get_last_run(schedule.id)
        if last_run:
            read.last_run_status = last_run.status
        return read

    async def _trains_a_model(self, nodes, workflow_id: UUID) -> bool:
        """Whether these nodes, or a workflow a Workflow Executor node among them
        runs (up to NESTED_WORKFLOW_DEPTH levels), have a Train Model node.

        Level by level, so a workflow reached by two routes is checked at its
        shallowest depth; ``seen`` only stops loops.
        """
        level, seen = [nodes], {workflow_id}
        for depth in range(NESTED_WORKFLOW_DEPTH + 1):
            next_ids = []
            for level_nodes in level:
                level_nodes = [n for n in (level_nodes or []) if isinstance(n, dict)]
                if any(n.get("type") == TRAIN_MODEL_NODE_TYPE for n in level_nodes):
                    return True
                if depth == NESTED_WORKFLOW_DEPTH:
                    continue
                for node in level_nodes:
                    if node.get("type") != WORKFLOW_EXECUTOR_NODE_TYPE:
                        continue
                    # A {{variable}} workflow id is only known when the node runs.
                    nested_id = coerce_uuid((node.get("data") or {}).get("workflowId"))
                    if nested_id is not None and nested_id not in seen:
                        seen.add(nested_id)
                        next_ids.append(nested_id)
            level = []
            for nested_id in next_ids:
                workflow = await self.workflow_repository.get_by_id(nested_id)
                if workflow:
                    level.append(workflow.nodes)
            if not level:
                return False
        return False

    async def _warnings(self, agent_id: UUID) -> List[str]:
        """Warnings about a schedule for this agent, on every save and every read.

        A schedule runs the agent's current workflow outside an ML Model
        Pipeline. With the ML redesign switch on, a Train Model retrain there is
        kept as a candidate, so there is nothing to say. With it off, the retrain
        goes Active at once, so a workflow with a Train Model node, directly or
        in a workflow a Workflow Executor node runs, gets a warning. Which model
        the node retrains is only known when it runs, so this is advice: the
        schedule is saved. The workflows and the switch can change after the
        save, so reads check again and the Scheduling page shows it on the row.
        A failed check never fails the save or the read: it runs in a savepoint,
        so a database error rolls back only the check, not the request's
        transaction.
        """
        db = getattr(self.agent_repository, "db", None)
        savepoint = None
        try:
            # Opening and releasing the savepoint are guarded too.
            if isinstance(db, AsyncSession):
                savepoint = await db.begin_nested()
            warnings = await self._check_for_training(agent_id)
            if savepoint is not None:
                await savepoint.commit()
            return warnings
        except Exception:
            logger.warning("Could not check schedule for agent %s for training nodes", agent_id, exc_info=True)
            if savepoint is not None:
                try:
                    await savepoint.rollback()
                except Exception:
                    logger.warning("Could not roll back the training check for agent %s", agent_id, exc_info=True)
            return []

    async def _check_for_training(self, agent_id: UUID) -> List[str]:
        if await self.feature_flags.is_enabled(ML_REDESIGN_FLAG):
            return []
        agent = await self.agent_repository.get_by_id_full(agent_id)
        workflow = agent.workflow if agent else None
        if workflow and await self._trains_a_model(workflow.nodes, workflow.id):
            return [TRAINING_GOES_ACTIVE_WARNING]
        return []

    async def create(self, data: WorkflowScheduleCreate) -> WorkflowScheduleRead:
        await self._validate_agent(data.agent_id)

        if not validate_cron_expression(data.cron_schedule):
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail="Invalid cron expression. Expected format: * * * * * (minute hour day month weekday)",
            )

        schedule = await self.schedule_repository.create(data)
        read = await self._to_read(schedule)
        read.warnings = await self._warnings(schedule.agent_id)
        return read

    async def get_by_id(self, schedule_id: UUID) -> WorkflowScheduleRead:
        schedule = await self.schedule_repository.get_by_id(schedule_id)
        read = await self._to_read(schedule)
        read.warnings = await self._warnings(schedule.agent_id)
        return read

    async def list(
        self, is_active: Optional[bool] = None
    ) -> List[WorkflowScheduleRead]:
        schedules = await self.schedule_repository.list(is_active=is_active)
        # One check per agent: several schedules often run the same workflow.
        by_agent: dict = {}
        reads = []
        for s in schedules:
            read = await self._to_read(s)
            if s.agent_id not in by_agent:
                by_agent[s.agent_id] = await self._warnings(s.agent_id)
            read.warnings = list(by_agent[s.agent_id])
            reads.append(read)
        return reads

    async def update(
        self, schedule_id: UUID, data: WorkflowScheduleUpdate
    ) -> WorkflowScheduleRead:
        schedule = await self.schedule_repository.get_by_id(schedule_id)

        if data.agent_id is not None:
            await self._validate_agent(data.agent_id)

        if data.cron_schedule is not None and not validate_cron_expression(
            data.cron_schedule
        ):
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail="Invalid cron expression. Expected format: * * * * * (minute hour day month weekday)",
            )

        updated = await self.schedule_repository.apply_update(schedule, data)
        read = await self._to_read(updated)
        read.warnings = await self._warnings(updated.agent_id)
        return read

    async def delete(self, schedule_id: UUID) -> None:
        # Ensures existence (raises NOT_FOUND) before soft-deleting.
        schedule = await self.schedule_repository.get_by_id(schedule_id)
        await self.schedule_repository.soft_delete(schedule)

    async def get_runs(
        self,
        schedule_id: UUID,
        status: Optional[WorkflowScheduleRunStatus] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[WorkflowScheduleRunRead]:
        # Ensures the schedule exists / is visible to this tenant.
        await self.schedule_repository.get_by_id(schedule_id)
        runs = await self.run_repository.list_by_schedule(
            schedule_id, status=status, limit=limit, offset=offset
        )
        return [WorkflowScheduleRunRead.model_validate(r) for r in runs]

    async def create_manual_run(self, schedule_id: UUID) -> WorkflowScheduleRunRead:
        """Create a PENDING run for an on-demand execution. The caller (route)
        is responsible for dispatching the Celery task."""
        schedule = await self.schedule_repository.get_by_id(schedule_id)
        run = await self.run_repository.create(
            schedule_id=schedule.id,
            agent_id=schedule.agent_id,
        )
        return WorkflowScheduleRunRead.model_validate(run)