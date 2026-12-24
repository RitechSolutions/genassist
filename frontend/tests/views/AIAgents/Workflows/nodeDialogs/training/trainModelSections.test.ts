/**
 * 3.15: the Train Model dialog's Model section fields and last-run line.
 */
import { describe, it, expect } from "vitest";
import {
  classWeightFieldFor,
  dedicatedParams,
  knownTask,
  modelsForTask,
  objectiveFieldFor,
  formatParameterValue,
  parseParameterValue,
  withParameter,
} from "@/views/AIAgents/Workflows/nodeDialogs/training/modelSettings";
import { lastRunSummary } from "@/views/AIAgents/Workflows/nodeDialogs/training/lastRun";

describe("modelSettings - options that don't apply are hidden", () => {
  it("offers only the models that fit the task", () => {
    const regression = modelsForTask("regression").map((m) => m.value);
    const classification = modelsForTask("classification").map((m) => m.value);
    expect(regression).toContain("linear_regression");
    expect(regression).not.toContain("logistic_regression");
    expect(classification).toContain("logistic_regression");
    expect(classification).not.toContain("ridge_regression");
    expect(modelsForTask("auto").length).toBe(regression.length + 1);
  });

  it("knows the task from a single-task model even when the task type is auto", () => {
    expect(knownTask("linear_regression", "auto")).toBe("regression");
    expect(knownTask("xgboost", "auto")).toBeUndefined();
    expect(knownTask("xgboost", "classification")).toBe("classification");
  });

  it("shows class weights for classification only, and objective per task", () => {
    expect(classWeightFieldFor("random_forest", "classification")?.param).toBe("class_weight");
    expect(classWeightFieldFor("catboost", "classification")?.param).toBe("auto_class_weights");
    expect(classWeightFieldFor("random_forest", "regression")).toBeUndefined();
    expect(classWeightFieldFor("xgboost", "classification")).toBeUndefined();

    expect(objectiveFieldFor("xgboost", "regression")?.param).toBe("objective");
    expect(objectiveFieldFor("random_forest", "classification")?.options.map((o) => o.value)).toEqual([
      "gini",
      "entropy",
      "log_loss",
    ]);
    expect(objectiveFieldFor("xgboost", undefined)).toBeUndefined();
    expect(objectiveFieldFor("knn", "regression")).toBeUndefined();
    expect([...dedicatedParams("random_forest")].sort()).toEqual(["class_weight", "criterion"]);
  });
});

describe("modelSettings - parameters as a form instead of JSON", () => {
  it("reads typed values the way JSON would have held them", () => {
    expect(parseParameterValue("")).toBeUndefined();
    expect(parseParameterValue(" 200 ")).toBe(200);
    expect(parseParameterValue("0.05")).toBe(0.05);
    expect(parseParameterValue("1e-3")).toBe(0.001);
    expect(parseParameterValue("True")).toBe(true);
    expect(parseParameterValue("None")).toBeNull();
    expect(parseParameterValue('{"0": 1, "1": 5}')).toEqual({ "0": 1, "1": 5 });
    expect(parseParameterValue("sqrt")).toBe("sqrt");
    expect(parseParameterValue("{{ params.depth }}")).toBe("{{ params.depth }}");
  });

  it("shows saved values and leaves other parameters untouched", () => {
    expect(formatParameterValue(null)).toBe("None");
    expect(formatParameterValue({ a: 1 })).toBe('{"a":1}');
    const saved = { max_depth: 6, class_weight: { yes: 3 } };
    expect(withParameter(saved, "max_depth", undefined)).toEqual({ class_weight: { yes: 3 } });
    expect(withParameter(saved, "n_estimators", 300)).toEqual({ ...saved, n_estimators: 300 });
    expect(saved).toEqual({ max_depth: 6, class_weight: { yes: 3 } });
  });
});

describe("lastRunSummary", () => {
  const output = {
    success: true,
    model_type: "xgboost",
    metrics: { r2_score: 0.8321, rmse: 12.5 },
    training_samples: 800,
    validation_samples: 200,
    model_version: 4,
  };

  it("says when the score comes from cross-validation", () => {
    const output = { success: true, model_type: "xgboost", metrics: { r2_score: 0.8 } };
    expect(lastRunSummary({ ...output, scoring: { method: "cross_validation", folds: 5 } })).toContain(
      "R² 0.800 (by cross-validation)"
    );
    expect(lastRunSummary({ ...output, scoring: { method: "validation_split" } })).not.toContain("cross-validation");
  });

  it("is one line with model, score, rows and version", () => {
    expect(lastRunSummary(output)).toBe("XGBoost · R² 0.832 · 800 training / 200 validation rows · version 4");
  });

  it("adds the baseline and date ranges once a run reports them", () => {
    const summary = lastRunSummary({
      ...output,
      baseline: { r2_score: 0.61 },
      date_ranges: {
        training: { start: "2024-01-01", end: "2024-09-30" },
        validation: { start: "2024-10-01", end: "2024-12-31" },
      },
    });
    expect(summary).toBe(
      "XGBoost · R² 0.832 (baseline 0.610) · train 2024-01-01 – 2024-09-30 · validation 2024-10-01 – 2024-12-31 · version 4"
    );
  });

  it("shows accuracy as a percentage and nothing for a failed or missing run", () => {
    expect(lastRunSummary({ success: true, model_type: "random_forest", metrics: { accuracy: 0.9134 } })).toBe(
      "Random Forest · Accuracy 91.3%"
    );
    expect(lastRunSummary({ success: false })).toBeUndefined();
    expect(lastRunSummary(undefined)).toBeUndefined();
  });
});
