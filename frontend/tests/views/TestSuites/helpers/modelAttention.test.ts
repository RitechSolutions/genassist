/** GEN-101 (1.20): one evaluation per model, with its age and what needs attention. */
import { describe, expect, it, vi } from "vitest";
import type { MLModelEvaluation, MLModelOtherVersion } from "@/services/mlModels";
import {
  attentionRank,
  describeModelAge,
  evaluateModel,
  formatModelAge,
  versionScores,
} from "@/views/TestSuites/helpers/modelAttention";

// The API client needs a server address, which these rules don't use.
vi.mock("@/services/mlModelPipelines", () => ({ getModelPipelineRuns: vi.fn() }));

const now = new Date("2026-12-22T12:00:00Z");
const scores = (rmse: number) => ({ mse: rmse * rmse, rmse, baseline: { rmse: 10 } });
const other = (
  version_number: number,
  training_metrics: Record<string, unknown> | null,
  over: Partial<MLModelOtherVersion> = {}
): MLModelOtherVersion => ({ version_number, training_metrics, task_type: null, model_type: "xgboost", is_candidate: true, same_target: true, ...over });
const source = (over: Partial<MLModelEvaluation> = {}): MLModelEvaluation => ({
  model_id: "m",
  live_version_number: 2,
  training_metrics: scores(6),
  task_type: null,
  model_type: "xgboost",
  trained_at: "2026-12-10T12:00:00Z",
  file_added_at: "2026-12-10T12:00:00Z",
  last_run_status: null,
  last_run_ended_at: null,
  last_trained_at: null,
  other_versions: [],
  file_known_since: over.trained_at ?? "2026-12-10T12:00:00Z",
  ...over,
});
const titles = (over: Partial<MLModelEvaluation>) => evaluateModel(source(over), now).attention.map((a) => a.title);

describe("a live version scored by cross-validation", () => {
  const crossValidated = { mse: 36, rmse: 6, scoring: { method: "cross_validation", folds: 5 } };

  it("asks for validation data, as retraining the same way gives no baseline either", () => {
    const [reason] = evaluateModel(source({ training_metrics: crossValidated }), now).attention;
    expect(reason).toMatchObject({ title: "Can't be compared with a baseline", action: "Retrain with validation data." });
  });

  it("isn't used to rule out a candidate scored on a validation split", () => {
    const worse = other(3, { mse: 49, rmse: 7 });
    expect(titles({ training_metrics: crossValidated, other_versions: [worse] })).toContain("v3 is waiting for review");
    expect(titles({ training_metrics: { mse: 36, rmse: 6 }, other_versions: [worse] })).not.toContain(
      "v3 is waiting for review"
    );
  });
});

describe("the task type known for a version", () => {
  it("is used instead of the metric names", () => {
    const result = evaluateModel(source({ task_type: "classification", training_metrics: { balanced_accuracy: 0.8 } }), now);
    expect(result).toMatchObject({ taskType: "classification", metrics: {}, otherMetrics: { balanced_accuracy: 0.8 } });
    expect(result.comparison).toBeNull();
  });

  it("doesn't let a version that can't be ranked change how the others are", () => {
    const candidate = (n: number, metrics: Record<string, unknown>) => other(n, metrics, { task_type: "classification" });
    const [reason] = evaluateModel(
      source({
        live_version_number: null,
        training_metrics: null,
        other_versions: [
          candidate(5, { balanced_accuracy: 0.8 }),
          candidate(4, { accuracy: 0.9, baseline: { accuracy: 0.88 } }),
          candidate(3, { accuracy: 0.85, baseline: { accuracy: 0.5 } }),
        ],
      }),
      now
    ).attention;
    expect(reason.action).toBe("Review and promote v3.");
  });

  it("isn't a score: a version without any is still not scored", () => {
    expect(evaluateModel(source({ task_type: "regression", training_metrics: null }), now).taskType).toBeNull();
  });
});

describe("versionScores", () => {
  it("gives each version its own scores and task type, the live one first", () => {
    const retired = other(1, { f1_score: 0.7 }, { is_candidate: false, task_type: "classification", model_type: "svm" });
    const versions = versionScores(source({ task_type: "regression", other_versions: [other(3, scores(5)), retired] }));
    expect(versions.map((v) => [v.versionNumber, v.stage, v.taskType])).toEqual([
      [2, "live", "regression"],
      [3, "candidate", "regression"],
      [1, "retired", "classification"],
    ]);
    expect(versions.map((v) => v.metrics.rmse)).toEqual([6, 5, undefined]);
    expect(versions.map((v) => v.modelType)).toEqual(["xgboost", "xgboost", "svm"]);
  });

  it("has no live one for a model without a live version", () => {
    const versions = versionScores(source({ live_version_number: null, training_metrics: null, other_versions: [other(1, null)] }));
    expect(versions.map((v) => v.stage)).toEqual(["candidate"]);
  });
});

describe("formatModelAge", () => {
  it.each([
    ["2026-12-22T08:00:00Z", "Today"],
    ["2026-12-21T23:30:00Z", "1 day"],
    ["2026-12-10T12:00:00Z", "12 days"],
    ["2026-09-15T12:00:00Z", "3 months"],
    ["2025-12-22T12:00:00Z", "1 year"],
    ["2025-10-20T12:00:00Z", "1 year 2 months"],
  ])("%s is %s", (date, text) => expect(formatModelAge(date, now)).toBe(text));
});

describe("evaluateModel", () => {
  it("has nothing to report for a recent model that beats its baseline", () => {
    const result = evaluateModel(source(), now);
    expect(result.liveVersion).toBe(2);
    expect(result.comparison?.grade).toBe("Much better than baseline");
    expect(result.attention).toEqual([]);
  });

  it("reports a model with no live version, once", () => {
    const none = { live_version_number: null, training_metrics: null, trained_at: null, file_added_at: null };
    expect(evaluateModel(source(none), now).attention).toEqual([
      { level: "serious", title: "No live version", action: "Train the model or upload a file." },
    ]);
    expect(evaluateModel(source({ ...none, other_versions: [other(1, null)] }), now).attention).toEqual([
      { level: "serious", title: "No live version", action: "Review and promote v1." },
    ]);
  });

  it("reports a score worse than, the same as or without a baseline", () => {
    expect(titles({ training_metrics: scores(12) })).toEqual(["Worse than the baseline"]);
    expect(titles({ training_metrics: scores(10) })).toEqual(["No better than a simple guess"]);
    expect(titles({ training_metrics: { mse: 36, rmse: 6 } })).toEqual(["v2 has no baseline score"]);
    expect(titles({ training_metrics: null })).toEqual(["Can't be compared with a baseline"]);
  });

  describe("when the live version has no baseline", () => {
    const actions = (...other_versions: MLModelOtherVersion[]) =>
      evaluateModel(source({ training_metrics: { mse: 36, rmse: 6 }, other_versions }), now).attention.map((a) => a.action);
    const useV3 = "v3 has one. Compare them, then make v3 live.";
    const retrain = "Retrain, then promote the new version.";

    it("points to a version that already has one, once if it is also the candidate", () => {
      expect(actions(other(3, scores(6), { is_candidate: false }))).toEqual([useV3]);
      expect(actions(other(3, scores(6)))).toEqual([useV3]);
    });

    it("looks past a newer version that scores worse than the live one", () => {
      expect(actions(other(4, scores(7)), other(3, scores(5)))).toEqual([useV3]);
      expect(actions(other(4, scores(7)))).toEqual([retrain]);
    });

    it("points to the best one, not the newest", () => {
      expect(actions(other(4, scores(5.9)), other(3, scores(3)))).toEqual([useV3]);
    });

    it("recommends one version, whatever other candidates have no baseline", () => {
      const live = { mse: 196, rmse: 14 };
      const against = (rmse: number, baseline: number) => ({ mse: rmse * rmse, rmse, baseline: { rmse: baseline } });
      const other_versions = [other(5, { mse: 169, rmse: 13 }), other(4, against(10, 12)), other(3, against(12, 24))];
      expect(evaluateModel(source({ training_metrics: live, other_versions }), now).attention.map((a) => a.action)).toEqual([useV3]);
    });

    it("still mentions a candidate that scores better but has no baseline", () => {
      const weaker = other(4, { mse: 169, rmse: 13, baseline: { rmse: 12.6 } });
      const better = other(5, { mse: 64, rmse: 8 });
      const live = { mse: 196, rmse: 14 };
      expect(evaluateModel(source({ training_metrics: live, other_versions: [better, weaker] }), now).attention.map((a) => a.title)).toEqual([
        "v2 has no baseline score",
        "v5 is waiting for review",
      ]);
    });

    it("mentions no second candidate that predicts something else or has a baseline too", () => {
      const by = (rmse: number, baseline: number, method: string) => ({ mse: rmse * rmse, rmse, baseline: { rmse: baseline, method } });
      const actionsFor = (...other_versions: MLModelOtherVersion[]) =>
        evaluateModel(source({ training_metrics: { mse: 196, rmse: 14 }, other_versions }), now).attention.map((a) => a.action);
      const useV4 = "v4 has one. Compare them, then make v4 live.";
      const v4 = other(4, by(8, 10, "average"));
      expect(actionsFor(other(5, by(2, 5, "average"), { same_target: false }), v4)).toEqual([useV4]);
      expect(actionsFor(other(5, { mse: 4, rmse: 2 }, { same_target: false }), v4)).toEqual([useV4]);
      expect(actionsFor(v4, other(3, by(9, 18, "average")), other(1, by(10, 12, "same_time_last_week")))).toEqual([useV4]);
    });

    it("mentions no worse candidate next to a retired version with a baseline", () => {
      const live = { mse: 196, rmse: 14 };
      const other_versions = [other(6, { mse: 169, rmse: 13 }), other(3, scores(8), { is_candidate: false })];
      expect(evaluateModel(source({ training_metrics: live, other_versions }), now).attention.map((a) => a.action)).toEqual([useV3]);
    });

    it("still mentions a waiting candidate without scores next to a retired version", () => {
      const live = { mse: 196, rmse: 14 };
      const other_versions = [other(6, {}), other(3, scores(8), { is_candidate: false })];
      expect(evaluateModel(source({ training_metrics: live, other_versions }), now).attention.map((a) => a.title)).toEqual([
        "v2 has no baseline score",
        "v6 is waiting for review",
      ]);
    });

    it("doesn't point to one that predicts something else", () => {
      expect(actions(other(3, scores(5), { is_candidate: false, same_target: false }))).toEqual([retrain]);
    });

    it("doesn't point to one that wouldn't clear the warning", () => {
      const never = (over: Record<string, unknown>) =>
        evaluateModel(source({ training_metrics: null, other_versions: [other(3, over, { is_candidate: false })] }), now)
          .attention.map((a) => a.action);
      expect(never(scores(12))).toEqual(["Retrain with validation data."]);
      expect(never({ mse: 1, rmse: 1, baseline: { rmse: 0 } })).toEqual(["Retrain with validation data."]);
    });
  });

  it("reports a model from 90 days after training, and not when the date is unknown", () => {
    expect(titles({ trained_at: "2026-09-24T12:00:00Z" })).toEqual([]);
    expect(titles({ trained_at: "2026-09-23T12:00:00Z" })).toEqual(["Not retrained for 2 months"]);
    expect(titles({ trained_at: null })).toEqual([]);
    expect(titles({ trained_at: null, file_known_since: "2026-04-20T12:00:00Z" })).toEqual([
      "Not retrained for at least 8 months",
    ]);
  });

  it("reports a failed last run until a newer file goes live, on the app's calendar day", () => {
    const failed = { last_run_status: "failed", last_run_ended_at: "2026-12-20T23:30:00Z" } as const;
    expect(titles(failed)[0]).toMatch(/^Last training run failed on .*20/);
    expect(titles({ ...failed, file_added_at: null })).toHaveLength(1);
    expect(titles({ ...failed, file_added_at: "2026-12-21T12:00:00Z" })).toEqual([]);
    expect(titles({ ...failed, last_run_status: "completed" })).toEqual([]);
  });

  it("reports the best candidate that doesn't score worse than the live version", () => {
    expect(titles({ other_versions: [other(4, null)] })).toEqual(["v4 is waiting for review"]);
    expect(titles({ other_versions: [other(1, scores(6))] })).toEqual(["v1 is waiting for review"]);
    expect(titles({ other_versions: [other(4, scores(9)), other(3, scores(4))] })).toEqual(["v3 is waiting for review"]);
    expect(titles({ other_versions: [other(4, scores(7))] })).toEqual([]);
    expect(titles({ other_versions: [other(4, scores(5)), other(3, scores(2))] })).toEqual(["v3 is waiting for review"]);
    expect(titles({ other_versions: [other(4, null), other(3, scores(4))] })).toEqual(["v3 is waiting for review"]);
    expect(titles({ other_versions: [other(4, scores(5), { is_candidate: false })] })).toEqual([]);
  });

  it("names a candidate that can replace the live version before a better one that can't", () => {
    const elsewhere = other(4, scores(2), { same_target: false });
    expect(titles({ other_versions: [elsewhere, other(3, scores(5))] })).toEqual(["v3 is waiting for review"]);
    expect(titles({ other_versions: [elsewhere] })).toEqual(["v4 is waiting for review"]);
  });

  it("never puts forward a candidate that is worse than its own baseline", () => {
    const by = (rmse: number, baseline: number, method: string) => ({ mse: rmse * rmse, rmse, baseline: { rmse: baseline, method } });
    const worse = other(3, by(5, 4, "same_time_last_week"));
    const live = by(6, 10, "average");
    expect(titles({ training_metrics: live, other_versions: [other(4, by(5.5, 10, "average")), worse] })).toEqual([
      "v4 is waiting for review",
    ]);
    expect(titles({ training_metrics: live, other_versions: [worse] })).toEqual([]);
  });

  it("ranks three versions by one measure when their baselines were made in different ways", () => {
    const by = (rmse: number, baseline: number, method: string) => ({ mse: rmse * rmse, rmse, baseline: { rmse: baseline, method } });
    const versions = [
      other(5, by(6, 10, "average")),
      other(4, by(5, 6.25, "same_time_last_week")),
      other(3, by(5.5, 7, "average")),
    ];
    const live = { mse: 49, rmse: 7 };
    for (const other_versions of [versions, [...versions].reverse()]) {
      expect(evaluateModel(source({ training_metrics: live, other_versions }), now).attention[0].action).toBe(
        "v4 has one. Compare them, then make v4 live."
      );
    }
  });

  it("compares versions by their improvement, as they can be validated on different rows", () => {
    const harder = { mse: 196, rmse: 14, baseline: { rmse: 28 } };
    expect(titles({ training_metrics: scores(12), other_versions: [other(3, harder)] })).toEqual([
      "Worse than the baseline",
      "v3 is waiting for review",
    ]);
    // Baselines made in different ways are harder or easier to beat, so the scores decide.
    const by = (rmse: number, baseline: number, method: string) => ({ mse: rmse * rmse, rmse, baseline: { rmse: baseline, method } });
    expect(
      titles({ training_metrics: by(6, 10, "average"), other_versions: [other(3, by(4, 5, "same_time_last_week"))] })
    ).toEqual(["v3 is waiting for review"]);
    const plain = { mse: 49, rmse: 7 };
    expect(titles({ other_versions: [other(3, plain)] })).toEqual([]);
    expect(titles({ other_versions: [other(3, plain, { same_target: false })] })).toEqual(["v3 is waiting for review"]);
  });

  it("tells an old live version from a model that isn't retrained", () => {
    const ago = (days: number) => new Date(now.getTime() - days * 86_400_000).toISOString();
    const warnings = (over: Partial<MLModelEvaluation>) =>
      evaluateModel(source({ trained_at: ago(300), file_known_since: ago(300), ...over }), now).attention;
    expect(warnings({ last_trained_at: ago(5) })).toEqual([
      { level: "warning", title: "The live version is 9 months old", action: "Check the newer versions before retraining." },
    ]);
    expect(warnings({ last_trained_at: ago(130) })[0].title).toBe("Not retrained for 4 months");
    for (const last_trained_at of [ago(300), null]) {
      expect(warnings({ last_trained_at, other_versions: [other(9, scores(9))] })[0].title).toBe("Not retrained for 9 months");
    }
  });

  it("gives a lower bound for the age when the training date wasn't recorded", () => {
    expect(describeModelAge({ trainedAt: "2026-12-10T12:00:00Z", knownSince: null }, now)).toBe("12 days");
    expect(describeModelAge({ trainedAt: null, knownSince: "2026-12-10T12:00:00Z" }, now)).toBe("At least 12 days");
    expect(describeModelAge({ trainedAt: null, knownSince: "2026-12-22T08:00:00Z" }, now)).toBe("Training date unknown");
    expect(describeModelAge({ trainedAt: null, knownSince: null }, now)).toBeNull();
  });

  it("lists serious reasons first and ranks models by them", () => {
    const old = { trained_at: "2026-06-01T12:00:00Z" };
    const serious = evaluateModel(source({ ...old, training_metrics: scores(12) }), now);
    expect(serious.attention.map((a) => a.level)).toEqual(["serious", "warning"]);
    const all = [undefined, evaluateModel(source(), now), evaluateModel(source(old), now), serious];
    expect(all.map(attentionRank)).toEqual([3, 2, 1, 0]);
  });
});
