import type { Node } from "reactflow";
import type { NodeSchemas } from "@/services/workflows";
import nodeRegistry from "../registry/nodeRegistry";
import { getEmptyRequiredFields } from "./nodeValidation";

export interface SetupStep {
  nodeId: string;
  nodeType: string;
  label: string;
  missingFields: string[];
  completed: boolean;
}

// The Setup Wizard lists every block whose form has required fields.
export const buildSetupSteps = (nodes: Node[], nodeSchemas: NodeSchemas): SetupStep[] => {
  const steps: SetupStep[] = [];
  for (const node of nodes) {
    const nodeType = node.type ?? "";
    const schema = nodeSchemas[nodeType];
    if (!schema || !schema.some((field) => field.required)) continue;

    const missingFields = getEmptyRequiredFields((node.data ?? {}) as object, schema);
    steps.push({
      nodeId: node.id,
      nodeType,
      label: nodeRegistry.getNodeType(nodeType)?.label ?? nodeType.replace(/Node$/, ""),
      missingFields,
      completed: missingFields.length === 0,
    });
  }
  return steps;
};
