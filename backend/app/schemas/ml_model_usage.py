from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class MLModelUsageNode(BaseModel):
    """An Inference node that uses the model."""

    id: str
    name: str
    version_id: Optional[UUID] = Field(None, description="The version the node is pinned to; null when it follows Active.")


class MLModelUsageWorkflow(BaseModel):
    """A saved workflow version with Inference nodes that use the model."""

    workflow_id: UUID
    name: str
    version: str
    agent_id: Optional[UUID] = None
    agent_name: Optional[str] = None
    in_use: bool = Field(description="False for a saved version that nothing runs. Only versions in use block a delete.")
    nodes: list[MLModelUsageNode]


class MLModelHiddenUsage(BaseModel):
    """A workflow outside the caller's groups: counted, never named."""

    in_use: bool
    version_ids: list[Optional[UUID]] = Field(description="The versions its nodes are pinned to; null for one that follows Active.")


class MLModelUsagePipeline(BaseModel):
    """A training pipeline of the model. It goes with the model, so it doesn't block a delete."""

    id: UUID
    workflow_name: Optional[str] = Field(None, description="Null when the workflow is outside the caller's groups.")
    workflow_version: Optional[str] = None
    scheduled: bool


class MLModelUsedBy(BaseModel):
    workflows: list[MLModelUsageWorkflow]
    hidden: list[MLModelHiddenUsage]
    pipelines: list[MLModelUsagePipeline]
