/**
 * GEN-81 (1.17): Evaluations grades a model by its improvement over a naive
 * baseline scored on the same validation rows, not by fixed R² bands.
 */
import { describe, it, expect } from "vitest";
import { compareToBaseline, describeBaseline, extractBaseline } from "@/views/TestSuites/helpers/baselineGrade";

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

  it.each([
    [7, "Much better than baseline"], // 30% lower
    [7.01, "Better than baseline"],
    [9, "Better than baseline"], // 10% lower
    [9.01, "About the same as baseline"],
    [10.49, "About the same as baseline"],
    [10.5, "Worse than baseline"], // 5% higher
  ])("grades regression at the edges agreed in GEN-99: RMSE %s against 10", (rmse, grade) => {
    expect(compareToBaseline("regression", { rmse }, { rmse: 10 })?.grade).toBe(grade);
  });

  it.each([
    [0.9, "Much better than baseline"], // +10 points
    [0.899, "Better than baseline"],
    [0.83, "Better than baseline"], // +3 points
    [0.829, "About the same as baseline"],
    [0.791, "About the same as baseline"],
    [0.79, "Worse than baseline"], // -1 point
  ])("grades classification at the edges agreed in GEN-99: accuracy %s against 0.8", (accuracy, grade) => {
    expect(compareToBaseline("classification", { accuracy }, { accuracy: 0.8 })?.grade).toBe(grade);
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
