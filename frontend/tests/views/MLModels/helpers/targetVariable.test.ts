import { describe, expect, it } from "vitest";
import { targetToSave } from "@/views/MLModels/helpers/targetVariable";

describe("targetToSave", () => {
  it("sends a name the file or the model has as it is, and trims a typed one", () => {
    expect(targetToSave("shown", " price ")).toBe(" price ");
    expect(targetToSave(" price ", null, " price ")).toBe(" price ");
    expect(targetToSave(" cost ", undefined, " price ")).toBe("cost");
    expect(targetToSave(" cost ")).toBe("cost");
  });
});
