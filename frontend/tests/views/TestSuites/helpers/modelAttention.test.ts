/** GEN-101 (1.20): one evaluation per model, with its age and what needs attention. */
import { describe, expect, it, vi } from "vitest";
import type { MLModelEvaluation } from "@/services/mlModels";
import { attentionRank, describeModelAge, evaluateModel, formatModelAge } from "@/views/TestSuites/helpers/modelAttention";

// The API client needs a server address, which these rules don't use.
vi.mock("@/services/mlModelPipelines", () => ({ getModelPipelineRuns: vi.fn() }));

const now = new Date("2026-12-22T12:00:00Z");
const scores = (rmse: number) => ({ mse: rmse * rmse, rmse, baseline: { rmse: 10 } });
const source = (over: Partial<MLModelEvaluation> = {}): MLModelEvaluation => ({
  model_id: "m",
  live_version_number: 2,
  training_metrics: scores(6),
  trained_at: "2026-12-10T12:00:00Z",
  file_added_at: "2026-12-10T12:00:00Z",
  last_run_status: null,
  last_run_ended_at: null,
  candidate_version_number: null,
  candidate_training_metrics: null,
  baseline_version_number: null,
  baseline_version_metrics: null,
  file_known_since: over.trained_at ?? "2026-12-10T12:00:00Z",
  ...over,
});
const titles = (over: Partial<MLModelEvaluation>) => evaluateModel(source(over), now).attention.map((a) => a.title);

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
    expect(evaluateModel(source({ ...none, candidate_version_number: 1 }), now).attention).toEqual([
      { level: "serious", title: "No live version", action: "Review and promote v1." },
    ]);
  });

  it("reports a score worse than, the same as or without a baseline", () => {
    expect(titles({ training_metrics: scores(12) })).toEqual(["Worse than the baseline"]);
    expect(titles({ training_metrics: scores(10) })).toEqual(["No better than a simple guess"]);
    expect(titles({ training_metrics: { mse: 36, rmse: 6 } })).toEqual(["v2 has no baseline score"]);
    expect(titles({ training_metrics: null })).toEqual(["Can't be compared with a baseline"]);
  });

  it("points to a version that already has a baseline instead of asking to retrain", () => {
    const attention = (rmse: number, over: Partial<MLModelEvaluation> = {}) =>
      evaluateModel(
        source({
          training_metrics: { mse: 36, rmse: 6 },
          baseline_version_number: 3,
          baseline_version_metrics: scores(rmse),
          ...over,
        }),
        now
      ).attention.map((a) => a.action);
    expect(attention(6)).toEqual(["v3 has one. Compare them, then make v3 live."]);
    // Said once when that version is also the waiting candidate.
    expect(attention(6, { candidate_version_number: 3, candidate_training_metrics: scores(6) })).toHaveLength(1);
    // Not for one that scores worse than the live version.
    expect(attention(7)).toEqual(["Retrain, then promote the new version."]);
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

  it("reports a waiting candidate, also one older than an edited live version", () => {
    expect(titles({ candidate_version_number: 4 })).toEqual(["v4 is waiting for review"]);
    expect(titles({ candidate_version_number: 1 })).toEqual(["v1 is waiting for review"]);
  });

  it("doesn't ask to review a candidate that scores worse than the live version", () => {
    const candidate = (rmse: number) => titles({ candidate_version_number: 4, candidate_training_metrics: scores(rmse) });
    expect(candidate(7)).toEqual([]);
    expect(candidate(6)).toEqual(["v4 is waiting for review"]);
    expect(candidate(5)).toEqual(["v4 is waiting for review"]);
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
