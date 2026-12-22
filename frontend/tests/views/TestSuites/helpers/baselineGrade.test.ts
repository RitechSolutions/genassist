/**
 * GEN-81 (1.17): Evaluations grades a model by its improvement over a naive
 * baseline scored on the same validation rows, not by fixed R² bands.
 */
import { describe, it, expect } from "vitest";
import {
  baselineScoreText,
  compareByBaseline,
  compareToBaseline,
  describeBaseline,
  extractBaseline,
  rankingMetric,
} from "@/views/TestSuites/helpers/baselineGrade";

describe("compareToBaseline", () => {
  it("does not call a model excellent when last week's value does as well", () => {
    // R² 0.92 would be "Excellent" on the fixed bands.
    const comparison = compareToBaseline(
      "regression",
      { rmse: 10, r2_score: 0.92 },
      { rmse: 10.2, r2_score: 0.91, label: "Same time last week" }
    );
    expect(comparison?.grade).toBe("About the same as baseline");
    expect(comparison?.text).toBe("RMSE 2% lower than baseline");
    expect(comparison?.baselineLabel).toBe("Same time last week");
  });

  it("grades regression by the share of the baseline's error removed", () => {
    expect(compareToBaseline("regression", { rmse: 6 }, { rmse: 10 })?.grade).toBe("Much better than baseline");
    expect(compareToBaseline("regression", { rmse: 8.5 }, { rmse: 10 })?.grade).toBe("Better than baseline");
    const worse = compareToBaseline("regression", { rmse: 12 }, { rmse: 10 });
    expect(worse?.grade).toBe("Worse than baseline");
    expect(worse?.text).toBe("RMSE 20% higher than baseline");
  });

  it("grades classification by accuracy points over the most common class", () => {
    const comparison = compareToBaseline("classification", { accuracy: 0.92 }, { accuracy: 0.8 });
    expect(comparison?.grade).toBe("Much better than baseline");
    expect(comparison?.text).toBe("+12.0 accuracy points vs baseline");
    expect(compareToBaseline("classification", { accuracy: 0.81 }, { accuracy: 0.8 })?.grade).toBe(
      "About the same as baseline"
    );
  });

  it("says why the baseline is the average when it fell back to it (GEN-165)", () => {
    const comparison = compareToBaseline(
      "regression",
      { rmse: 2 },
      { rmse: 10, label: "Average of the training rows", reason: "several rows share a timestamp" }
    );
    expect(comparison?.grade).toBe("Much better than baseline");
    expect(comparison?.reason).toBe("several rows share a timestamp");
    expect(comparison?.baselineLabel).toBe("Average of the training rows, because several rows share a timestamp");
    expect(compareToBaseline("regression", { rmse: 2 }, { rmse: 10, label: "Same time last week" })?.reason).toBeUndefined();
  });

  it("has nothing to say without a baseline or the metric it compares", () => {
    expect(compareToBaseline("regression", { rmse: 5 }, undefined)).toBeNull();
    expect(compareToBaseline("regression", { r2_score: 0.5 }, { rmse: 3 })).toBeNull();
    expect(compareToBaseline("regression", { rmse: 1 }, { rmse: 0 })).toBeNull();
  });
});

describe("extractBaseline", () => {
  it("reads the baseline stored with the training metrics, ignoring the rest", () => {
    const stored = {
      rmse: 4,
      r2_score: 0.7,
      baseline: { method: "average", label: "Average of the training rows", rmse: 6, r2_score: -0.01, junk: "x" },
    };
    expect(extractBaseline(stored.baseline)).toEqual({
      method: "average",
      label: "Average of the training rows",
      rmse: 6,
      r2_score: -0.01,
    });
    expect(extractBaseline({ method: "average", reason: "several rows share a timestamp", rmse: 6 })).toEqual({
      method: "average",
      reason: "several rows share a timestamp",
      rmse: 6,
    });
    expect(extractBaseline(undefined)).toBeUndefined();
    expect(extractBaseline({})).toBeUndefined();
  });
});

describe("describeBaseline", () => {
  it("is the label, with the reason when there is one", () => {
    expect(describeBaseline({ label: "Same time last week" })).toBe("Same time last week");
    expect(describeBaseline({ label: "Average of the training rows", reason: "x" })).toBe(
      "Average of the training rows, because x"
    );
    expect(describeBaseline({})).toBe("Baseline");
  });
});

describe("baselineScoreText", () => {
  it("is the baseline's value for the same score (GEN-99)", () => {
    const metrics = { rmse: 10, r2_score: 0.92 };
    const baseline = { rmse: 10.2, r2_score: 0.91 };
    expect(baselineScoreText(metrics, baseline, "r2_score")).toBe("Baseline 0.9100");
    expect(baselineScoreText(metrics, baseline, "rmse")).toBe("Baseline 10.2000");
  });

  it("names the baseline when asked to, if it has a name", () => {
    const baseline = { accuracy: 0.76, label: "Most common class" };
    expect(baselineScoreText({ accuracy: 0.7933 }, baseline, "accuracy", true)).toBe(
      "Baseline (Most common class) 0.7600"
    );
    expect(baselineScoreText({ accuracy: 0.7933 }, baseline, "accuracy")).toBe("Baseline 0.7600");
    expect(baselineScoreText({ accuracy: 0.7933 }, { accuracy: 0.76 }, "accuracy", true)).toBe("Baseline 0.7600");
  });

  it("shows a baseline score of 0", () => {
    expect(baselineScoreText({ f1_score: 0.8 }, { f1_score: 0 }, "f1_score")).toBe("Baseline 0.0000");
  });

  it("shows a dash when the baseline lacks the score, and nothing without a baseline or a model score", () => {
    expect(baselineScoreText({ mae: 2 }, { rmse: 3 }, "mae")).toBe("Baseline —");
    expect(baselineScoreText({ mae: 2 }, undefined, "mae")).toBeNull();
    expect(baselineScoreText({ rmse: 2 }, { rmse: 3, mae: 1 }, "mae")).toBeNull();
  });
});

describe("rankingMetric", () => {
  it("shows the score the grade agrees with when F1 and accuracy disagree (GEN-99)", () => {
    const metrics = { accuracy: 0.93, f1_score: 0.94 };
    const baseline = { accuracy: 0.95, f1_score: 0.9256 };
    expect(compareToBaseline("classification", metrics, baseline)?.grade).toBe("Worse than baseline");
    const metric = rankingMetric("classification");
    expect(metrics[metric as "accuracy"]).toBeLessThan(baseline[metric as "accuracy"]);
    expect(rankingMetric("regression")).toBe("r2_score");
  });
});

describe("compareByBaseline", () => {
  const classifier = (name: string, accuracy: number | undefined, f1_score: number, baselineAccuracy?: number) => {
    const metrics = { accuracy, f1_score };
    const baseline = baselineAccuracy === undefined ? undefined : { accuracy: baselineAccuracy };
    return {
      name,
      taskType: "classification" as const,
      metrics,
      comparison: compareToBaseline("classification", metrics, baseline),
    };
  };
  const order = (models: ReturnType<typeof classifier>[]) => [...models].sort(compareByBaseline).map((m) => m.name);

  it("orders classifiers without a baseline by the accuracy shown, not by F1 (GEN-99)", () => {
    const lowerAccuracy = classifier("lower accuracy", 0.8, 0.9);
    const higherAccuracy = classifier("higher accuracy", 0.95, 0.85);
    expect(order([lowerAccuracy, higherAccuracy])).toEqual(["higher accuracy", "lower accuracy"]);
    expect(order([higherAccuracy, lowerAccuracy])).toEqual(["higher accuracy", "lower accuracy"]);
  });

  it("puts improvement over the baseline first, and models without a baseline last", () => {
    expect(
      order([
        classifier("no baseline", 0.99, 0.99),
        classifier("small gain", 0.9, 0.9, 0.88),
        classifier("big gain", 0.7, 0.7, 0.5),
      ])
    ).toEqual(["big gain", "small gain", "no baseline"]);
  });

  it("puts a model without the shown score after those with it", () => {
    expect(order([classifier("F1 only", undefined, 0.99), classifier("scored", 0.6, 0.6)])).toEqual([
      "scored",
      "F1 only",
    ]);
  });
});
