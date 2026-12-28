"""Where a model is used: the workflows whose Inference nodes predict with it."""

from typing import Any, Iterable, Optional
from uuid import UUID

from injector import inject

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.repositories.ml_model_usage import WORKFLOW_EXECUTOR_NODE_TYPE, MLModelUsageRepository
from app.schemas.ml_model_usage import (
    MLModelHiddenUsage,
    MLModelUsageNode,
    MLModelUsagePipeline,
    MLModelUsageWorkflow,
    MLModelUsedBy,
)

INFERENCE_NODE_TYPE = "mlModelInferenceNode"
# How many workflows a refused delete names; the rest are counted.
NAMED_WORKFLOWS = 5


def _as_uuid(value: Any) -> Optional[UUID]:
    # A {{variable}} id is only known when the node runs.
    try:
        return UUID(str(value).strip())
    except ValueError:
        return None


def _nodes_of_type(nodes: Any, node_type: str) -> Iterable[tuple[dict, dict]]:
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict) and node.get("type") == node_type:
            data = node.get("data")
            yield node, data if isinstance(data, dict) else {}


def _inference_nodes(nodes: Any, model_id: UUID) -> list[MLModelUsageNode]:
    return [
        MLModelUsageNode(
            id=str(node.get("id") or ""),
            name=str(data.get("name") or data.get("label") or "ML Model Inference"),
            version_id=_as_uuid(data.get("modelVersionId")),
        )
        for node, data in _nodes_of_type(nodes, INFERENCE_NODE_TYPE)
        if _as_uuid(data.get("modelId")) == model_id
    ]


@inject
class MLModelUsageService:
    def __init__(self, repository: MLModelUsageRepository):
        self.repository = repository

    async def used_by(self, model_id: UUID, *, may_read_workflows: bool = True) -> MLModelUsedBy:
        """The workflows and training pipelines that use the model. A workflow outside
        the caller's groups is only counted, as every one is for a caller who may not
        read workflows."""
        found = [
            (row, nodes)
            for row in await self.repository.workflows_mentioning(model_id)
            if (nodes := _inference_nodes(row.nodes, model_id))
        ]
        in_use = await self._in_use({row.id for row, _ in found}, model_id)
        workflows, hidden = [], []
        for row, nodes in found:
            if row.agent_id is not None and row.live_agent_id is None and row.id not in in_use:
                # A leftover version of a deleted agent matters only while something runs it.
                continue
            if not (row.visible and may_read_workflows):
                hidden.append(
                    MLModelHiddenUsage(in_use=row.id in in_use, version_ids=[node.version_id for node in nodes])
                )
                continue
            workflows.append(
                MLModelUsageWorkflow(
                    workflow_id=row.id,
                    name=row.name,
                    version=row.version,
                    agent_id=row.live_agent_id,
                    agent_name=row.agent_name,
                    in_use=row.id in in_use,
                    nodes=nodes,
                )
            )
        workflows.sort(key=lambda workflow: not workflow.in_use)
        pipelines = [
            MLModelUsagePipeline(
                id=row.id,
                workflow_name=row.name if row.visible and may_read_workflows else None,
                workflow_version=row.version if row.visible and may_read_workflows else None,
                scheduled=bool(row.cron_schedule),
            )
            for row in await self.repository.pipelines(model_id)
        ]
        return MLModelUsedBy(workflows=workflows, hidden=hidden, pipelines=pipelines)

    async def ensure_not_in_use(self, model_id: UUID, *, may_read_workflows: bool = True) -> None:
        """Refuse (409) to delete a model that a workflow in use predicts with, naming the
        workflows the caller can see."""
        used_by = await self.used_by(model_id, may_read_workflows=may_read_workflows)
        named = [f"{w.agent_name or w.name} (version {w.version})" for w in used_by.workflows if w.in_use]
        unseen = sum(1 for workflow in used_by.hidden if workflow.in_use)
        if not named and not unseen:
            return
        users = named[:NAMED_WORKFLOWS]
        if len(named) > NAMED_WORKFLOWS:
            users.append(f"{len(named) - NAMED_WORKFLOWS} more")
        if unseen:
            users.append(f"{unseen} workflow{'' if unseen == 1 else 's'} you don't have access to")
        raise AppException(status_code=409, error_key=ErrorKey.ML_MODEL_IN_USE, error_variables=[", ".join(users)])

    async def _in_use(self, workflow_ids: set[UUID], model_id: UUID) -> set[UUID]:
        """Those of the workflows that run by themselves, or that one that does calls,
        through any number of Workflow Executor nodes."""
        if not workflow_ids:
            return set()
        running = await self.repository.running_workflow_ids(model_id)
        if workflow_ids <= running:
            return workflow_ids
        calls = {
            row.id: {_as_uuid(data.get("workflowId")) for _, data in _nodes_of_type(row.nodes, WORKFLOW_EXECUTOR_NODE_TYPE)}
            for row in await self.repository.workflows_calling_workflows()
        }
        reached, level = set(running), running
        while level:
            level = {called for caller in level for called in calls.get(caller, ()) if called is not None} - reached
            reached |= level
        return workflow_ids & reached
