/**
 * A version's scores say how they were made, and a version with no scores says why.
 */
import { describe, expect, it } from "vitest";
import { compareVersions, recipeSections, scoringLabel, versionSections } from "@/views/MLModels/helpers/recipe";

describe("scoringLabel", () => {
  it("names a validation split and a cross-validation with its folds", () => {
    expect(scoringLabel({ method: "validation_split" })).toBe("Validation split");
    expect(scoringLabel({ method: "cross_validation", folds: 5 })).toBe(
      "5-fold cross-validation (no validation split)"
    );
    expect(scoringLabel({ method: "cross_validation" })).toBe("Cross-validation (no validation split)");
    expect(scoringLabel({ method: "cross_validation", folds: 5, rows: 20000 })).toBe(
      "5-fold cross-validation on 20,000 of the training rows (no validation split)"
    );
    expect(scoringLabel({ method: "cross_validation", folds: 5, tuned: true })).toBe(
      "5-fold cross-validation, the rows its parameters were tuned on (no validation split)"
    );
    expect(scoringLabel({ method: "cross_validation", folds: 5, prepared_per_fold: true })).toBe(
      "5-fold cross-validation, with preparation learned inside each fold (no validation split)"
    );
  });

  it("says nothing for scores with no recorded method", () => {
    expect(scoringLabel(undefined)).toBeUndefined();
    expect(scoringLabel({ method: "other" })).toBeUndefined();
  });
});

describe("versionSections scores", () => {
  it("adds how the scores were made after them", () => {
    const [scores] = versionSections({ r2_score: 0.91, scoring: { method: "cross_validation", folds: 4 } }, null);
    expect(scores.title).toBe("Scores");
    expect(scores.rows).toContainEqual({ label: "R²", value: "0.9100" });
    expect(scores.rows.at(-1)).toEqual({ label: "Scored by", value: "4-fold cross-validation (no validation split)" });
  });

  it("shows why a version has no scores", () => {
    expect(versionSections({}, null, "Uploaded, not scored")).toEqual([
      { title: "Scores", rows: [{ label: "Not scored", value: "Uploaded, not scored" }] },
    ]);
  });

  it("shows no Scores section with no scores and no reason", () => {
    expect(versionSections(null, null)).toEqual([]);
  });

  it("compares a scored version with an unscored one", () => {
    const [scores] = compareVersions(
      { metrics: { r2_score: 0.5 }, recipe: null },
      { metrics: null, recipe: null, scoreNote: "Migrated, not scored" }
    );
    expect(scores.rows).toContainEqual({ label: "Not scored", values: ["—", "Migrated, not scored"], differs: true });
  });
});

describe("recipe split", () => {
  it("says how a run was scored", () => {
    const split = recipeSections({ split: { method: "random", validation_split: 0, scored_by: { method: "cross_validation", folds: 5 } } })
      .find((section) => section.title === "Split");
    expect(split?.rows).toContainEqual({ label: "Scored by", value: "5-fold cross-validation (no validation split)" });
  });
});
