/**
 * GEN-85: Promote and Roll back on a model's versions.
 */
import { describe, it, expect } from "vitest";
import {
  isInputsDiffer,
  versionAction,
  versionActionDone,
  versionActionLabel,
} from "@/views/MLModels/helpers/versionActions";

describe("versionAction", () => {
  it("offers Promote on a candidate, Roll back on a version that was Active and nothing on the Active one", () => {
    expect(versionAction({ stage: "candidate" })).toBe("promote");
    expect(versionAction({ stage: "retired", has_been_active: true })).toBe("roll_back");
    expect(versionAction({ stage: "active", has_been_active: true })).toBeNull();
  });

  it("offers Promote, not Roll back, on a candidate retired without ever going live", () => {
    expect(versionAction({ stage: "retired", has_been_active: false })).toBe("promote");
    expect(versionAction({ stage: "retired" })).toBe("promote");
  });

  it("labels each action", () => {
    expect(versionActionLabel("promote")).toBe("Promote");
    expect(versionActionLabel("roll_back")).toBe("Roll back");
  });

  it("says which version is Active afterwards", () => {
    expect(versionActionDone("promote", 3)).toBe("v3 is now Active.");
    expect(versionActionDone("roll_back", 1)).toBe("Rolled back: v1 is Active again.");
  });
});

describe("isInputsDiffer", () => {
  it("is true only for the inputs-differ refusal", () => {
    const differ = { response: { status: 409, data: { error_key: "ML_MODEL_VERSION_INPUTS_DIFFER" } } };
    const notPromotable = { response: { status: 409, data: { error_key: "ML_MODEL_VERSION_NOT_PROMOTABLE" } } };
    expect(isInputsDiffer(differ)).toBe(true);
    expect(isInputsDiffer(notPromotable)).toBe(false);
    expect(isInputsDiffer(new Error("network"))).toBe(false);
    expect(isInputsDiffer(null)).toBe(false);
  });
});
