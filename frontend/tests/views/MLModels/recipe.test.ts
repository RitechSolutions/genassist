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

describe("where the data came from (GEN-169)", () => {
  const source = {
    node_id: "source-1",
    node_type: "trainDataSourceNode",
    name: "Sales data",
    kind: "file",
    file_name: "sales.csv",
    storage_key: "uploads/3f2a.csv",
    rows_out: 1200,
  };
  const prep = {
    node_id: "prep-1",
    node_type: "preprocessingNode",
    name: "Clean",
    code_sha256: "c0de",
    rows_in: 1200,
    rows_out: 1080,
    steps: [
      { id: "a", type: "drop_column_or_row", label: "Remove Column/Row", rows_in: 1200, rows_out: 1080, columns_in: 5, columns_out: 5 },
      { id: "b", type: "drop_column_or_row", label: "Remove Column/Row", rows_in: 1080, rows_out: 1080, columns_in: 5, columns_out: 4 },
      { id: "c", type: "change_dtype", label: "Change Column Data Type", rows_in: null, rows_out: null, runs: 3 },
      { id: "d", type: "column_filter", label: "Column Filter", rows_in: null, rows_out: null },
    ],
  };
  const withUpstream = (upstream: unknown) => ({ ...recipe, data: { ...recipe.data, upstream } });
  const rowsOf = (upstream: unknown, title: string) =>
    recipeSections(withUpstream(upstream)).find((s) => s.title === title)?.rows.map((r) => [r.label, r.value]);

  it("names the source and its rows", () => {
    expect(rowsOf([source, prep], "Source data")).toEqual([
      ["File", "sales.csv"],
      ["Storage key", "uploads/3f2a.csv"],
      ["Rows", "1,200"],
      ["Node", "Sales data"],
      ["Node ID", "source-1"],
    ]);
    expect(rowsOf([{ ...source, file_name: undefined, storage_key: undefined, query_hash: "hmac-sha256:ab" }], "Source data"))
      .toContainEqual(["Query hash", "hmac-sha256:ab"]);
  });

  it("lists each step with its rows in and out, and the code's hash", () => {
    expect(rowsOf([source, prep], "Data Preprocessing")).toEqual([
      ["1. Remove Column/Row", "1,200 → 1,080 rows"],
      ["2. Remove Column/Row", "1,080 → 1,080 rows, 5 → 4 columns"],
      ["3. Change Column Data Type", "Ran 3 times, rows not recorded"],
      ["4. Column Filter", "Rows not recorded"],
      ["All steps and code", "1,200 → 1,080 rows"],
      ["Node", "Clean"],
      ["Node ID", "prep-1"],
      ["Code SHA-256", "c0de"],
    ]);
  });

  it("says so when the original source isn't known", () => {
    expect(rowsOf([], "Data")).toContainEqual(["Original source", "Not recorded"]);
    expect(rowsOf([prep], "Data")).toContainEqual(["Original source", "Not recorded"]);
    expect(rowsOf([source, prep], "Data")?.map(([label]) => label)).not.toContain("Original source");
    expect(rowsOf(undefined, "Data")?.map(([label]) => label)).not.toContain("Original source");
  });

  it("keeps several preprocessing nodes apart, and shows nothing for older recipes", () => {
    const titles = (upstream: unknown) => recipeSections(withUpstream(upstream)).map((s) => s.title);
    expect(titles([source, prep, prep]).slice(0, 4)).toEqual([
      "Source data", "Data Preprocessing 1", "Data Preprocessing 2", "Data",
    ]);
    expect(titles([source, prep, source]).slice(0, 3)).toEqual(["Source data 1", "Source data 2", "Data Preprocessing"]);
    expect(titles(undefined)[0]).toBe("Data");
    expect(titles(["x", null])[0]).toBe("Data");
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
