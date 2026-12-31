/**
 * GEN-170: the split method and date column a Train Model node saves.
 */
import { describe, it, expect } from "vitest";
import { splitFieldsToSave } from "@/views/AIAgents/Workflows/nodeDialogs/training/splitFields";

describe("splitFieldsToSave", () => {
  it("stores random with a date column, which training would otherwise read as a time split", () => {
    expect(splitFieldsToSave({ splitMethod: "random", dateColumn: "date" }, {})).toEqual({
      splitMethod: "random",
      dateColumn: "date",
    });
    expect(
      splitFieldsToSave({ splitMethod: "random", dateColumn: "date" }, { dateColumn: "date" })
    ).toEqual({ splitMethod: "random", dateColumn: "date" });
  });

  it("keeps a saved random split and its date column as they are", () => {
    const saved = { splitMethod: "random", dateColumn: "date" } as const;
    expect(splitFieldsToSave(saved, saved)).toEqual(saved);
  });

  it("trims a typed column name, so it matches the data", () => {
    expect(splitFieldsToSave({ splitMethod: "random", dateColumn: "date " }, {}).dateColumn).toBe("date");
  });

  it("keeps the spaces of a column the data really has", () => {
    expect(
      splitFieldsToSave({ splitMethod: "random", dateColumn: " date" }, {}, ["id", " date"]).dateColumn
    ).toBe(" date");
    // Saved before, with no analysis at hand (e.g. an imported workflow)
    const saved = { splitMethod: "random", dateColumn: " date" } as const;
    expect(splitFieldsToSave(saved, saved)).toEqual(saved);
  });

  it("removes a cleared date column from a random split", () => {
    expect(
      splitFieldsToSave({ splitMethod: "random", dateColumn: " " }, { splitMethod: "random", dateColumn: "date" })
    ).toEqual({ splitMethod: "random", dateColumn: undefined });
  });

  it("doesn't write back a split method that is only implied", () => {
    expect(splitFieldsToSave({ splitMethod: "random", dateColumn: "" }, {}).splitMethod).toBeUndefined();
    expect(
      splitFieldsToSave({ splitMethod: "time_based", dateColumn: "date" }, { dateColumn: "date" })
    ).toEqual({ splitMethod: undefined, dateColumn: "date" });
  });

  it("stores a time split picked by hand", () => {
    expect(splitFieldsToSave({ splitMethod: "time_based", dateColumn: "date" }, {})).toEqual({
      splitMethod: "time_based",
      dateColumn: "date",
    });
  });
});
