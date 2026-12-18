import { describe, it, expect } from "vitest";
import type { NodeExecutionResult } from "@/views/AIAgents/Workflows/context/WorkflowExecutionContext";
import { previousTestValue, testInputToKeep } from "@/views/AIAgents/Workflows/utils/testInputMemory";

const TOPIC_FIELD = "direct_input.parameters.topic";

const lastTest = (fields: Partial<NodeExecutionResult>): NodeExecutionResult => ({
  status: "success",
  output: {},
  timestamp: 1,
  nodeType: "toolBuilderNode",
  nodeName: "Order lookup",
  ...fields,
});

describe("testInputToKeep", () => {
  it("keeps a copy of what was typed for a Tool Builder", () => {
    const typedValues = { [TOPIC_FIELD]: "billing" };

    const kept = testInputToKeep("toolBuilderNode", typedValues);

    expect(kept).toEqual(typedValues);
    expect(kept).not.toBe(typedValues);
  });

  it("keeps nothing for any other step", () => {
    expect(testInputToKeep("templateNode", { message: "hi" })).toBeUndefined();
  });
});

describe("previousTestValue", () => {
  it("returns what was typed in the last test", () => {
    const test = lastTest({ testInput: { [TOPIC_FIELD]: "billing" } });

    expect(previousTestValue(test, TOPIC_FIELD)).toBe("billing");
  });

  it("returns a field that was left empty as empty, not the value in the output", () => {
    const test = lastTest({
      testInput: { [TOPIC_FIELD]: "" },
      output: { [`session.${TOPIC_FIELD}`]: "refunds" },
    });

    expect(previousTestValue(test, TOPIC_FIELD)).toBe("");
  });

  it("reads the value from an output stored before typed values were kept", () => {
    const test = lastTest({ output: { [`session.${TOPIC_FIELD}`]: "refunds" } });

    expect(previousTestValue(test, TOPIC_FIELD)).toBe("refunds");
  });

  it("returns an empty value when the last test kept nothing for the field", () => {
    expect(previousTestValue(lastTest({ output: { topic: "billing" } }), TOPIC_FIELD)).toBe("");
  });

  it("returns an empty value when the step was never tested or its output is text", () => {
    const textOutput = lastTest({ output: "done" as unknown as Record<string, unknown> });

    expect(previousTestValue(undefined, TOPIC_FIELD)).toBe("");
    expect(previousTestValue(null, TOPIC_FIELD)).toBe("");
    expect(previousTestValue(textOutput, TOPIC_FIELD)).toBe("");
  });
});
