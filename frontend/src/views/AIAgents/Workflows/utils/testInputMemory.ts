import type { NodeExecutionResult } from "../context/WorkflowExecutionContext";

const TOOL_BUILDER_NODE = "toolBuilderNode";

/** The typed values a Tool Builder's Test dialog keeps with its test output; other steps keep none. */
export const testInputToKeep = (
  nodeType: string,
  typedValues: Record<string, string>
): Record<string, string> | undefined =>
  nodeType === TOOL_BUILDER_NODE ? { ...typedValues } : undefined;

/** What a field held in the step's last test, or "" when nothing was kept. */
export const previousTestValue = (
  lastTest: NodeExecutionResult | null | undefined,
  fieldId: string
): string => {
  const typedValue = lastTest?.testInput?.[fieldId];
  if (typedValue !== undefined) return typedValue;

  const output = lastTest?.output;
  const isObjectOutput = typeof output === "object" && output !== null;
  if (!isObjectOutput) return "";

  const valueInOutput = (output as Record<string, unknown>)[`session.${fieldId}`];
  return valueInOutput !== undefined ? String(valueInOutput) : "";
};
