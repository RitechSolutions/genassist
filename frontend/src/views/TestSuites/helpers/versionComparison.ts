/**
 * A model's candidate next to its live version (GEN-102, 1.21): their scores,
 * each with its own baseline, what differs between them, and which scores better.
 */
import type { MLModelEvaluation, MLModelVersion } from "@/services/mlModels";
import { ComparedRow, ComparedSection, compareVersions } from "@/views/MLModels/helpers/recipe";
import { compareFileAndInputs } from "@/views/MLModels/helpers/versionDetails";
import { compareToBaseline } from "./baselineGrade";
import { extractStoredMetrics, isCrossValidated } from "./mlModelEvaluation";
import { Scored, scoresWorse } from "./modelAttention";

export interface VersionVerdict {
  /** null when the two can't be compared; ``detail`` then says why. */
  result: "better" | "worse" | "same" | null;
  title: string;
  detail: string;
}

export interface VersionComparison {
  verdict: VersionVerdict;
  live: Scored;
  candidate: Scored;
  /** Scores and baseline, the live version's value first. */
  scores: ComparedSection[];
  /** Model type, target, inputs and settings that aren't the same. */
  differences: ComparedRow[];
}

function scoresOf(metrics: Record<string, unknown> | null | undefined): Scored {
  const scores = extractStoredMetrics(metrics);
  return { ...scores, comparison: compareToBaseline(scores.taskType, scores.metrics, scores.baseline) };
}

// The file always differs between two trainings, so it says nothing here.
const FILE_ROWS = ["File name", "Checksum (SHA-256)"];

function verdictOf(live: MLModelVersion, candidate: MLModelVersion, a: Scored, b: Scored): VersionVerdict {
  const [liveName, name] = [`v${live.version_number}`, `v${candidate.version_number}`];
  const unknown = (detail: string): VersionVerdict => ({
    result: null,
    title: `Can't say whether ${name} is better than ${liveName}`,
    detail,
  });

  const unscored = [...(a.taskType ? [] : [liveName]), ...(b.taskType ? [] : [name])];
  if (unscored.length > 0) {
    return unknown(`${unscored.join(" and ")} ${unscored.length > 1 ? "have" : "has"} no saved scores.`);
  }
  if (live.target_variable !== candidate.target_variable) {
    return unknown(`${name} predicts ${candidate.target_variable}, ${liveName} predicts ${live.target_variable}.`);
  }
  if (a.taskType !== b.taskType) {
    return unknown("One predicts a number and the other a class, so their scores measure different things.");
  }

  const byBaseline = !!a.comparison && !!b.comparison && a.baseline?.method === b.baseline?.method;
  if (!byBaseline && isCrossValidated(a) !== isCrossValidated(b)) {
    return unknown("One was scored by cross-validation and the other on a validation split.");
  }
  const metric = a.taskType === "regression" ? "rmse" : "accuracy";
  if (!byBaseline && (a.metrics[metric] === undefined || b.metrics[metric] === undefined)) {
    return unknown("They have no score in common.");
  }
  // On the same rows a lower RMSE always means a higher R².
  const [r2, otherR2] = [a.metrics.r2_score, b.metrics.r2_score];
  if (!byBaseline && metric === "rmse" && r2 !== undefined && otherR2 !== undefined) {
    if ((a.metrics.rmse! - b.metrics.rmse!) * (r2 - otherR2) > 0) {
      return unknown("They were scored on different rows: one has the better RMSE, the other the better R².");
    }
  }

  // "Same time last week" was calculated another way before GEN-164, and a version doesn't say
  // which way made its baseline. So it alone doesn't overrule a lower error.
  if (byBaseline && a.baseline?.method === "same_time_last_week") {
    if ((a.metrics.rmse! - b.metrics.rmse!) * (b.comparison!.improvement - a.comparison!.improvement) < 0) {
      return unknown("One has the lower RMSE, the other improves more on its weekly baseline.");
    }
  }

  const detail = byBaseline
    ? "Judged by how much each improves on its own baseline, as they can be scored on different rows."
    : `Judged by ${metric === "rmse" ? "RMSE" : "accuracy"} only, as their baselines can't be compared. They may be scored on different rows.`;
  if (scoresWorse(b, a, true)) return { result: "worse", title: `${name} scores worse than ${liveName}`, detail };
  if (scoresWorse(a, b, true)) return { result: "better", title: `${name} scores better than ${liveName}`, detail };
  return { result: "same", title: `${name} and ${liveName} score the same`, detail };
}

/**
 * ``evaluation`` is the model's row: an older live version can have no scores of its own, and
 * takes the ones shown there, from the run that made its file. Only if it is still the live one.
 */
export function compareWithLive(
  live: MLModelVersion,
  candidate: MLModelVersion,
  evaluation?: MLModelEvaluation
): VersionComparison {
  const shown = evaluation?.live_version_number === live.version_number ? evaluation.training_metrics : null;
  const liveMetrics = live.training_metrics ?? shown;
  const [a, b] = [scoresOf(liveMetrics), scoresOf(candidate.training_metrics)];
  return {
    verdict: verdictOf(live, candidate, a, b),
    live: a,
    candidate: b,
    scores: compareVersions(
      { metrics: liveMetrics, recipe: null, scoreNote: live.score_note },
      { metrics: candidate.training_metrics, recipe: null, scoreNote: candidate.score_note }
    ),
    differences: compareFileAndInputs(live, candidate).rows.filter((r) => r.differs && !FILE_ROWS.includes(r.label)),
  };
}

/**
 * The live version and the candidates it can be compared with, newest first. Only those in the
 * model's evaluation: it leaves out versions of a run that didn't complete, which can't be promoted.
 */
export function comparableVersions(
  versions: MLModelVersion[],
  evaluation: MLModelEvaluation | undefined
): {
  live: MLModelVersion | undefined;
  candidates: MLModelVersion[];
} {
  const offered = new Set(evaluation?.other_versions.map((v) => v.version_number));
  return {
    live: versions.find((v) => v.stage === "active"),
    candidates: versions
      .filter((v) => v.stage === "candidate" && offered.has(v.version_number))
      .sort((a, b) => b.version_number - a.version_number),
  };
}
