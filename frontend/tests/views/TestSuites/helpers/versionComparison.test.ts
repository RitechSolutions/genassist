/** GEN-102 (1.21): a model's candidate next to its live version. */
import { describe, expect, it, vi } from "vitest";
import type { MLModelEvaluation, MLModelVersion } from "@/services/mlModels";
import { evaluateModel } from "@/views/TestSuites/helpers/modelAttention";
import { comparableVersions, compareWithLive } from "@/views/TestSuites/helpers/versionComparison";

// The API client needs a server address, which these rules don't use.
vi.mock("@/services/mlModelPipelines", () => ({ getModelPipelineRuns: vi.fn() }));

const version = (version_number: number, over: Partial<MLModelVersion> = {}): MLModelVersion => ({
  id: `id-${version_number}`,
  model_id: "m",
  version_number,
  stage: "candidate",
  model_type: "xgboost",
  features: ["a", "b"],
  target_variable: "sales",
  source: "training",
  created_at: "2026-12-10T12:00:00Z",
  ...over,
});
const regression = (rmse: number, baseline?: number, method = "average") => ({
  mse: rmse * rmse,
  rmse,
  ...(baseline ? { baseline: { rmse: baseline, method, label: "Average" } } : {}),
});
const evaluation = (over: Partial<MLModelEvaluation> = {}): MLModelEvaluation => ({
  model_id: "m",
  live_version_number: 2,
  training_metrics: null,
  trained_at: null,
  file_added_at: null,
  file_known_since: null,
  last_run_status: null,
  last_run_ended_at: null,
  last_trained_at: null,
  other_versions: [],
  ...over,
});
const other = (version_number: number, rmse: number, is_candidate = true) => ({
  version_number,
  is_candidate,
  same_target: true,
  training_metrics: regression(rmse, 10),
});
const compare = (
  live: Record<string, unknown> | null,
  candidate: Record<string, unknown> | null,
  over: Partial<MLModelVersion> = {}
) =>
  compareWithLive(
    version(2, { stage: "active", training_metrics: live }),
    version(3, { training_metrics: candidate, ...over })
  );

describe("compareWithLive", () => {
  it("shows both versions' scores with each one's baseline, the live version first", () => {
    const { scores } = compare(regression(6, 10), regression(4, 12));
    const row = (title: string, label: string) =>
      scores.find((s) => s.title === title)?.rows.find((r) => r.label === label)?.values;
    expect(row("Scores", "RMSE")).toEqual(["6.0000", "4.0000"]);
    expect(row("Baseline (same validation rows)", "RMSE")).toEqual(["10.0000", "12.0000"]);
  });

  it("judges by the improvement on each one's baseline, not by the raw score", () => {
    // v3's RMSE is higher, but its rows were harder: it removes more of its baseline's error.
    expect(compare(regression(6, 10), regression(8, 20)).verdict).toMatchObject({
      result: "better",
      title: "v3 scores better than v2",
    });
    expect(compare(regression(6, 10), regression(5, 6)).verdict.result).toBe("worse");
    expect(compare(regression(5, 10), regression(10, 20)).verdict.result).toBe("same");
  });

  it("falls back to the scores when the baselines are missing or made differently", () => {
    const { verdict } = compare(regression(6), regression(5, 10));
    expect(verdict.result).toBe("better");
    expect(verdict.detail).toContain("RMSE only");
    expect(compare(regression(6, 10), regression(7, 20, "same_time_last_week")).verdict.result).toBe("worse");
  });

  it("compares classifiers by accuracy", () => {
    expect(compare({ accuracy: 0.8 }, { accuracy: 0.9 }).verdict.result).toBe("better");
  });

  it.each([
    ["a version without scores", compare(regression(6, 10), null), "v3 has no saved scores."],
    ["neither scored", compare(null, null), "v2 and v3 have no saved scores."],
    [
      "another target",
      compare(regression(6, 10), regression(4, 10), { target_variable: "visits" }),
      "v3 predicts visits, v2 predicts sales.",
    ],
    ["a number and a class", compare(regression(6, 10), { accuracy: 0.9 }), "One predicts a number"],
    [
      "a cross-validation and a validation split",
      compare({ ...regression(6), scoring: { method: "cross_validation" } }, regression(4)),
      "One was scored by cross-validation",
    ],
    [
      "RMSE and R² that disagree",
      compare({ ...regression(500), r2_score: 0.98 }, { ...regression(4), r2_score: 0.9 }),
      "scored on different rows",
    ],
    ["no score in common", compare({ r2_score: 0.8 }, regression(4)), "no score in common"],
  ])("doesn't call either better: %s", (_, { verdict }, why) => {
    expect(verdict.result).toBeNull();
    expect(verdict.detail).toContain(why);
  });

  it("still compares another model type, and says what differs", () => {
    const { verdict, differences } = compare(regression(6, 10), regression(4, 10), {
      model_type: "random_forest",
      features: ["a", "c"],
      file_name: "new.pkl",
    });
    expect(verdict.result).toBe("better");
    expect(differences.map((r) => r.label)).toEqual(["Model type", "Features", "Only in this version"]);
    expect(compare(regression(6, 10), regression(4, 10)).differences).toEqual([]);
  });

  it("doesn't let the weekly baseline alone call a lower error worse", () => {
    const weekly = (rmse: number, baseline: number) => regression(rmse, baseline, "same_time_last_week");
    // v2's baseline can be from before GEN-164, when it was easier to beat.
    const { verdict } = compare(weekly(6, 12), weekly(5, 8));
    expect(verdict.result).toBeNull();
    expect(verdict.detail).toContain("weekly baseline");
    expect(compare(weekly(6, 12), weekly(4, 12)).verdict.result).toBe("better");
    expect(compare(weekly(4, 12), weekly(6, 12)).verdict.result).toBe("worse");
  });

  it("uses the scores the table shows for a live version that stores none", () => {
    const live = version(2, { stage: "active", training_metrics: null });
    const candidate = version(3, { training_metrics: regression(4, 10) });
    const row = evaluation({ training_metrics: regression(6, 10) });
    expect(compareWithLive(live, candidate, row).verdict.result).toBe("better");
    expect(compareWithLive(live, candidate).verdict.result).toBeNull();
    // Stored but empty means its file has no scores, so nothing stands in for them.
    expect(compareWithLive({ ...live, training_metrics: {} }, candidate, row).verdict.result).toBeNull();
    // Another version was live when the table was read: its scores aren't this one's.
    expect(compareWithLive(live, candidate, { ...row, live_version_number: 1 }).verdict.result).toBeNull();
  });
});

describe("comparableVersions", () => {
  it("offers open candidates that can be promoted, newest first", () => {
    const versions = [
      version(1, { stage: "retired" }),
      version(2, { stage: "active" }),
      version(3),
      version(4),
      version(5), // Its run failed, so the evaluation leaves it out.
    ];
    const row = evaluation({ other_versions: [other(4, 5), other(3, 5), other(1, 5, false)] });
    const { live, candidates } = comparableVersions(versions, row);
    expect(live?.version_number).toBe(2);
    expect(candidates.map((v) => v.version_number)).toEqual([4, 3]);
  });
});

describe("the candidate a model's row offers to compare", () => {
  const toCompare = (over: Partial<MLModelEvaluation>) =>
    evaluateModel(evaluation({ training_metrics: regression(6, 10), ...over }), new Date("2026-12-22T12:00:00Z"))
      .candidateToCompare;

  it("is the one the row names as waiting for review", () => {
    expect(toCompare({ other_versions: [other(4, 5), other(3, 3)] })).toBe(3);
  });

  it("is the one named for its baseline when the live version has none", () => {
    expect(toCompare({ training_metrics: regression(6), other_versions: [other(4, 5), other(3, 3)] })).toBe(3);
  });

  it("is the newest when every candidate scores worse", () => {
    expect(toCompare({ other_versions: [other(4, 9), other(3, 8)] })).toBe(4);
  });

  it("is none without a candidate or a live version", () => {
    expect(toCompare({ other_versions: [other(1, 3, false)] })).toBeNull();
    expect(toCompare({ live_version_number: null, other_versions: [other(3, 3)] })).toBeNull();
  });
});
