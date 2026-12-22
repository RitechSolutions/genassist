/**
 * One evaluation per model (GEN-101, 1.20): its live version, that version's
 * score against the baseline, its age, and what needs attention.
 */
import { differenceInMonths } from "date-fns";

import { calendarDayNumber, displayTimeZone } from "@/helpers/timeZone";
import type { MLModelEvaluation } from "@/services/mlModels";
import { BaselineComparison, compareToBaseline } from "./baselineGrade";
import { extractStoredMetrics, ModelEvaluationMetrics } from "./mlModelEvaluation";

/** A live version trained this many days ago or more needs a retrain. */
export const STALE_AFTER_DAYS = 90;

export interface AttentionReason {
  level: "serious" | "warning";
  title: string;
  action: string;
}

export interface ModelEvaluation extends ModelEvaluationMetrics {
  liveVersion: number | null;
  comparison: BaselineComparison | null;
  /** When the live version was trained; null when that wasn't recorded. */
  trainedAt: string | null;
  /** trainedAt, or else a date the file is known to have existed by. */
  knownSince: string | null;
  /** Most serious first; empty when nothing needs attention. */
  attention: AttentionReason[];
}

const count = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;

const daysSince = (date: string, now: Date) => calendarDayNumber(now) - calendarDayNumber(new Date(date));

/** Age in days up to two months, then months, then years and months. */
export function formatModelAge(trainedAt: string, now: Date = new Date()): string {
  const days = Math.max(0, daysSince(trainedAt, now));
  if (days === 0) return "Today";
  const months = differenceInMonths(now, new Date(trainedAt));
  if (days < 60 || months < 2) return count(days, "day");
  if (months < 12) return count(months, "month");
  const rest = months % 12;
  return count(Math.floor(months / 12), "year") + (rest ? ` ${count(rest, "month")}` : "");
}

/** "3 months", or "At least 3 months" when only an upload or migration date is known. */
export function describeModelAge(
  { trainedAt, knownSince }: Pick<ModelEvaluation, "trainedAt" | "knownSince">,
  now: Date = new Date()
): string | null {
  if (trainedAt) return formatModelAge(trainedAt, now);
  if (!knownSince) return null;
  return daysSince(knownSince, now) > 0 ? `At least ${formatModelAge(knownSince, now)}` : "Training date unknown";
}

/** Whether a candidate scores worse than the live version, so there is nothing to promote. */
function scoresWorse(candidate: ModelEvaluationMetrics, live: ModelEvaluationMetrics): boolean {
  if (candidate.taskType !== live.taskType) return false;
  const [a, b] = [candidate.metrics, live.metrics];
  if (a.rmse !== undefined && b.rmse !== undefined) return a.rmse > b.rmse;
  return a.accuracy !== undefined && b.accuracy !== undefined && a.accuracy < b.accuracy;
}

/** The last finished run failed, and no newer file has gone live since. */
function hasUnresolvedFailure({ last_run_status, last_run_ended_at, file_added_at }: MLModelEvaluation): boolean {
  if (last_run_status !== "failed") return false;
  return !last_run_ended_at || !file_added_at || new Date(last_run_ended_at) >= new Date(file_added_at);
}

export function evaluateModel(source: MLModelEvaluation, now: Date = new Date()): ModelEvaluation {
  const liveVersion = source.live_version_number;
  const candidate = source.candidate_version_number;
  const trainedAt = source.trained_at;
  const knownSince = source.file_known_since;
  const scores = extractStoredMetrics(source.training_metrics);
  const comparison = compareToBaseline(scores.taskType, scores.metrics, scores.baseline);

  const withBaseline =
    source.baseline_version_number !== null &&
    !scoresWorse(extractStoredMetrics(source.baseline_version_metrics), scores)
      ? source.baseline_version_number
      : null;

  const serious: AttentionReason[] = [];
  const warnings: AttentionReason[] = [];
  const addSerious = (title: string, action: string) => serious.push({ level: "serious", title, action });
  const addWarning = (title: string, action: string) => warnings.push({ level: "warning", title, action });

  if (liveVersion === null) {
    addSerious(
      "No live version",
      candidate !== null ? `Review and promote v${candidate}.` : "Train the model or upload a file."
    );
  }
  if (comparison?.grade === "Worse than baseline") {
    addSerious("Worse than the baseline", "Retrain or roll back.");
  }
  if (hasUnresolvedFailure(source)) {
    const on = source.last_run_ended_at
      ? ` on ${new Date(source.last_run_ended_at).toLocaleDateString(undefined, {
          day: "numeric",
          month: "short",
          year: "numeric",
          timeZone: displayTimeZone(),
        })}`
      : "";
    addSerious(`Last training run failed${on}`, "Check the run.");
  }

  if (comparison?.grade === "About the same as baseline") {
    addWarning("No better than a simple guess", "Review the inputs or retrain.");
  }
  if (liveVersion !== null && !comparison) {
    // Another version has a baseline already; or the live one was validated before
    // baselines were scored; or it was never validated at all.
    if (withBaseline !== null) {
      addWarning(
        `v${liveVersion} has no baseline score`,
        `v${withBaseline} has one. Compare them, then make v${withBaseline} live.`
      );
    } else if (scores.taskType && !scores.baseline) {
      addWarning(`v${liveVersion} has no baseline score`, "Retrain, then promote the new version.");
    } else {
      addWarning("Can't be compared with a baseline", "Retrain with validation data.");
    }
  }
  if (knownSince && daysSince(knownSince, now) >= STALE_AFTER_DAYS) {
    const atLeast = trainedAt ? "" : "at least ";
    addWarning(`Not retrained for ${atLeast}${formatModelAge(knownSince, now)}`, "Retrain on recent data.");
  }
  if (
    liveVersion !== null &&
    candidate !== null &&
    candidate !== withBaseline &&
    !scoresWorse(extractStoredMetrics(source.candidate_training_metrics), scores)
  ) {
    addWarning(`v${candidate} is waiting for review`, "Compare it with the live version.");
  }

  return { ...scores, liveVersion, comparison, trainedAt, knownSince, attention: [...serious, ...warnings] };
}

/** For sorting: models with a serious reason first, then warnings, then the rest. */
export function attentionRank(evaluation: ModelEvaluation | undefined): number {
  if (!evaluation) return 3;
  if (evaluation.attention.some((a) => a.level === "serious")) return 0;
  return evaluation.attention.length > 0 ? 1 : 2;
}
