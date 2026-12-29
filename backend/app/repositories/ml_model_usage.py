from typing import Iterable, List, Optional
from uuid import UUID

from injector import inject
from sqlalchemy import Text, and_, cast, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.events.group_scope import GROUP_SCOPE_BYPASS_FLAG, get_group_scope_clause
from app.db.events.soft_delete import SOFT_DELETE_FLAG
from app.db.models.agent import AgentModel
from app.db.models.mcp_server import MCPServerModel, MCPServerWorkflowModel
from app.db.models.ml_model import MLModel
from app.db.models.ml_model_pipeline import MLModelPipelineConfig, MLModelPipelineRun
from app.db.models.workflow import WorkflowModel

WORKFLOW_EXECUTOR_NODE_TYPE = "workflowExecutorNode"


@inject
class MLModelUsageRepository:
    """Reads which workflows mention a model. The queries see every workflow, whatever
    the caller's groups, and say in ``visible`` which ones the caller may be told about."""

    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _visible():
        """The workflow's agent is in the caller's groups; without a live agent, its creator is."""
        agent_scope = get_group_scope_clause(AgentModel)
        creator_scope = get_group_scope_clause(WorkflowModel)
        return or_(
            and_(AgentModel.id.is_not(None), true() if agent_scope is None else agent_scope),
            and_(AgentModel.id.is_(None), true() if creator_scope is None else creator_scope),
        ).label("visible")

    async def visible_workflow_ids(self, workflow_ids: Iterable[UUID]) -> set[UUID]:
        """Those of the workflows the caller may be told about. A deleted workflow counts
        too: its pipeline runs stay, and who may see them doesn't change."""
        result = await self.db.execute(
            select(WorkflowModel.id)
            .outerjoin(AgentModel, and_(AgentModel.id == WorkflowModel.agent_id, AgentModel.is_deleted == 0))
            .where(WorkflowModel.id.in_(list(workflow_ids)), self._visible())
            .execution_options(**{GROUP_SCOPE_BYPASS_FLAG: True, SOFT_DELETE_FLAG: True})
        )
        return set(result.scalars().all())

    async def run_workflow_id(self, run_id: UUID) -> Optional[UUID]:
        result = await self.db.execute(select(MLModelPipelineRun.workflow_id).where(MLModelPipelineRun.id == run_id))
        return result.scalar_one_or_none()

    async def workflows_mentioning(self, model_id: UUID) -> List:
        """Live workflow versions with the model's id in their nodes. The caller reads
        the nodes: the id may be there for another reason than an Inference node."""
        nodes_text = cast(WorkflowModel.nodes, Text)
        result = await self.db.execute(
            select(
                WorkflowModel.id,
                WorkflowModel.name,
                WorkflowModel.version,
                WorkflowModel.agent_id,
                WorkflowModel.nodes,
                AgentModel.id.label("live_agent_id"),
                AgentModel.name.label("agent_name"),
                self._visible(),
            )
            .outerjoin(AgentModel, and_(AgentModel.id == WorkflowModel.agent_id, AgentModel.is_deleted == 0))
            .where(
                WorkflowModel.is_deleted == 0,
                or_(nodes_text.ilike(f"%{model_id}%"), nodes_text.ilike(f"%{model_id.hex}%")),
            )
            .order_by(WorkflowModel.name, WorkflowModel.created_at.desc())
            .execution_options(**{GROUP_SCOPE_BYPASS_FLAG: True})
        )
        return list(result.all())

    async def running_workflow_ids(self, model_id: UUID) -> set[UUID]:
        """Live workflow versions something runs by itself: an agent's current version,
        one an MCP server exposes, one another model's pipeline trains with, and one
        without an agent, which is run directly, unless it only trains this model:
        its pipeline goes with the model."""
        by_agent = select(AgentModel.workflow_id).where(AgentModel.is_deleted == 0, AgentModel.workflow_id.is_not(None))
        by_mcp = (
            select(MCPServerWorkflowModel.workflow_id)
            .join(MCPServerModel, MCPServerModel.id == MCPServerWorkflowModel.mcp_server_id)
            .where(MCPServerModel.is_deleted == 0, MCPServerWorkflowModel.is_deleted == 0)
        )
        by_pipeline = (
            select(MLModelPipelineConfig.workflow_id)
            .join(MLModel, MLModel.id == MLModelPipelineConfig.model_id)
            .where(MLModelPipelineConfig.is_deleted == 0, MLModel.is_deleted == 0, MLModel.id != model_id)
        )
        own_pipeline = select(MLModelPipelineConfig.workflow_id).where(
            MLModelPipelineConfig.is_deleted == 0, MLModelPipelineConfig.model_id == model_id
        )
        result = await self.db.execute(
            select(WorkflowModel.id)
            .where(
                WorkflowModel.is_deleted == 0,
                or_(
                    and_(WorkflowModel.agent_id.is_(None), WorkflowModel.id.not_in(own_pipeline)),
                    WorkflowModel.id.in_(by_agent),
                    WorkflowModel.id.in_(by_mcp),
                    WorkflowModel.id.in_(by_pipeline),
                ),
            )
            .execution_options(**{GROUP_SCOPE_BYPASS_FLAG: True})
        )
        return set(result.scalars().all())

    async def workflows_calling_workflows(self) -> List:
        """Id and nodes of the live workflow versions with a Workflow Executor node."""
        result = await self.db.execute(
            select(WorkflowModel.id, WorkflowModel.nodes).where(
                WorkflowModel.is_deleted == 0,
                WorkflowModel.nodes.contains([{"type": WORKFLOW_EXECUTOR_NODE_TYPE}]),
            )
        )
        return list(result.all())

    async def pipelines(self, model_id: UUID) -> List:
        result = await self.db.execute(
            select(
                MLModelPipelineConfig.id,
                MLModelPipelineConfig.cron_schedule,
                WorkflowModel.name,
                WorkflowModel.version,
                self._visible(),
            )
            .join(WorkflowModel, WorkflowModel.id == MLModelPipelineConfig.workflow_id)
            .outerjoin(AgentModel, and_(AgentModel.id == WorkflowModel.agent_id, AgentModel.is_deleted == 0))
            .where(MLModelPipelineConfig.model_id == model_id, MLModelPipelineConfig.is_deleted == 0)
            .order_by(MLModelPipelineConfig.created_at)
            .execution_options(**{GROUP_SCOPE_BYPASS_FLAG: True})
        )
        return list(result.all())
