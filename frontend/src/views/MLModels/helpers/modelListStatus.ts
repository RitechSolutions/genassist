/**
 * How each model is doing, for its row in the ML Models list: its live version,
 * last training, score against the baseline and last run.
 */
import { formatDate } from "@/helpers/utils";
import { getMLModelEvaluations, MLModelEvaluation } from "@/services/mlModels";
import type { BaselineComparison } from "@/views/TestSuites/helpers/baselineGrade";
import { evaluateModel } from "@/views/TestSuites/helpers/modelAttention";
import { isCrossValidated } from "@/views/TestSuites/helpers/mlModelEvaluation";

export const NONE_YET = "None yet";

/** Always re-read on opening: a run or a promotion may have changed it since. */
export const modelEvaluationsQuery = {
  queryKey: ["ml-model-evaluations"],
  queryFn: getMLModelEvaluations,
  staleTime: 0,
};

export interface ModelListStatus {
  /** null when no version is live. */
  liveVersion: number | null;
  lastTrained: {
    /** The newest training of any version; null when there is none on record. */
    at: string | null;
    /** What to show without a date. */
    empty: string;
    /** Set when the live version isn't the one trained last. */
    liveNote: string | null;
  };
  score: {
    comparison: BaselineComparison | null;
    hasBaseline: boolean;
    crossValidated: boolean;
  };
  /** The newest finished pipeline run; null when none has finished. */
  lastRun: { status: "completed" | "failed"; endedAt: string | null } | null;
}

function lastTrained(source: MLModelEvaluation): ModelListStatus["lastTrained"] {
  const { live_version_number: live, trained_at: liveAt } = source;
  // The live version's date can come from its run alone, which last_trained_at doesn't count,
  // and runs from before versions were kept are apart from both.
  const at = [liveAt, source.last_trained_at, source.last_unversioned_training_at].reduce(
    (newest, date) => (date && (!newest || new Date(date) > new Date(newest)) ? date : newest),
    null
  );
  if (!at) {
    // An uploaded or older file was trained, but nothing says when.
    return { at: null, empty: source.has_versions ? "Not recorded" : NONE_YET, liveNote: null };
  }
  let liveNote: string | null = null;
  if (live !== null && !liveAt) liveNote = `Live v${live}: training date not recorded`;
  else if (live !== null && liveAt && new Date(liveAt) < new Date(at)) {
    liveNote = `Live v${live}: trained ${formatDate(liveAt)}`;
  }
  return { at, empty: NONE_YET, liveNote };
}

export function modelListStatus(source: MLModelEvaluation): ModelListStatus {
  const evaluation = evaluateModel(source);
  return {
    liveVersion: evaluation.liveVersion,
    lastTrained: lastTrained(source),
    score: {
      comparison: evaluation.comparison,
      hasBaseline: !!evaluation.baseline,
      crossValidated: isCrossValidated(evaluation),
    },
    lastRun: source.last_run_status ? { status: source.last_run_status, endedAt: source.last_run_ended_at } : null,
  };
}
