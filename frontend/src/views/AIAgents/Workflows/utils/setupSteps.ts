import type { Node } from "reactflow";
import type { NodeSchemas } from "@/services/workflows";
import nodeRegistry from "../registry/nodeRegistry";
import { getEmptyRequiredFields } from "./nodeValidation";
import { MCP_NODE_TYPE, mcpMissingFields } from "./mcpConnection";

export interface SetupStep {
  nodeId: string;
  nodeType: string;
  label: string;
  missingFields: string[];
  completed: boolean;
}

// Blocks without a form that still need a connection before they can run (GEN-146)
const FORMLESS_SETUP: Record<string, (data: object) => string[]> = {
  [MCP_NODE_TYPE]: mcpMissingFields,
};

// The Setup Wizard lists every block whose form has required fields, and the formless ones above.
export const buildSetupSteps = (nodes: Node[], nodeSchemas: NodeSchemas): SetupStep[] => {
  const steps: SetupStep[] = [];
  for (const node of nodes) {
    const nodeType = node.type ?? "";
    const data = (node.data ?? {}) as object;
    const schema = nodeSchemas[nodeType];
    const hasForm = !!schema && schema.some((field) => field.required);
    const formless = FORMLESS_SETUP[nodeType];
    if (!hasForm && !formless) continue;

    const missingFields = hasForm ? getEmptyRequiredFields(data, schema) : formless(data);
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
