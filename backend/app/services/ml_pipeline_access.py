"""What a model's pipelines and runs show to someone who may not see their workflow."""

import re
from typing import Any, List, Optional, TypeVar, Union
from uuid import UUID

from fastapi import Request
from fastapi_injector import Injected

from app.auth.ml_promote import may_read_workflows
from app.repositories.ml_model_usage import MLModelUsageRepository
from app.schemas.ml_model_pipeline import (
    ArtifactType,
    MLModelPipelineArtifactRead,
    MLModelPipelineConfigRead,
    MLModelPipelineRunRead,
)

HIDDEN_RUN_ERROR = "This run failed. The reason is only shown to people who can open its workflow."

# What a Train Model result says about the model it made. The rest of a run's
# output (every step's result, the input, tool calls) describes the workflow,
# and so does "model_name": it is the name of the workflow's Train Model step.
_TRAINING_RESULT_FIELDS = (
    "success",
    "model_type",
    "model_file_path",
    "pkl_file_id",
    "ml_model_id",
    "target_column",
    "feature_columns",
    "training_samples",
    "validation_samples",
    "metrics",
    "baseline",
    "scoring",
    "quality_gate",
)

PipelineItem = TypeVar("PipelineItem", bound=Union[MLModelPipelineConfigRead, MLModelPipelineRunRead])


def _neutral_file(path: Any) -> str:
    """The path of a model file without its name, which holds the name of the step that made it."""
    return re.sub(r"[^/\\]*?(\.\w+)?$", r"model\1", str(path or ""), count=1)


def training_result(execution_output: Any) -> Optional[dict]:
    """The run's output with only its training result, or None when it trained no model."""
    output = execution_output.get("output") if isinstance(execution_output, dict) else None
    if not isinstance(output, dict) or output.get("success") is not True or "model_file_path" not in output:
        return None
    shown = {field: output[field] for field in _TRAINING_RESULT_FIELDS if field in output}
    return {"output": {**shown, "model_file_path": _neutral_file(output["model_file_path"])}}


def _without_workflow(item: PipelineItem) -> PipelineItem:
    changes: dict = {"workflow": None, "workflow_hidden": True}
    if isinstance(item, MLModelPipelineRunRead):
        changes["execution_output"] = training_result(item.execution_output)
        # The message names the step that failed and can repeat its data.
        changes["error_message"] = HIDDEN_RUN_ERROR if item.error_message else None
    return item.model_copy(update=changes)


class MLPipelineAccess:
    """Applies the rule of the model's "Used by" list: a workflow is shown to a caller
    who may read workflows and has it in their groups. Admins see every workflow."""

    def __init__(self, repository: MLModelUsageRepository, may_read: bool):
        self.repository = repository
        self.may_read = may_read

    async def limit(self, items: List[PipelineItem]) -> List[PipelineItem]:
        visible = await self._visible({item.workflow_id for item in items})
        return [item if item.workflow_id in visible else _without_workflow(item) for item in items]

    async def limit_one(self, item: PipelineItem) -> PipelineItem:
        return (await self.limit([item]))[0]

    async def limit_files(
        self, run_id: UUID, files: List[MLModelPipelineArtifactRead]
    ) -> List[MLModelPipelineArtifactRead]:
        """A run's files. When the workflow is hidden, only the model file, without its
        own name: the others are the data its steps wrote."""
        if not files:
            return files
        workflow_id = await self.repository.run_workflow_id(run_id)
        if workflow_id in await self._visible({workflow_id}):
            return files
        return [
            file.model_copy(
                update={
                    "artifact_name": _neutral_file(file.artifact_name),
                    "artifact_path": _neutral_file(file.artifact_path),
                }
            )
            for file in files
            if file.artifact_type == ArtifactType.MODEL_FILE
        ]

    async def _visible(self, workflow_ids: set) -> set:
        if not self.may_read or not workflow_ids:
            return set()
        return await self.repository.visible_workflow_ids(workflow_ids)


async def pipeline_access(
    request: Request, repository: MLModelUsageRepository = Injected(MLModelUsageRepository)
) -> MLPipelineAccess:
    return MLPipelineAccess(repository, may_read=may_read_workflows(request))
