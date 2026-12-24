/** What the five parts of the model page show, behind workflow.mlRedesign. */
import type { MLModel } from "@/interfaces/ml-model.interface";
import { getMLModelEvaluations, MLModelEvaluation, MLModelVersion } from "@/services/mlModels";

type Staged = Pick<MLModelVersion, "id" | "stage" | "version_number">;

export const liveVersion = <V extends Pick<MLModelVersion, "stage">>(versions: V[]): V | undefined =>
  versions.find((v) => v.stage === "active");

/** The version whose detail is shown: the picked one, else the live one, else the newest. */
export function shownVersion<V extends Staged>(versions: V[], pickedId: string | null): V | undefined {
  return (
    versions.find((v) => v.id === pickedId) ??
    liveVersion(versions) ??
    [...versions].sort((a, b) => b.version_number - a.version_number)[0]
  );
}

/**
 * How the live version is doing, from the endpoint Evaluations reads, so both show the
 * same numbers. The version is in the key: another one going live is read again.
 */
export const liveEvaluationQuery = (modelId: string | undefined, liveVersionId: string | undefined) => ({
  queryKey: ["ml-model-evaluations", modelId, liveVersionId],
  queryFn: async () => (await getMLModelEvaluations()).find((e) => e.model_id === modelId) ?? null,
  staleTime: 0,
});

/** The evaluation, only when it is of this version: the two are separate requests. */
export const evaluationOf = <E extends Pick<MLModelEvaluation, "live_version_number">>(
  evaluation: E | null | undefined,
  version: Pick<MLModelVersion, "version_number"> | undefined
): E | null =>
  evaluation && version && evaluation.live_version_number === version.version_number ? evaluation : null;

/** The server says the model doesn't exist, for example because it was deleted. */
export const isModelGone = (error: unknown): boolean =>
  (error as { response?: { data?: { error_key?: unknown } } } | null)?.response?.data?.error_key ===
  "ML_MODEL_NOT_FOUND";

export interface PromotionRule {
  title: string;
  text: string;
}

/**
 * When a run of the training pipeline may go live, scheduled or started by hand. It follows
 * what Train Model does with the model it trained (_register_model): kept as a candidate next
 * to a live version, or while a version waits for its first promotion; otherwise live at once.
 */
export function promotionRule(
  model: Pick<MLModel, "pkl_file" | "pkl_file_id">,
  versions: Pick<MLModelVersion, "stage" | "version_number">[]
): PromotionRule {
  const live = liveVersion(versions);
  if (live) {
    return {
      title: "Runs go live only when someone promotes them",
      text:
        `A run, scheduled or started by hand, keeps the model it trains as a candidate. v${live.version_number} stays ` +
        "live until a person promotes another version. If the inputs changed, Promote asks to confirm first.",
    };
  }
  const waiting = !model.pkl_file && !model.pkl_file_id && versions.some((v) => v.stage === "candidate");
  if (waiting) {
    return {
      title: "Runs go live only when someone promotes them",
      text:
        "Nothing is live yet and a version is waiting to be promoted, so a run, scheduled or started by hand, " +
        "keeps the model it trains as a candidate too.",
    };
  }
  return {
    title: "The next run that trains a model goes live by itself",
    text:
      "Nothing is live yet, so there is nothing to protect. After that, runs keep the model they train as a " +
      "candidate, and it goes live only when someone promotes it.",
  };
}
