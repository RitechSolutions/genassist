import type { Edge, Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import type { Template } from "@/interfaces/template.interface";
import type { NodeSchemas } from "@/services/workflows";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import { DEFAULT_GROUP_NAME, isGroupNode } from "@/views/AIAgents/Workflows/utils/nodeGroups";
import { blockName, canvasPositions, connectionsToMake, typeLabel } from "./templateDetail";

export const reviewPath = (id: string): string => `/templates/${id}/review`;

export const TEMPLATE_TABS = ["all", "official", "community", "mine", "review"] as const;

export type TemplatesTab = (typeof TEMPLATE_TABS)[number];

export const REVIEW_QUEUE_PATH = "/templates?tab=review";

// The gallery keeps its tab in the address, so the review page can send the reviewer back to the queue.
export const templatesTab = (param: string | null, canApprove: boolean): TemplatesTab => {
  const tab = TEMPLATE_TABS.find((name) => name === param) ?? "all";
  return tab === "review" && !canApprove ? "all" : tab;
};

export interface ReviewText {
  label: string;
  value: string;
}

export interface ReviewBlock {
  nodeId: string;
  type: string;
  typeLabel: string;
  block: string;
  // The author named the block, so its name travels as written too.
  named: boolean;
  texts: ReviewText[];
  // Empty required fields: cleared connections, and anything else each tenant fills in after use.
  setup: string[];
}

export interface ReviewItems {
  agent: ReviewText[];
  sample: ReviewText[];
  groups: ReviewText[];
  blocks: ReviewBlock[];
}

type Path = (string | number)[];

// The builder writes these itself, so nobody typed them.
const BUILDER_KEYS = new Set(["handlers", "aiChange"]);

// How the builder writes the ids of a block's list entries. Any other id was typed, as in Zendesk's custom fields.
const BUILDER_IDS = new Map([
  ["switchNode", /^case_\d+$/],
  ["trainModelNode", /^feature_\d+$/],
  ["preprocessingNode", /^step_\d+_[a-z0-9]+$/],
]);

// Settings keyed by names the author chose. The names are listed as typed, even with nothing set.
const NAMED_KEYS: Record<string, string> = {
  inputSchema: "Input fields",
  outputSchema: "Output fields",
  parameters: "Parameter names",
  inputParameters: "Input parameter names",
  inferenceInputs: "Inference input names",
  modelParameters: "Model parameter names",
};

// The kind of a field in an input schema or form, picked from a fixed list.
const FIELD_KINDS = new Set(["string", "number", "boolean", "object", "array", "any", "text", "textarea", "select", "date"]);

const AGENT_LABELS: Record<string, string> = {
  name: "Agent name",
  description: "Agent description",
  welcome_title: "Welcome title",
  welcome_message: "Welcome message",
  possible_queries: "Suggested questions",
  greeting_prompt: "Greeting prompt",
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === "object" && !Array.isArray(value);

const words = (key: string): string => {
  const spaced = key.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[_.-]+/g, " ").trim().toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
};

export const pathLabel = (path: Path): string =>
  path.map((part) => (typeof part === "number" ? String(part + 1) : words(part))).join(" › ");

const sameList = (value: unknown[], stock: unknown): boolean =>
  Array.isArray(stock) && stock.length === value.length && stock.every((item, index) => item === value[index]);

interface Walk {
  // The form field at this path, for its label and kind.
  fieldAt: (path: Path) => FieldSchema | undefined;
  labelFor: (path: Path) => string;
  // The value a new block starts with, so text nobody changed isn't listed.
  stockAt: (path: Path) => unknown;
  builderId?: RegExp;
  out: ReviewText[];
}

// Picked from a list, counted or switched on, not typed. Text saved in a number or switch field still counts.
const pickedValue = (field: FieldSchema | undefined, value: unknown): boolean => {
  const text = typeof value === "string" ? value.trim() : undefined;
  if (field?.type === "select") return true;
  if (field?.type === "number") return typeof value === "number" || (!!text && Number.isFinite(Number(text)));
  if (field?.type === "boolean") return typeof value === "boolean" || text === "true" || text === "false";
  return false;
};

const collect = (value: unknown, path: Path, walk: Walk): void => {
  const field = walk.fieldAt(path);
  if (pickedValue(field, value)) return;
  // Text in a number or switch field: that form label describes something else.
  const formLabel = field?.type === "number" || field?.type === "boolean" ? undefined : field?.label;
  const label = () => formLabel ?? walk.labelFor(path);

  if (typeof value === "string") {
    const key = path[path.length - 1];
    if (!value.trim() || value === walk.stockAt(path)) return;
    if (key === "type" && path.length > 1 && FIELD_KINDS.has(value)) return;
    walk.out.push({ label: label(), value });
    return;
  }

  if (typeof value === "number") {
    if (Number.isFinite(value) && value !== walk.stockAt(path)) walk.out.push({ label: label(), value: String(value) });
    return;
  }

  if (Array.isArray(value)) {
    if (value.length > 0 && value.every((item) => typeof item === "string" || typeof item === "number")) {
      const items = value.map(String).filter((item) => item.trim());
      if (items.length > 0 && !sameList(value, walk.stockAt(path))) walk.out.push({ label: label(), value: items.join("\n") });
      return;
    }
    value.forEach((item, index) => collect(item, [...path, index], walk));
    return;
  }

  if (isRecord(value)) {
    for (const [key, item] of Object.entries(value)) {
      if (key === "id" && walk.builderId?.test(String(item))) continue;
      collect(item, [...path, key], walk);
    }
  }
};

const stockValue = (stock: unknown, path: Path): unknown =>
  path.reduce<unknown>((value, part) => {
    if (Array.isArray(value) && typeof part === "number") return value[part];
    if (isRecord(value) && typeof part === "string") return value[part];
    return undefined;
  }, stock);

// A form names nested settings with dots, such as searchCriteria.from.
const formField = (fields: FieldSchema[]) => {
  const byName = new Map(fields.map((field) => [field.name, field]));
  return (path: Path): FieldSchema | undefined =>
    path.every((part) => typeof part === "string") ? byName.get(path.join(".")) : undefined;
};

// Saved settings come back in the database's key order, not the form's.
const inFormOrder = (data: Record<string, unknown>, fields: FieldSchema[]): [string, unknown][] => {
  const place = (key: string) => {
    const index = fields.findIndex((field) => field.name === key || field.name.startsWith(`${key}.`));
    return index === -1 ? fields.length : index;
  };
  return Object.entries(data).sort(([a], [b]) => place(a) - place(b));
};

export const blockTexts = (node: Node, schemas: NodeSchemas | undefined): ReviewText[] => {
  const data = isRecord(node.data) ? node.data : {};
  const fields = schemas?.[node.type ?? ""] ?? [];
  const definition = node.type ? nodeRegistry.getNodeType(node.type) : undefined;
  // Blocks can also carry their type's label, as the builder adds it.
  const stock = { label: definition?.label, ...definition?.defaultData };
  const walk: Walk = {
    fieldAt: formField(fields),
    labelFor: pathLabel,
    stockAt: (path) => stockValue(stock, path),
    builderId: BUILDER_IDS.get(node.type ?? ""),
    out: [],
  };
  for (const [key, value] of inFormOrder(data, fields)) {
    // The name titles the block's section.
    if (key === "name" || BUILDER_KEYS.has(key)) continue;
    const stockNames = stockValue(stock, [key]);
    if (key in NAMED_KEYS && isRecord(value)) {
      const added = Object.keys(value).filter((name) => name.trim() && (!isRecord(stockNames) || !(name in stockNames)));
      if (added.length > 0) walk.out.push({ label: NAMED_KEYS[key], value: added.join("\n") });
    }
    collect(value, [key], walk);
  }
  return walk.out;
};

// Settings the new agent gets as written. The title and description already head the page.
export const agentTexts = (template: Pick<Template, "title" | "description" | "agent_config">): ReviewText[] => {
  const shown = new Set([template.title, template.description ?? ""].map((text) => text.trim()).filter(Boolean));
  const walk: Walk = {
    fieldAt: () => undefined,
    labelFor: (path) => AGENT_LABELS[String(path[0])] ?? pathLabel(path),
    stockAt: () => undefined,
    out: [],
  };
  for (const [key, value] of Object.entries(template.agent_config ?? {})) {
    if (typeof value === "string" && shown.has(value.trim())) continue;
    collect(value, [key], walk);
  }
  return walk.out;
};

// The sample run input the author saved, keyed by input field.
export const sampleTexts = (testInput: unknown): ReviewText[] => {
  const walk: Walk = { fieldAt: () => undefined, labelFor: pathLabel, stockAt: () => undefined, out: [] };
  if (isRecord(testInput)) {
    for (const [key, value] of Object.entries(testInput)) collect(value, [key], walk);
  }
  return walk.out;
};

// Group names travel with the design, though the canvas shows no groups.
export const groupTexts = (rawNodes: unknown): ReviewText[] =>
  (Array.isArray(rawNodes) ? rawNodes : [])
    .filter((node) => isRecord(node) && isGroupNode(node as Node) && isRecord(node.data))
    .map((node) => node.data.name)
    .filter((name): name is string => typeof name === "string" && !!name.trim() && name.trim() !== DEFAULT_GROUP_NAME)
    .map((name) => ({ label: "Group name", value: name }));

// A name the author gave the block, rather than its type's.
const renamed = (node: Node): boolean => {
  const definition = node.type ? nodeRegistry.getNodeType(node.type) : undefined;
  const name = isRecord(node.data) && typeof node.data.name === "string" ? node.data.name.trim() : "";
  const stock = (definition?.defaultData as { name?: unknown } | undefined)?.name;
  return !!name && name !== stock && name !== definition?.label;
};

const readingOrder = (nodes: Node[], edges: Edge[]): Node[] => {
  const positions = canvasPositions(nodes, edges);
  const at = (node: Node) => positions[node.id] ?? { x: 0, y: 0 };
  return [...nodes].sort((a, b) => at(a).x - at(b).x || at(a).y - at(b).y);
};

// Everything the template carries as written, block by block in the canvas's left-to-right order.
export const readBeforeApproving = (
  template: Pick<Template, "title" | "description" | "agent_config" | "graph">,
  nodes: Node[],
  edges: Edge[],
  schemas: NodeSchemas | undefined
): ReviewItems => {
  const setup = new Map(
    (schemas ? connectionsToMake(nodes, schemas) : []).map((need) => [need.nodeId, need.fields])
  );
  const blocks = readingOrder(nodes, edges)
    .map((node) => ({
      nodeId: node.id,
      type: node.type ?? "",
      typeLabel: typeLabel(node.type),
      block: blockName(node),
      named: renamed(node),
      texts: blockTexts(node, schemas),
      setup: setup.get(node.id) ?? [],
    }))
    .filter((block) => block.named || block.texts.length > 0 || block.setup.length > 0);
  return {
    agent: agentTexts(template),
    sample: sampleTexts(template.graph?.testInput),
    groups: groupTexts(template.graph?.nodes),
    blocks,
  };
};

export const textCount = (items: ReviewItems): number =>
  items.agent.length +
  items.sample.length +
  items.groups.length +
  items.blocks.reduce((sum, block) => sum + (block.named ? 1 : 0) + block.texts.length, 0);

export const textCountLabel = (count: number): string =>
  count === 0 ? "No text to read" : `${count} text${count === 1 ? "" : "s"} to read`;
