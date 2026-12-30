/**
 * Grade a model by how much it improves on its baseline (GEN-81, 1.17): a
 * naive forecast scored on the same validation rows. Unlike fixed R² bands,
 * this can't call a model "Excellent" when "same time last week" does as well.
 */
import type { MLTaskType, ModelMetrics } from "./mlModelEvaluation";

export interface BaselineMetrics extends ModelMetrics {
  method?: string; // same_time_last_week | average | most_common_class
  label?: string; // e.g. "Same time last week"
  reason?: string; // why a time split's baseline is the average (GEN-165)
}

/** The baseline's name, with why it is the average when it fell back to it,
 * e.g. "Average of the training rows, because several rows share a timestamp". */
export function describeBaseline(baseline: BaselineMetrics): string {
  const label = baseline.label ?? "Baseline";
  return baseline.reason ? `${label}, because ${baseline.reason}` : label;
}

export type BaselineGradeLabel =
  | "Much better than baseline"
  | "Better than baseline"
  | "About the same as baseline"
  | "Worse than baseline";

export interface BaselineComparison {
  grade: BaselineGradeLabel;
  // Regression: share of the baseline's RMSE removed. Classification:
  // accuracy points added. Positive is better; comparable across models.
  improvement: number;
  text: string; // e.g. "RMSE 35% lower than baseline"
  baselineLabel: string; // with the reason, when the average was used
  reason?: string; // why the baseline is the average (GEN-165)
}

// Regression: share of the baseline's RMSE the model removes.
const REGRESSION_BANDS = { much: 0.3, better: 0.1, same: -0.05 };
// Classification: accuracy points over the baseline.
const CLASSIFICATION_BANDS = { much: 0.1, better: 0.03, same: -0.01 };

function gradeFor(value: number, bands: { much: number; better: number; same: number }): BaselineGradeLabel {
  if (value >= bands.much) return "Much better than baseline";
  if (value >= bands.better) return "Better than baseline";
  if (value > bands.same) return "About the same as baseline";
  return "Worse than baseline";
}

/** The model's grade against its baseline, or null when there is no baseline to compare with. */
export function compareToBaseline(
  taskType: MLTaskType | null,
  metrics: ModelMetrics,
  baseline: BaselineMetrics | undefined
): BaselineComparison | null {
  if (!baseline) return null;
  const baselineLabel = describeBaseline(baseline);
  if (taskType === "regression") {
    const model = metrics.rmse;
    const naive = baseline.rmse;
    if (model === undefined || naive === undefined || naive <= 0) return null;
    const improvement = 1 - model / naive;
    const direction = improvement >= 0 ? "lower" : "higher";
    return {
      grade: gradeFor(improvement, REGRESSION_BANDS),
      improvement,
      text: `RMSE ${Math.abs(improvement * 100).toFixed(0)}% ${direction} than baseline`,
      baselineLabel,
      ...(baseline.reason ? { reason: baseline.reason } : {}),
    };
  }
  if (taskType === "classification") {
    const model = metrics.accuracy;
    const naive = baseline.accuracy;
    if (model === undefined || naive === undefined) return null;
    const improvement = model - naive;
    const sign = improvement >= 0 ? "+" : "−";
    return {
      grade: gradeFor(improvement, CLASSIFICATION_BANDS),
      improvement,
      text: `${sign}${Math.abs(improvement * 100).toFixed(1)} accuracy points vs baseline`,
      baselineLabel,
      ...(baseline.reason ? { reason: baseline.reason } : {}),
    };
  }
  return null;
}

/** The score compareToBaseline grades by, next to the baseline's on the same rows
 * (GEN-166), e.g. "RMSE 3.12 · baseline 5.03". Null when either has no such score. */
export function scoreNextToBaseline(
  taskType: MLTaskType | null,
  metrics: ModelMetrics,
  baseline: BaselineMetrics | undefined
): string | null {
  if (!taskType || !baseline) return null;
  const [label, metric] = taskType === "regression" ? (["RMSE", "rmse"] as const) : (["Accuracy", "accuracy"] as const);
  const model = metrics[metric];
  const naive = baseline[metric];
  if (model === undefined || naive === undefined) return null;
  // Scores under 1 get 4 decimals, or enough for 3 digits of the smaller one, so tiny errors don't read as 0.
  const smallest = Math.min(...[model, naive].filter((value) => value > 0));
  const decimals =
    Math.min(model, naive) >= 1 ? 2 : Math.min(12, Math.max(4, 2 - Math.floor(Math.log10(smallest))));
  return `${label} ${model.toFixed(decimals)} · baseline ${naive.toFixed(decimals)}`;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** The baseline stored with a model's training metrics, if it has one. */
export function extractBaseline(source: unknown): BaselineMetrics | undefined {
  if (!isRecord(source)) return undefined;
  const baseline: BaselineMetrics = {};
  for (const key of ["rmse", "mae", "mse", "r2_score", "accuracy", "precision", "recall", "f1_score"] as const) {
    const value = source[key];
    if (typeof value === "number" && Number.isFinite(value)) baseline[key] = value;
  }
  if (typeof source.method === "string") baseline.method = source.method;
  if (typeof source.label === "string") baseline.label = source.label;
  if (typeof source.reason === "string") baseline.reason = source.reason;
  return Object.keys(baseline).length > 0 ? baseline : undefined;
}
