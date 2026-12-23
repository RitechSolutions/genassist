/**
 * One evaluation per model (GEN-101, 1.20): its live version, that version's
 * score against the baseline, its age, and what needs attention.
 */
import { differenceInMonths } from "date-fns";

import { calendarDayNumber, displayTimeZone } from "@/helpers/timeZone";
import type { MLModelEvaluation } from "@/services/mlModels";
import { BaselineComparison, compareToBaseline } from "./baselineGrade";
import { extractStoredMetrics, isCrossValidated, MLTaskType, ModelEvaluationMetrics } from "./mlModelEvaluation";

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

interface Scored extends ModelEvaluationMetrics {
  comparison: BaselineComparison | null;
}

function score(metrics: Record<string, unknown> | null, taskType: MLTaskType | null): Scored {
  const scores = extractStoredMetrics(metrics, taskType);
  return { ...scores, comparison: compareToBaseline(scores.taskType, scores.metrics, scores.baseline) };
}

export interface VersionScores extends Scored {
  versionNumber: number;
  modelType: string | null;
  stage: "live" | "candidate" | "retired";
}

/** Each version Evaluations can show, with its own scores: the live one first, then newest first. */
export function versionScores(source: MLModelEvaluation): VersionScores[] {
  const others = source.other_versions.map(
    (v): VersionScores => ({
      ...score(v.training_metrics, v.task_type),
      versionNumber: v.version_number,
      modelType: v.model_type,
      stage: v.is_candidate ? "candidate" : "retired",
    })
  );
  if (source.live_version_number === null) return others;
  return [
    {
      ...score(source.training_metrics, source.task_type),
      versionNumber: source.live_version_number,
      modelType: source.model_type,
      stage: "live",
    },
    ...others,
  ];
}

interface Option extends Scored {
  version_number: number;
  is_candidate: boolean;
  same_target: boolean;
}

/**
 * Whether one version is known to score worse than another. By improvement over each
 * one's own baseline, as they can be validated on different rows; by the scores
 * themselves when the baselines are missing or were made in different ways.
 */
function scoresWorse(one: Scored, other: Scored, sameTarget: boolean): boolean {
  if (one.taskType !== other.taskType) return false;
  if (one.comparison && other.comparison && one.baseline?.method === other.baseline?.method) {
    return one.comparison.improvement < other.comparison.improvement;
  }
  // A cross-validation's scores don't compare with a validation split's.
  if (!sameTarget || isCrossValidated(one) !== isCrossValidated(other)) return false;
  const [a, b] = [one.metrics, other.metrics];
  if (a.rmse !== undefined && b.rmse !== undefined) return a.rmse > b.rmse;
  return a.accuracy !== undefined && b.accuracy !== undefined && a.accuracy < b.accuracy;
}

/**
 * The best-scoring version, the newest of equals. One that predicts what the live version
 * does comes before any that doesn't, and one with scores before one without. All are
 * ranked by one measure: improvement if their baselines were made the same way, else score.
 */
function best(options: Option[], liveTask: Scored["taskType"]): Option | undefined {
  const replacements = options.filter((v) => v.same_target);
  const pool = replacements.length ? replacements : options;
  const typed = pool.filter((v) => v.taskType);
  if (!typed.length) return pool[0];
  // One with only unusual metrics can't be ranked, so it mustn't change how the rest are.
  const rankable = typed.filter(
    (v) => v.comparison || v.metrics.rmse !== undefined || v.metrics.accuracy !== undefined
  );
  const scored = rankable.length ? rankable : typed;
  const task = scored.some((v) => v.taskType === liveTask) ? liveTask : scored[0].taskType;
  const ranked = scored.filter((v) => v.taskType === task);
  const byImprovement = ranked.every((v) => v.comparison && v.baseline?.method === ranked[0].baseline?.method);
  const rank = (v: Option): number => {
    if (byImprovement) return v.comparison?.improvement ?? -Infinity;
    if (!v.same_target) return 0; // Scores of different columns don't compare.
    return v.metrics.rmse !== undefined ? -v.metrics.rmse : v.metrics.accuracy ?? -Infinity;
  };
  return ranked.reduce((top, v) => (rank(v) > rank(top) ? v : top));
}

/** The last finished run failed, and no newer file has gone live since. */
function hasUnresolvedFailure({ last_run_status, last_run_ended_at, file_added_at }: MLModelEvaluation): boolean {
  if (last_run_status !== "failed") return false;
  return !last_run_ended_at || !file_added_at || new Date(last_run_ended_at) >= new Date(file_added_at);
}

export function evaluateModel(source: MLModelEvaluation, now: Date = new Date()): ModelEvaluation {
  const liveVersion = source.live_version_number;
  const trainedAt = source.trained_at;
  const knownSince = source.file_known_since;
  const { comparison, ...scores } = score(source.training_metrics, source.task_type);
  // Newest first, without those that would be a step back or lose to a simple guess.
  const options: Option[] = source.other_versions
    .map((v) => ({ ...v, ...score(v.training_metrics, v.task_type) }))
    .filter(
      (v) =>
        v.comparison?.grade !== "Worse than baseline" &&
        (liveVersion === null || !scoresWorse(v, { ...scores, comparison }, v.same_target))
    );
  // Making this one live gives the model a baseline without a retrain. It must predict
  // the same thing, or whatever uses the model would get different answers.
  const withBaseline =
    liveVersion !== null && !comparison
      ? best(
          options.filter(
            (v) =>
              v.comparison &&
              v.same_target &&
              (!scores.taskType || v.taskType === scores.taskType)
          ),
          scores.taskType
        )
      : undefined;
  // The version named above is the one to review. Only a candidate that wasn't in that choice, for
  // having no baseline, is also named, if it could replace the live version and scores better. Next
  // to a retired version, one whose scores can't be compared is still waiting too.
  const worthNaming = (v: Option): boolean => {
    if (!withBaseline) return true;
    if (!v.same_target || v.comparison) return false;
    return withBaseline.is_candidate ? scoresWorse(withBaseline, v, true) : !scoresWorse(v, withBaseline, true);
  };
  const candidate = best(options.filter((v) => v.is_candidate && worthNaming(v)), scores.taskType)?.version_number;

  const serious: AttentionReason[] = [];
  const warnings: AttentionReason[] = [];
  const addSerious = (title: string, action: string) => serious.push({ level: "serious", title, action });
  const addWarning = (title: string, action: string) => warnings.push({ level: "warning", title, action });

  if (liveVersion === null) {
    addSerious(
      "No live version",
      candidate !== undefined ? `Review and promote v${candidate}.` : "Train the model or upload a file."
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
    if (withBaseline !== undefined) {
      addWarning(
        `v${liveVersion} has no baseline score`,
        `v${withBaseline.version_number} has one. Compare them, then make v${withBaseline.version_number} live.`
      );
    } else if (scores.taskType && !scores.baseline && !isCrossValidated(scores)) {
      addWarning(`v${liveVersion} has no baseline score`, "Retrain, then promote the new version.");
    } else {
      addWarning("Can't be compared with a baseline", "Retrain with validation data.");
    }
  }
  if (knownSince && daysSince(knownSince, now) >= STALE_AFTER_DAYS) {
    // It may have been retrained since, with the result waiting or scoring worse.
    const lastTrained = source.last_trained_at;
    const retrained = lastTrained !== null && new Date(lastTrained) > new Date(knownSince);
    const atLeast = trainedAt ? "" : "at least ";
    if (retrained && daysSince(lastTrained, now) < STALE_AFTER_DAYS) {
      addWarning(
        `The live version is ${atLeast}${formatModelAge(knownSince, now)} old`,
        "Check the newer versions before retraining."
      );
    } else {
      const age = retrained ? formatModelAge(lastTrained, now) : `${atLeast}${formatModelAge(knownSince, now)}`;
      addWarning(`Not retrained for ${age}`, "Retrain on recent data.");
    }
  }
  if (liveVersion !== null && candidate !== undefined) {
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
