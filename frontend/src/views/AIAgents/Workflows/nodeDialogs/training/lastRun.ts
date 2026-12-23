/**
 * The Train Model dialog's last-run line (3.15): model, score, date ranges and
 * the candidate version the run created, from the node's latest output.
 * Baseline score (1.17) and date ranges (2.21) are shown once a run reports
 * them; older outputs simply leave them out.
 */
import { getMLModelTypeLabel } from "@/constants/mlModelTypes";

// Shown first when present: the score the run is judged by.
const MAIN_METRICS: { key: string; label: string; percent?: boolean }[] = [
  { key: "r2_score", label: "R²" },
  { key: "r2", label: "R²" },
  { key: "accuracy", label: "Accuracy", percent: true },
  { key: "f1_score", label: "F1" },
  { key: "rmse", label: "RMSE" },
];

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function formatScore(value: number, percent?: boolean): string {
  if (percent) return `${(value * 100).toFixed(1)}%`;
  return Math.abs(value) >= 100 ? value.toFixed(0) : value.toFixed(3);
}

function mainScore(metrics: Record<string, unknown>): { key: string; label: string; text: string } | undefined {
  // Validation scores first (1.16), then whatever the run reported.
  const scopes = [metrics.validation, metrics].filter(isRecord);
  for (const scope of scopes) {
    for (const metric of MAIN_METRICS) {
      const value = scope[metric.key];
      if (typeof value === "number" && Number.isFinite(value)) {
        return { key: metric.key, label: metric.label, text: formatScore(value, metric.percent) };
      }
    }
  }
  return undefined;
}

function dateRangeText(range: unknown, name: string): string | undefined {
  if (!isRecord(range) || typeof range.start !== "string" || typeof range.end !== "string") return undefined;
  return `${name} ${range.start} – ${range.end}`;
}

/**
 * One line, e.g. "XGBoost · R² 0.832 (baseline 0.610) · train 2024-01-01 – 2024-09-30
 * · validation 2024-10-01 – 2024-12-31 · version 4 · 2 Dec 14:05", or undefined
 * when the node has no successful run.
 */
export function lastRunSummary(
  output: Record<string, unknown> | undefined,
  timestamp?: number
): string | undefined {
  if (!output || output.success !== true) return undefined;
  const parts: string[] = [];

  if (typeof output.model_type === "string") parts.push(getMLModelTypeLabel(output.model_type));

  const metrics = isRecord(output.metrics) ? output.metrics : {};
  const score = mainScore(metrics);
  if (score) {
    const baseline = isRecord(output.baseline) ? output.baseline[score.key] : undefined;
    const metric = MAIN_METRICS.find((m) => m.key === score.key);
    const crossValidated = isRecord(output.scoring) && output.scoring.method === "cross_validation";
    parts.push(
      typeof baseline === "number" && Number.isFinite(baseline)
        ? `${score.label} ${score.text} (baseline ${formatScore(baseline, metric?.percent)})`
        : `${score.label} ${score.text}${crossValidated ? " (by cross-validation)" : ""}`
    );
  }

  const ranges = isRecord(output.date_ranges) ? output.date_ranges : {};
  const train = dateRangeText(ranges.training, "train");
  const validation = dateRangeText(ranges.validation, "validation");
  if (train) parts.push(train);
  if (validation) parts.push(validation);
  if (!train && typeof output.training_samples === "number") {
    const validationRows = typeof output.validation_samples === "number" ? output.validation_samples : 0;
    parts.push(`${output.training_samples} training / ${validationRows} validation rows`);
  }

  const version = output.candidate_version ?? output.model_version;
  if (typeof version === "number" || (typeof version === "string" && version !== "")) {
    parts.push(`version ${version}`);
  }

  if (timestamp) {
    parts.push(
      new Date(timestamp).toLocaleString(undefined, {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      })
    );
  }
  return parts.length > 0 ? parts.join(" · ") : undefined;
}
