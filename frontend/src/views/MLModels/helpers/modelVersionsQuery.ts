import { getMLModelVersions } from "@/services/mlModels";

/** A model's versions. The Versions list and the run history read the same cached copy. */
export const modelVersionsQuery = (modelId: string | undefined) => ({
  queryKey: ["ml-model-versions", modelId],
  queryFn: () => getMLModelVersions(modelId as string),
});
