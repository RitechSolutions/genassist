/**
 * A model version's file and inputs, on its own and compared.
 */
import { describe, expect, it } from "vitest";
import {
  compareFileAndInputs,
  compareVersionDetails,
  fileAndInputs,
  VersionDetails,
  versionDetailTabs,
} from "@/views/MLModels/helpers/versionDetails";

const version = (fields: Partial<VersionDetails> = {}): VersionDetails => ({
  pkl_file_id: "file-1",
  pkl_file: null,
  file_name: "demand_xgboost.pkl",
  file_sha256: "a1b2c3d4e5f6".padEnd(64, "0"),
  model_type: "xgboost",
  features: ["store_size", "weekday"],
  target_variable: "units_sold",
  inference_params: null,
  training_metrics: null,
  recipe: null,
  ...fields,
});

const asObject = (v: VersionDetails) =>
  Object.fromEntries(fileAndInputs(v).rows.map((row) => [row.label, row.value]));
const differing = (a: VersionDetails, b: VersionDetails) =>
  compareFileAndInputs(a, b).rows.filter((row) => row.differs);

describe("fileAndInputs", () => {
  it("shows the file, short checksum, features in order and target of a version with no recipe", () => {
    expect(asObject(version())).toEqual({
      "File name": "demand_xgboost.pkl",
      "Checksum (SHA-256)": "a1b2c3d4e5f6",
      "Model type": "XGBoost",
      Target: "units_sold",
      "Features (2)": "store_size, weekday",
    });
  });

  it("keeps the full checksum for the tooltip", () => {
    expect(fileAndInputs(version()).rows[1].title).toBe(version().file_sha256);
  });

  it("shows the feature defaults in feature order, and the other settings", () => {
    const shown = fileAndInputs(
      version({
        inference_params: {
          featureDefaults: { weekday: "1", store_size: 0 },
          useTrainingFills: true,
          ratioBaselineColumn: "units_last_week",
        },
      })
    ).rows.slice(5);
    expect(shown).toEqual([
      { label: "Default for store_size", value: "0" },
      { label: "Default for weekday", value: '"1"' },
      { label: "Other missing inputs", value: "Filled with training values" },
      { label: "Ratio baseline column", value: "units_last_week" },
    ]);
  });

  it("says so when the file name or checksum isn't known", () => {
    const shown = asObject(version({ file_name: null, file_sha256: null }));
    expect(shown["File name"]).toBe("Not available");
    expect(shown["Checksum (SHA-256)"]).toBe("Not recorded");
  });

  it("ignores malformed inference settings", () => {
    expect(fileAndInputs(version({ inference_params: { featureDefaults: ["x"] } })).rows).toHaveLength(5);
  });
});

describe("versionDetailTabs", () => {
  const titles = (fields: Partial<VersionDetails>) =>
    Object.fromEntries(versionDetailTabs(version(fields)).map((tab) => [tab.id, tab.sections.map((s) => s.title)]));

  it("splits a version into its file and inputs, its scores next to the baseline's, and its recipe", () => {
    expect(
      titles({
        training_metrics: { r2_score: 0.8, rmse: 3, baseline: { method: "mean", rmse: 6 } },
        recipe: { split: { method: "random" }, model: { type: "xgboost" } },
      })
    ).toEqual({
      inputs: ["File and inputs"],
      scores: ["Scores", "Baseline (same validation rows)"],
      recipe: ["Split", "Model"],
    });
  });

  it("says why a version has no scores, and has something to say for an empty tab", () => {
    expect(titles({ score_note: "No validation rows." }).scores).toEqual(["Scores"]);
    const tabs = versionDetailTabs(version());
    expect(tabs.filter((tab) => tab.sections.length === 0).map((tab) => tab.id)).toEqual(["scores", "recipe"]);
    expect(tabs.every((tab) => tab.sections.length > 0 || tab.empty)).toBe(true);
  });
});

describe("comparing file and inputs", () => {
  it("marks nothing for the same file and inputs", () => {
    expect(differing(version(), version())).toEqual([]);
  });

  it("marks a retrained file that kept its name", () => {
    const rows = differing(version(), version({ pkl_file_id: "file-2", file_sha256: "b".repeat(64) }));
    expect(rows).toEqual([
      { label: "Checksum (SHA-256)", values: ["a1b2c3d4e5f6", "bbbbbbbbbbbb"], differs: true },
    ]);
  });

  it("marks different files whose checksums weren't recorded", () => {
    const a = version({ file_sha256: null });
    expect(differing(a, version({ file_sha256: null, pkl_file_id: "file-2" })).map((r) => r.label)).toEqual([
      "Checksum (SHA-256)",
    ]);
    expect(differing(a, version({ file_sha256: null }))).toEqual([]);
  });

  it("lists the features only one version has", () => {
    const rows = differing(version(), version({ features: ["weekday", "promo"], target_variable: "revenue" }));
    expect(rows).toEqual([
      { label: "Target", values: ["units_sold", "revenue"], differs: true },
      { label: "Features", values: ["store_size, weekday", "weekday, promo"], differs: true },
      { label: "Only in this version", values: ["store_size", "promo"], differs: true },
    ]);
  });

  it("says when only the order of the features differs", () => {
    expect(differing(version(), version({ features: ["weekday", "store_size"] })).map((r) => r.label)).toEqual([
      "Features (order differs)",
    ]);
  });

  it("shows an edited default even when the two share a recipe and scores", () => {
    const shared = { training_metrics: { r2_score: 0.8 }, recipe: { split: { method: "random" } } };
    const rows = compareVersionDetails(
      version(shared),
      version({ ...shared, inference_params: { featureDefaults: { store_size: 120 } } })
    )
      .flatMap((section) => section.rows)
      .filter((row) => row.differs);
    expect(rows).toEqual([{ label: "Default for store_size", values: ["—", "120"], differs: true }]);
  });
});
