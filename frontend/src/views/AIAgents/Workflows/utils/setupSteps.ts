import type { Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import { guardrailBlockChecks, usesJudge } from "@/helpers/guardrailChecks";
import type { NodeSchemas } from "@/services/workflows";
import nodeRegistry from "../registry/nodeRegistry";
import { findEmptyRequiredFields, shouldShowConditionalField } from "./nodeValidation";
import { FieldToSet, MCP_NODE_TYPE, mcpFieldsToSet, trimmedText } from "./mcpConnection";
import type { ConnectionLists } from "./setupConnections";
import { ReferenceField, ReferenceKind, getFilledReferences } from "./workflowReferences";

export interface SetupStep {
  nodeId: string;
  nodeType: string;
  label: string;
  missingFields: string[];
  // Filled-in connections that don't exist in this tenant
  notFound: string[];
  // Filled-in connections whose list is loading, or can't be read here
  checking: string[];
  unchecked: string[];
  // Keys of the missing and not-found fields, as in the dialog's `data-field`
  toFix: string[];
  completed: boolean;
}

const needs =
  (key: string, label: string) =>
  (data: object): FieldToSet[] =>
    trimmedText((data as Record<string, unknown>)[key]) ? [] : [{ key, label }];

// Blocks without a form that still need a connection before they can run (GEN-146)
const FORMLESS_SETUP: Record<string, (data: object) => FieldToSet[]> = {
  [MCP_NODE_TYPE]: mcpFieldsToSet,
  workflowExecutorNode: needs("workflowId", "Workflow"),
  createWorkflowScheduleNode: needs("agentId", "Workflow"),
};

// The form's label for the field, and the target's name if the block kept it
const connectionLabel = (data: object, field: ReferenceField, schema: FieldSchema[] = []): string => {
  const label = schema.find(({ name }) => name === field.key)?.label ?? field.label;
  const name = field.nameKey ? trimmedText((data as Record<string, unknown>)[field.nameKey]) : "";
  return name ? `${label} (${name})` : label;
};

// The schema doesn't say that the compacting model also needs memory on
const memoryIsOn = (data: object, schema: FieldSchema[]): boolean =>
  !!((data as Record<string, unknown>).memory ?? schema.find(({ name }) => name === "memory")?.default);

// Connections the block uses. The ones its settings leave out don't count, like the LLM provider
// of a handwritten query or the judge of a guardrail without AI checks.
const usedConnections = (node: Node, data: object, schema: FieldSchema[] = []) => {
  if (node.type === "guardrailNode" && !usesJudge(guardrailBlockChecks(data))) return [];
  return getFilledReferences(node).filter(({ field }) => {
    if (field.key === "compactingModel" && !memoryIsOn(data, schema)) return false;
    const formField = schema.find(({ name }) => name === field.key);
    return !formField || shouldShowConditionalField(formField, data);
  });
};

// The Setup Wizard lists every block whose form has required fields, the formless ones above,
// and any other block that holds a connection. A deactivated block doesn't run, so it isn't listed.
// Without `lists`, connections aren't looked up.
// `partialKinds` are lists that leave out what the user can't see, so an unknown id may still exist.
export const buildSetupSteps = (
  nodes: Node[],
  nodeSchemas: NodeSchemas,
  lists?: ConnectionLists,
  partialKinds: ReferenceKind[] = []
): SetupStep[] => {
  const steps: SetupStep[] = [];
  for (const node of nodes) {
    const nodeType = node.type ?? "";
    const data = (node.data ?? {}) as object;
    if ((data as Record<string, unknown>).deactivated) continue;
    const schema = nodeSchemas[nodeType];
    const hasForm = !!schema && schema.some((field) => field.required);
    const formless = FORMLESS_SETUP[nodeType];
    const connections = lists ? usedConnections(node, data, schema) : [];
    if (!hasForm && !formless && connections.length === 0) continue;

    const missing: FieldToSet[] = hasForm
      ? findEmptyRequiredFields(data, schema).map(({ name, label }) => ({ key: name, label }))
      : (formless?.(data) ?? []);
    const toFix = missing.map(({ key }) => key);
    const missingFields = missing.map(({ label }) => label);

    const notFound: string[] = [];
    const checking: string[] = [];
    const unchecked: string[] = [];
    for (const { field, ids } of connections) {
      const list = lists?.[field.kind];
      const label = connectionLabel(data, field, schema);
      if (list === "loading") checking.push(label);
      else if (!list) unchecked.push(label);
      else if (!ids.every((id) => list.some((target) => target.id === id))) {
        if (partialKinds.includes(field.kind)) unchecked.push(label);
        else {
          notFound.push(label);
          toFix.push(field.key);
        }
      }
    }

    steps.push({
      nodeId: node.id,
      nodeType,
      label: nodeRegistry.getNodeType(nodeType)?.label ?? nodeType.replace(/Node$/, ""),
      missingFields,
      notFound,
      checking,
      unchecked,
      toFix,
      completed: missingFields.length + notFound.length + checking.length === 0,
    });
  }
  return steps;
};
