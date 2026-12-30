/**
 * GEN-81 (1.17): Evaluations grades a model by its improvement over a naive
 * baseline scored on the same validation rows, not by fixed R² bands.
 */
import { describe, it, expect } from "vitest";
import {
  compareToBaseline,
  describeBaseline,
  extractBaseline,
  scoreNextToBaseline,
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

describe("scoreNextToBaseline", () => {
  it("shows the model's score and the baseline's side by side (GEN-166)", () => {
    expect(scoreNextToBaseline("regression", { rmse: 3.12 }, { rmse: 5.03 })).toBe("RMSE 3.12 · baseline 5.03");
    expect(scoreNextToBaseline("classification", { accuracy: 0.92 }, { accuracy: 0.8 })).toBe(
      "Accuracy 0.9200 · baseline 0.8000"
    );
  });

  it("keeps small errors apart, with the same decimals on both", () => {
    expect(scoreNextToBaseline("regression", { rmse: 0.0312 }, { rmse: 0.0341 })).toBe("RMSE 0.0312 · baseline 0.0341");
    expect(scoreNextToBaseline("regression", { rmse: 0.95 }, { rmse: 1.2 })).toBe("RMSE 0.9500 · baseline 1.2000");
  });

  it("doesn't round tiny errors to zero", () => {
    expect(scoreNextToBaseline("regression", { rmse: 0.000031 }, { rmse: 0.00005 })).toBe(
      "RMSE 0.0000310 · baseline 0.0000500"
    );
    expect(scoreNextToBaseline("regression", { rmse: 0 }, { rmse: 0 })).toBe("RMSE 0.0000 · baseline 0.0000");
  });

  it("still shows both scores when a perfect baseline can't be graded against", () => {
    expect(compareToBaseline("regression", { rmse: 1 }, { rmse: 0 })).toBeNull();
    expect(scoreNextToBaseline("regression", { rmse: 1 }, { rmse: 0 })).toBe("RMSE 1.0000 · baseline 0.0000");
  });

  it("has nothing to show without a baseline or the score on both", () => {
    expect(scoreNextToBaseline("regression", { rmse: 3 }, undefined)).toBeNull();
    expect(scoreNextToBaseline("regression", { r2_score: 0.5 }, { rmse: 3 })).toBeNull();
    expect(scoreNextToBaseline("classification", { accuracy: 0.9 }, { f1_score: 0.5 })).toBeNull();
    expect(scoreNextToBaseline(null, {}, { rmse: 3 })).toBeNull();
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
