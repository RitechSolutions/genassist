/**
 * GEN-87: a model version's recipe shown as labelled rows.
 */
import { describe, it, expect } from "vitest";
import { formatRecipeValue, recipeSections } from "@/views/MLModels/helpers/recipe";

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
