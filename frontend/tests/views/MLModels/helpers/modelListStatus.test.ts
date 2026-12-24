/** What a model's row in the ML Models list says about how it is doing. */
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { MLModelEvaluation } from "@/services/mlModels";
import { ModelListDetails } from "@/views/MLModels/components/ModelListDetails";
import { modelEvaluationsQuery, modelListStatus } from "@/views/MLModels/helpers/modelListStatus";

// The API clients need a server address, which these rules don't use.
vi.mock("@/services/mlModels", () => ({ getMLModelEvaluations: vi.fn() }));
vi.mock("@/services/mlModelPipelines", () => ({ getModelPipelineRuns: vi.fn() }));

const OLD = "2026-10-01T12:00:00Z";
const NEW = "2026-12-01T12:00:00Z";

const source = (over: Partial<MLModelEvaluation> = {}): MLModelEvaluation => ({
  model_id: "m",
  live_version_number: 3,
  training_metrics: { mse: 36, rmse: 6, baseline: { rmse: 10, label: "Same time last week" } },
  trained_at: NEW,
  file_added_at: NEW,
  file_known_since: NEW,
  last_run_status: "completed",
  last_run_ended_at: NEW,
  last_trained_at: NEW,
  last_unversioned_training_at: null,
  has_versions: true,
  other_versions: [],
  ...over,
});

const nothingYet = source({
  live_version_number: null,
  training_metrics: null,
  trained_at: null,
  file_added_at: null,
  file_known_since: null,
  last_run_status: null,
  last_run_ended_at: null,
  last_trained_at: null,
  has_versions: false,
});

/** The row's text, one entry per detail. */
const shown = (evaluation: MLModelEvaluation) =>
  Object.fromEntries(
    [
      ...renderToStaticMarkup(createElement(ModelListDetails, { status: modelListStatus(evaluation) })).matchAll(
        /<dt[^>]*>(.*?)<\/dt><dd[^>]*>(.*?)<\/dd>/g
      ),
    ].map(([, label, value]) => [label, value.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim()])
  );

describe("a model's row in the ML Models list", () => {
  it("shows its live version, last training, score against the baseline and last run", () => {
    expect(shown(source())).toEqual({
      "Live version": "v3",
      "Last trained": "December 1, 2026",
      "Score against baseline": "Much better than baseline RMSE 40% lower than baseline (Same time last week)",
      "Last run": "Completed December 1, 2026",
    });
  });

  it("says there is none yet for a model with nothing", () => {
    expect(shown(nothingYet)).toEqual({
      "Live version": "None yet",
      "Last trained": "None yet",
      "Score against baseline": "None yet",
      "Last run": "None yet",
    });
  });

  it("says a live version has no baseline score yet", () => {
    for (const training_metrics of [null, {}, { mse: 36, rmse: 6 }]) {
      expect(shown(source({ training_metrics }))["Score against baseline"]).toBe("No baseline yet");
    }
  });

  it("doesn't grade scores that can't be compared", () => {
    const training_metrics = { mse: 36, rmse: 6, baseline: { rmse: 0 } };
    expect(shown(source({ training_metrics }))["Score against baseline"]).toBe("Not comparable");
  });

  it("says when the scores come from cross-validation", () => {
    const training_metrics = { mse: 36, rmse: 6, scoring: { method: "cross_validation", folds: 5 } };
    expect(shown(source({ training_metrics }))["Score against baseline"]).toContain("Scored by cross-validation");
  });

  it("shows a failed run", () => {
    expect(shown(source({ last_run_status: "failed" }))["Last run"]).toBe("Failed December 1, 2026");
  });

  it("shows a run without an end date by its status alone", () => {
    expect(shown(source({ last_run_ended_at: null }))["Last run"]).toBe("Completed");
  });
});

describe("last trained", () => {
  it("is the newest training, and says when an older live version was trained", () => {
    expect(shown(source({ trained_at: OLD }))["Last trained"]).toBe(
      "December 1, 2026 Live v3: trained October 1, 2026"
    );
  });

  it("says so when only the live version's date is unknown", () => {
    expect(shown(source({ trained_at: null }))["Last trained"]).toBe(
      "December 1, 2026 Live v3: training date not recorded"
    );
  });

  it("uses the live version's date when it is the only or the newest one known", () => {
    for (const last_trained_at of [null, OLD]) {
      expect(modelListStatus(source({ last_trained_at })).lastTrained).toMatchObject({ at: NEW, liveNote: null });
    }
  });

  it("isn't recorded for an uploaded or older model, live or not", () => {
    const noDates = { trained_at: null, last_trained_at: null };
    expect(shown(source(noDates))["Last trained"]).toBe("Not recorded");
    // Also when its only version is retired, which other_versions leaves out.
    expect(shown({ ...nothingYet, has_versions: true })["Last trained"]).toBe("Not recorded");
  });

  it("counts a run from before versions were kept, also when a later run failed", () => {
    const oldRun = { last_unversioned_training_at: OLD };
    expect(shown({ ...nothingYet, ...oldRun, last_run_status: "failed" })["Last trained"]).toBe("October 1, 2026");
    expect(shown(source({ trained_at: OLD, last_trained_at: null, last_unversioned_training_at: NEW }))["Last trained"]).toBe(
      "December 1, 2026 Live v3: trained October 1, 2026"
    );
    expect(shown(source(oldRun))["Last trained"]).toBe("December 1, 2026");
  });

  it("is none yet when a run finished without training anything", () => {
    expect(shown({ ...nothingYet, last_run_status: "completed" })["Last trained"]).toBe("None yet");
  });

  it("doesn't name a live version when there is none", () => {
    expect(modelListStatus(source({ live_version_number: null, trained_at: null })).lastTrained).toMatchObject({
      at: NEW,
      liveNote: null,
    });
  });
});

describe("before the answer", () => {
  const html = (status: null | undefined) => renderToStaticMarkup(createElement(ModelListDetails, { status }));

  it("doesn't say none yet while loading or after a failure", () => {
    expect(html(undefined)).not.toContain("None yet");
    expect(html(null)).not.toContain("None yet");
    expect(html(null)).toContain("Not available");
  });

  it("is read again each time the list opens", () => {
    expect(modelEvaluationsQuery.staleTime).toBe(0);
  });
});
