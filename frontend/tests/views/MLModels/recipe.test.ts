/**
 * GEN-87: a model version's recipe shown as labelled rows.
 */
import { describe, it, expect } from "vitest";
import {
  compareVersions,
  formatRecipeValue,
  mainScore,
  recipeSections,
  scoreRows,
  versionSections,
} from "@/views/MLModels/helpers/recipe";

const recipe = {
  schema_version: 1,
  trained_at: "2026-12-10T09:30:00+00:00",
  run: { workflow_id: "wf-1", node_id: "train-1", pipeline_run_id: null },
  data: {
    source: "sales.csv",
    rows: { received: 60, with_target: 58, training: 41, validation: 15, left_out_by_steps: 2 },
    columns: ["x", "target"],
    date_column: "date",
    split_periods: {
      training: { start: "2024-01-01", end: "2024-02-12" },
      validation: { start: "2024-02-13", end: "2024-02-29" },
    },
    fingerprint: "ab12",
  },
  split: { method: "time_based", validation_split: 0.25, stratified: false },
  steps: {
    missing_value_handling: [],
    automatic_fills: ["x"],
    outlier_handling: [{ columnName: "x", strategy: "cap_outliers" }],
    scaling: { requested: "auto", used: "none" },
  },
  model: {
    type: "random_forest",
    task_type: "regression",
    parameters_given: { n_estimators: 10 },
    parameters_used: { n_estimators: 10, max_depth: null, bootstrap: true },
  },
  tuning: { method: "none", settings: {}, best_parameters: null },
  random_seed: { split: null, model: 7, tuning: 42 },
  libraries: { python: "3.12.4", "scikit-learn": "1.5.2", catboost: null },
};

const section = (title: string) => recipeSections(recipe).find((s) => s.title === title);
const value = (title: string, label: string) => section(title)?.rows.find((r) => r.label === label)?.value;

describe("recipeSections", () => {
  it("shows the data rows and dates it was trained on", () => {
    expect(value("Data", "Rows received")).toBe("60");
    expect(value("Data", "Rows with a target")).toBe("58");
    expect(value("Data", "Training rows")).toBe("41");
    expect(value("Data", "Left out by steps")).toBe("2");
    expect(value("Data", "Training period")).toBe("2024-01-01 – 2024-02-12");
    expect(value("Data", "Columns")).toBe("x, target");
  });

  it("leaves the dates out for a model with no date column (GEN-170)", () => {
    const undated = { ...recipe, data: { ...recipe.data, date_column: null, split_periods: {} } };
    const labels = recipeSections(undated).find((s) => s.title === "Data")?.rows.map((r) => r.label);
    expect(labels).toContain("Training rows");
    expect(labels).not.toContain("Date column");
    expect(labels).not.toContain("Training period");
    expect(labels).not.toContain("Validation period");
  });

  it("shows the split, steps, parameters, libraries and seed", () => {
    expect(value("Split", "Method")).toBe("Time-based");
    expect(value("Split", "Validation share")).toBe("25%");
    expect(value("Steps", "Filled automatically")).toBe("x");
    expect(value("Steps", "Outliers")).toBe('[{"columnName":"x","strategy":"cap_outliers"}]');
    expect(value("Steps", "Missing values")).toBeUndefined(); // empty, left out
    expect(value("Steps", "Scaling")).toBe("none (asked: auto)");
    expect(value("Parameters used", "bootstrap")).toBe("Yes");
    expect(value("Parameters used", "max_depth")).toBeUndefined();
    expect(value("Model", "Tuning")).toBe("None");
    expect(value("Random seed", "Split")).toBe("None (time split, not shuffled)");
    expect(value("Random seed", "Model")).toBe("7");
    expect(value("Random seed", "Tuning")).toBe("42");
    expect(value("Library versions", "scikit-learn")).toBe("1.5.2");
    expect(value("Library versions", "catboost")).toBe("not installed");
    expect(value("Run", "Node")).toBe("train-1");
  });

  it("reads a missing or broken recipe as nothing to show", () => {
    expect(recipeSections(null)).toEqual([]);
    expect(recipeSections({ data: "x", model: [] })).toEqual([]);
  });
});

describe("formatRecipeValue", () => {
  it("leaves out empty values", () => {
    expect(formatRecipeValue(null)).toBeUndefined();
    expect(formatRecipeValue([])).toBeUndefined();
    expect(formatRecipeValue({})).toBeUndefined();
    expect(formatRecipeValue(0)).toBe("0");
    expect(formatRecipeValue(false)).toBe("No");
  });
});


describe("version scores and comparing two versions", () => {
  const v1 = { metrics: { r2_score: 0.8123, rmse: 12.5, mae: 9.1 }, recipe };
  const v2 = {
    metrics: { r2_score: 0.8456, rmse: 11.2, mae: 9.1 },
    recipe: { ...recipe, model: { ...recipe.model, parameters_given: { n_estimators: 50 } } },
  };

  it("shows each version's scores, the main one first", () => {
    expect(mainScore(v1.metrics)).toBe("R² 0.8123");
    expect(mainScore({ accuracy: 0.9134, f1_score: 0.9 })).toBe("Accuracy 91.3%");
    expect(mainScore({})).toBeUndefined();
    expect(scoreRows(v1.metrics).map((r) => r.label)).toEqual(["R²", "RMSE", "MAE"]);
    expect(versionSections(v1.metrics, v1.recipe)[0]).toEqual({
      title: "Scores",
      rows: [
        { label: "R²", value: "0.8123" },
        { label: "RMSE", value: "12.5000" },
        { label: "MAE", value: "9.1000" },
      ],
    });
  });

  it("puts two versions side by side and marks what differs", () => {
    const sections = compareVersions(v1, v2);
    const scores = sections.find((s) => s.title === "Scores")!;
    expect(scores.rows.find((r) => r.label === "R²")).toEqual({
      label: "R²", values: ["0.8123", "0.8456"], differs: true,
    });
    expect(scores.rows.find((r) => r.label === "MAE")!.differs).toBe(false);
    const given = sections.find((s) => s.title === "Parameters given")!;
    expect(given.rows).toEqual([{ label: "n_estimators", values: ["10", "50"], differs: true }]);
    expect(sections.find((s) => s.title === "Data")!.rows.every((r) => !r.differs)).toBe(true);
  });

  it("shows a dash where only one version has a value", () => {
    const sections = compareVersions({ metrics: { r2_score: 0.5 }, recipe: null }, v1);
    const data = sections.find((s) => s.title === "Data")!;
    expect(data.rows[0].values[0]).toBe("—");
    expect(data.rows[0].differs).toBe(true);
  });
});
