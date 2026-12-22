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

/** The score the rankings show next to the baseline's. It has to agree with the
 * grade: accuracy is what classifiers are graded on (F1 can move the other way
 * on uneven classes), and R² orders models as RMSE does on the same rows. */
export function rankingMetric(taskType: MLTaskType): "accuracy" | "r2_score" {
  return taskType === "classification" ? "accuracy" : "r2_score";
}

/** The baseline's own value for a score, to show next to the model's (GEN-99),
 * e.g. "Baseline 0.9100"; a dash when this baseline has no such score. Null when
 * there is nothing to show: no baseline, or the model has no such score itself.
 * With named, it says which baseline: "Baseline (Most common class) 0.7600". */
export function baselineScoreText(
  metrics: ModelMetrics,
  baseline: BaselineMetrics | undefined,
  metric: keyof ModelMetrics,
  named = false
): string | null {
  if (!baseline || metrics[metric] === undefined) return null;
  const value = baseline[metric];
  const name = named && baseline.label ? ` (${baseline.label})` : "";
  return `Baseline${name} ${value === undefined ? "—" : value.toFixed(4)}`;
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

export interface RankableModel {
  taskType: MLTaskType;
  metrics: ModelMetrics;
  comparison: BaselineComparison | null;
}

/** Best first, for models of one task type. Improvement over each model's own
 * baseline compares across datasets; models without one come last. Ties go to
 * the score the rankings show, so the order never contradicts the column. */
export function compareByBaseline(a: RankableModel, b: RankableModel): number {
  const improvementA = a.comparison?.improvement ?? Number.NEGATIVE_INFINITY;
  const improvementB = b.comparison?.improvement ?? Number.NEGATIVE_INFINITY;
  if (improvementA !== improvementB) return improvementB - improvementA;
  const shownA = a.metrics[rankingMetric(a.taskType)] ?? Number.NEGATIVE_INFINITY;
  const shownB = b.metrics[rankingMetric(b.taskType)] ?? Number.NEGATIVE_INFINITY;
  return shownA === shownB ? 0 : shownB - shownA;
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
