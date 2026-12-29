import React from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Badge } from "@/components/badge";
import { Skeleton } from "@/components/skeleton";
import { MLModelUsedBy, MLModelVersion } from "@/services/mlModels";
import { HIDDEN_WORKFLOW } from "../helpers/pipelineRuns";
import { activeChangeImpact, hiddenLabel, isUsed, usageWorkflowLabel, usedByQuery } from "../helpers/usedBy";

/** The workflows of a usage, each with its Inference nodes; hidden ones are only counted. */
export const UsedByList: React.FC<{
  usedBy: MLModelUsedBy;
  // Names the version a pinned node uses.
  versions?: MLModelVersion[];
  empty?: string;
}> = ({ usedBy, versions = [], empty = "No workflow uses this model." }) => {
  const nodeLabel = (node: { name: string; version_id?: string | null }) => {
    if (!node.version_id) return `${node.name}: follows Active`;
    const version = versions.find((v) => v.id === node.version_id);
    return `${node.name}: pinned to ${version ? `v${version.version_number}` : "one version"}`;
  };
  const hiddenInUse = hiddenLabel(usedBy.hidden.filter((w) => w.in_use).length);
  const hiddenSaved = hiddenLabel(usedBy.hidden.filter((w) => !w.in_use).length);

  if (!isUsed(usedBy) && usedBy.pipelines.length === 0) {
    return <p className="text-sm text-muted-foreground">{empty}</p>;
  }
  return (
    <ul className="divide-y rounded-md border text-sm" data-testid="model-used-by">
      {usedBy.workflows.map((workflow) => (
        <li key={workflow.workflow_id} className="flex flex-wrap items-center gap-x-2 gap-y-1 px-4 py-2">
          {workflow.agent_id ? (
            <Link
              className="font-medium underline-offset-2 hover:underline"
              // The builder opens the agent's current version unless told which one.
              to={`/ai-agents/workflow/${workflow.agent_id}?version=${workflow.workflow_id}`}
            >
              {usageWorkflowLabel(workflow)}
            </Link>
          ) : (
            <span className="font-medium">{usageWorkflowLabel(workflow)}</span>
          )}
          <Badge
            variant={workflow.in_use ? "default" : "secondary"}
            title={workflow.in_use ? undefined : "A saved version that nothing runs. It doesn't block deleting the model."}
          >
            {workflow.in_use ? "In use" : "Saved version"}
          </Badge>
          <span className="text-muted-foreground">{workflow.nodes.map(nodeLabel).join(" · ")}</span>
        </li>
      ))}
      {hiddenInUse && <li className="px-4 py-2 text-muted-foreground">{hiddenInUse}</li>}
      {hiddenSaved && <li className="px-4 py-2 text-muted-foreground">Saved versions of {hiddenSaved}</li>}
      {usedBy.pipelines.map((pipeline) => (
        <li key={pipeline.id} className="flex flex-wrap items-center gap-2 px-4 py-2">
          <span className="font-medium">
            {pipeline.workflow_name
              ? `${pipeline.workflow_name} (version ${pipeline.workflow_version})`
              : HIDDEN_WORKFLOW}
          </span>
          <Badge variant="outline">Trains this model</Badge>
          {pipeline.scheduled && <span className="text-muted-foreground">on a schedule</span>}
        </li>
      ))}
    </ul>
  );
};

/** The model's "Used by" list, on its page behind workflow.mlRedesign. */
export const ModelUsedBy: React.FC<{ modelId: string; versions?: MLModelVersion[] }> = ({ modelId, versions }) => {
  const query = useQuery(usedByQuery(modelId));
  if (query.isPending) return <Skeleton className="h-10 w-full" />;
  if (!query.data) return <p className="text-sm text-destructive">Couldn't load where this model is used.</p>;
  return <UsedByList usedBy={query.data} versions={versions} />;
};

/** Before another version is made Active: which workflows switch to it, and which stay on the retired one. */
export const ActiveChangeWarning: React.FC<{
  usedBy: MLModelUsedBy | undefined;
  failed: boolean;
  activeVersion?: MLModelVersion;
  versions?: MLModelVersion[];
}> = ({ usedBy, failed, activeVersion, versions }) => {
  if (!usedBy) {
    return failed ? (
      <p className="text-sm text-destructive">Couldn't check which workflows use this model.</p>
    ) : (
      <Skeleton className="h-10 w-full" />
    );
  }
  const { switching, keeping } = activeChangeImpact(usedBy, activeVersion?.id);
  if (!isUsed(switching) && !isUsed(keeping)) {
    return <p className="text-sm text-muted-foreground">No workflow in use is affected.</p>;
  }
  return (
    <div
      className="space-y-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:bg-amber-500/10"
      data-testid="active-change-warning"
    >
      {isUsed(switching) && (
        <div className="space-y-1">
          <p>These workflows follow the Active version and will switch to this one:</p>
          <UsedByList usedBy={switching} versions={versions} />
        </div>
      )}
      {isUsed(keeping) && (
        <div className="space-y-1">
          <p>These are pinned to v{activeVersion?.version_number}, which will be retired. They keep using it:</p>
          <UsedByList usedBy={keeping} versions={versions} />
        </div>
      )}
    </div>
  );
};
