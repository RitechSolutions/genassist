import { describe, expect, it } from "vitest";
import { baselineComparison, baselineRows, compareVersions, versionSections } from "@/views/MLModels/helpers/recipe";

const regression = {
  r2_score: 0.83,
  rmse: 6.5,
  mae: 4,
  baseline: { method: "same_time_last_week", label: "Same time last week", rmse: 10, r2_score: 0.6, mae: 7 },
};

const classification = {
  accuracy: 0.9,
  f1_score: 0.88,
  baseline: { method: "most_common_class", label: "Most common class", accuracy: 0.7, f1_score: 0.58 },
};

describe("a version's stored baseline (GEN-98)", () => {
  it("shows which baseline, its scores and how a forecast compares", () => {
    const rows = baselineRows(regression);
    expect(rows[0]).toEqual({ label: "Compared with", value: "Same time last week" });
    expect(rows).toContainEqual({ label: "RMSE", value: "10.0000" });
    expect(rows).toContainEqual({ label: "R²", value: "0.6000" });
    expect(rows.at(-1)).toEqual({ label: "Model vs baseline", value: "Much better than baseline (RMSE 35% lower than baseline)" });
  });

  it("compares a classifier with the most common class", () => {
    expect(baselineComparison(classification)?.grade).toBe("Much better than baseline");
    expect(baselineRows(classification)).toContainEqual({ label: "Accuracy", value: "70.0%" });
  });

  it("says why an average stood in for last week", () => {
    const rows = baselineRows({
      rmse: 5,
      baseline: { method: "average", label: "Average of the training rows", reason: "several rows share a timestamp", rmse: 5 },
    });
    expect(rows[0].value).toBe("Average of the training rows, because several rows share a timestamp");
    expect(rows.at(-1)?.value).toMatch(/^About the same as baseline/);
  });

  it("adds a Baseline section after the scores, and nothing for a version without one", () => {
    expect(versionSections(regression, null).map((s) => s.title)).toEqual(["Scores", "Baseline (same validation rows)"]);
    expect(versionSections({ r2_score: 0.5 }, null).map((s) => s.title)).toEqual(["Scores"]);
    expect(baselineComparison({ r2_score: 0.5 })).toBeNull();
  });

  it("marks a different baseline score when two versions are compared", () => {
    const worse = { ...regression, baseline: { ...regression.baseline, rmse: 7 } };
    const section = compareVersions({ metrics: regression, recipe: null }, { metrics: worse, recipe: null }).find(
      (s) => s.title === "Baseline (same validation rows)"
    );
    expect(section?.rows.find((r) => r.label === "RMSE")?.differs).toBe(true);
    expect(section?.rows.find((r) => r.label === "Compared with")?.differs).toBe(false);
  });
});
