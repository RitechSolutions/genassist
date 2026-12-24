import { describe, expect, it } from "vitest";
import {
  defaultFieldError,
  defaultFieldText,
  defaultFieldTexts,
  enteredText,
  readDefaultField,
  readDefaultFields,
} from "@/views/MLModels/helpers/featureDefaults";

describe("readDefaultField", () => {
  it.each([
    ["", undefined],
    ["  ", undefined],
    ["0", 0],
    [" -1.5 ", -1.5],
    [".5", 0.5],
    ["1e3", 1000],
    ["true", true],
    ["False", false],
    ["unknown", "unknown"],
    ["007", "007"],
    ["1,5", "1,5"],
    ["1e999", "1e999"],
    ['"12"', "12"],
    ['"true"', "true"],
    ['"', '"'],
    ['"a" or "b"', '"a" or "b"'],
  ])("reads %j as %j", (raw, value) => {
    expect(readDefaultField(raw)).toBe(value);
  });
});

describe("defaultFieldText", () => {
  it.each([0, -1.5, 1e21, 1e-7, true, false, "unknown", "12", "true", "", " padded ", '"quoted"', "007", "none", "NaN", "True"])(
    "shows %j so that it reads back the same",
    (value) => {
      expect(readDefaultField(defaultFieldText(value))).toBe(value);
    }
  );
});

describe("defaultFieldError", () => {
  it.each(["null", " None", "NaN", "-inf", "undefined"])("refuses %j, which no prediction accepts", (raw) => {
    expect(defaultFieldError(raw)).toMatch(/Leave the field empty/);
  });
  it.each(["", "0", "north", '"null"', "nullable"])("accepts %j", (raw) => {
    expect(defaultFieldError(raw)).toBeUndefined();
  });
});

describe("enteredText", () => {
  it("reads an input named like an object's own members as empty until it is filled in", () => {
    expect(enteredText({}, "constructor")).toBe("");
    expect(defaultFieldError(enteredText({}, "toString"))).toBeUndefined();
    expect(enteredText({ constructor: "3" } as unknown as Record<string, string>, "constructor")).toBe("3");
  });
});

describe("readDefaultFields", () => {
  it("keeps filled fields of the model's own features only", () => {
    const texts = { ...defaultFieldTexts({ hour: 3, region: "north" }), day: " ", gone: "1" };
    expect(readDefaultFields(["day", "hour", "region", "constructor"], texts)).toEqual({ hour: 3, region: "north" });
  });
});
