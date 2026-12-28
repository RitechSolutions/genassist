import { getMLModelUsedBy, MLModelUsageWorkflow, MLModelUsedBy, MLModelVersion } from "@/services/mlModels";

/** Where a model is used. Workflows change outside this page, so it is always read again. */
export const usedByQuery = (modelId: string | undefined) => ({
  queryKey: ["ml-model-used-by", modelId],
  queryFn: () => getMLModelUsedBy(modelId as string),
  staleTime: 0,
});

type VersionTest = (versionId: string | null) => boolean;

/** The part of the usage whose nodes use a version the test accepts (null: the Active one). */
export const filterUsedBy = (usedBy: MLModelUsedBy, test: VersionTest): MLModelUsedBy => ({
  workflows: usedBy.workflows
    .map((workflow) => ({ ...workflow, nodes: workflow.nodes.filter((node) => test(node.version_id ?? null)) }))
    .filter((workflow) => workflow.nodes.length > 0),
  hidden: usedBy.hidden.filter((workflow) => workflow.version_ids.some((id) => test(id ?? null))),
  pipelines: [],
});

/** Who uses one version: nodes pinned to it and, for the Active version, nodes that follow it. */
export const versionUsedBy = (usedBy: MLModelUsedBy, version: MLModelVersion): MLModelUsedBy =>
  filterUsedBy(usedBy, (id) => (id === null ? version.stage === "active" : id === version.id));

export const inUse = (usedBy: MLModelUsedBy): MLModelUsedBy => ({
  workflows: usedBy.workflows.filter((workflow) => workflow.in_use),
  hidden: usedBy.hidden.filter((workflow) => workflow.in_use),
  pipelines: usedBy.pipelines,
});

export const isUsed = (usedBy: MLModelUsedBy): boolean => usedBy.workflows.length + usedBy.hidden.length > 0;

/**
 * Whom making another version Active touches: workflows in use whose nodes follow
 * the Active version and will switch, and those pinned to the version it retires,
 * which keep using it.
 */
export const activeChangeImpact = (
  usedBy: MLModelUsedBy,
  activeVersionId: string | undefined
): { switching: MLModelUsedBy; keeping: MLModelUsedBy } => {
  const running = inUse(usedBy);
  return {
    switching: filterUsedBy(running, (id) => id === null),
    keeping: filterUsedBy(running, (id) => id !== null && id === activeVersionId),
  };
};

export const usageWorkflowLabel = (workflow: MLModelUsageWorkflow): string =>
  `${workflow.agent_name || workflow.name} (version ${workflow.version})`;

/** "2 workflows you don't have access to", or null when there is none. */
export const hiddenLabel = (count: number): string | null =>
  count === 0 ? null : `${count} workflow${count === 1 ? "" : "s"} you don't have access to`;
