import { describe, it, expect } from "vitest";
import type { MLModel } from "@/interfaces/ml-model.interface";
import {
  FOLLOW_ACTIVE,
  canPin,
  cardVersionText,
  clearPinnedVersion,
  followActiveLabel,
  mappedInputs,
  mappedInputsText,
  modelForVersion,
  versionOptionLabel,
} from "@/views/AIAgents/Workflows/nodeDialogs/mlModelInferenceVersion";

const v = (id: string, version_number: number, stage: "active" | "candidate" | "retired") => ({
  id,
  version_number,
  stage,
});

const versions = [v("v3", 3, "candidate"), v("v2", 2, "active"), v("v1", 1, "retired")];

describe("version picker", () => {
  it("names each version with its stage", () => {
    expect(versionOptionLabel({ ...v("a", 2, "active") })).toBe("v2 · Active");
    expect(versionOptionLabel({ ...v("a", 1, "retired"), has_been_active: true })).toBe("v1 · Retired");
  });

  it("only offers versions that are or have been Active", () => {
    expect(canPin(v("a", 2, "active"))).toBe(true);
    expect(canPin({ ...v("a", 1, "retired"), has_been_active: true })).toBe(true);
    expect(canPin(v("a", 3, "candidate"))).toBe(false);
    expect(canPin({ ...v("a", 4, "retired"), has_been_active: false })).toBe(false);
    expect(versionOptionLabel(v("a", 3, "candidate"))).toBe("v3 · Candidate · promote it first");
  });

  it("says which version following the Active version means now", () => {
    expect(followActiveLabel(versions)).toBe("Follow the Active version (v2)");
    expect(followActiveLabel(undefined)).toBe("Follow the Active version");
  });

  it("uses a value that can't be a version id for following", () => {
    expect(versions.map((x) => x.id)).not.toContain(FOLLOW_ACTIVE);
  });
});

describe("modelForVersion", () => {
  const model = {
    id: "m",
    name: "Churn",
    features: ["a", "b"],
    inference_params: { featureDefaults: { a: 1 } },
  } as unknown as MLModel;

  it("keeps the model's inputs when the node follows the Active version", () => {
    expect(modelForVersion(model, undefined)).toBe(model);
  });

  it("takes a pinned version's inputs and inference settings", () => {
    const result = modelForVersion(model, {
      features: ["a", "c"],
      inference_params: { ratioBaselineColumn: "c" },
    });
    expect(result?.features).toEqual(["a", "c"]);
    expect(result?.inference_params).toEqual({ ratioBaselineColumn: "c" });
    expect(result?.name).toBe("Churn");
  });

  it("leaves no settings when the pinned version has none", () => {
    const result = modelForVersion(model, { features: ["a"], inference_params: null });
    expect(result?.inference_params).toBeUndefined();
  });
});

describe("cardVersionText", () => {
  it("names the Active version for a node that follows it", () => {
    expect(cardVersionText(undefined, undefined, versions)).toBe("Active (v2)");
    expect(cardVersionText(undefined, undefined, undefined)).toBe("Active version");
  });

  it("names a pinned version, with its stage when that matters", () => {
    expect(cardVersionText("v3", 3, versions)).toBe("v3, pinned");
    expect(cardVersionText("v2", 2, versions)).toBe("v2, pinned · Active now");
    expect(cardVersionText("v1", 1, versions)).toBe("v1, pinned · retired");
  });

  it("uses the saved number until the versions are loaded", () => {
    expect(cardVersionText("v3", 3, undefined)).toBe("v3, pinned");
  });

  it("says when a pinned version no longer exists", () => {
    expect(cardVersionText("gone", 4, versions)).toBe("v4, pinned · not found");
  });
});

describe("mapped inputs", () => {
  it("keeps only inputs with a value", () => {
    expect(mappedInputs({ a: "{{x.a}}", b: "", c: "  ", d: "3" })).toEqual({ a: "{{x.a}}", d: "3" });
  });

  it("summarises how the inputs are mapped for the card", () => {
    expect(mappedInputsText({ hour: "{{start.hour}}", day: " 3 ", wind: "" })).toBe(
      "2 of 3 mapped · hour ← {{start.hour}}, day ← 3"
    );
    expect(mappedInputsText({ hour: "" })).toBe("0 of 1 mapped");
    expect(mappedInputsText({})).toBe("");
    expect(mappedInputsText(undefined)).toBe("");
  });
});

describe("clearPinnedVersion", () => {
  it("removes the pin and keeps everything else", () => {
    const data: Record<string, unknown> = { modelId: "m", modelVersionId: "v", modelVersionNumber: 2 };
    clearPinnedVersion(data);
    expect(data).toEqual({ modelId: "m" });
  });
});
