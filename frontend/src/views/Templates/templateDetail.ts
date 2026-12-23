import type { Edge, Node, XYPosition } from "reactflow";
import { isAxiosError } from "axios";
import type { Template, TemplateGraph, TemplateListItem } from "@/interfaces/template.interface";
import { DEFAULT_NODE_STYLE, type WorkflowNodeStyle } from "@/interfaces/workflow.interface";
import type { NodeSchemas } from "@/services/workflows";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import type { NodeHandler } from "@/views/AIAgents/Workflows/types/nodes";
import { computeLayeredLayout } from "@/views/AIAgents/Workflows/utils/executionLayout";
import { withoutLoopBackEdges } from "@/views/AIAgents/Workflows/utils/loopGraph";
import { flattenGroups } from "@/views/AIAgents/Workflows/utils/nodeGroups";
import { buildSetupSteps } from "@/views/AIAgents/Workflows/utils/setupSteps";

export const templatePath = (id: string): string => `/templates/${id}`;

export const setupPath = (agentId: string): string => `/ai-agents/workflow/${agentId}?setup=true`;

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// Other paths under the API's /templates (such as /review) are not templates.
export const isTemplateId = (id: string | undefined): id is string => !!id && UUID_PATTERN.test(id);

export const isTemplate = (value: unknown): value is Template =>
  !!value &&
  typeof value === "object" &&
  !Array.isArray(value) &&
  typeof (value as Template).id === "string" &&
  typeof (value as Template).graph === "object";

// The API answers 404 for a template the caller can't see. A 403 arrives as an empty result.
export const isNotFound = (error: unknown): boolean =>
  isAxiosError(error) && error.response?.status === 404;

export type TemplateOrigin = "official" | "community" | "mine";

export const templateOrigin = (
  template: Pick<TemplateListItem, "is_official" | "is_global">
): TemplateOrigin => (template.is_official ? "official" : template.is_global ? "community" : "mine");

export const ORIGIN_COPY: Record<TemplateOrigin, { label: string; note: string }> = {
  official: { label: "Official", note: "Comes with GenAssist." },
  community: { label: "Community", note: "Published to the library and approved by a reviewer." },
  mine: { label: "My template", note: "Saved from one of your agents." },
};

export const installsLabel = (count: number): string =>
  count > 0 ? `${count} install${count === 1 ? "" : "s"}` : "No installs yet";

export const typeLabel = (type: string | undefined): string =>
  (type && nodeRegistry.getNodeType(type)?.label) || (type ?? "").replace(/Node$/, "") || "Block";

export const blockName = (node: Node): string => {
  const name = (node.data as { name?: unknown } | undefined)?.name;
  return typeof name === "string" && name.trim() ? name : typeLabel(node.type);
};

const isNode = (value: unknown): value is Node =>
  !!value && typeof value === "object" && typeof (value as Node).id === "string";

const isEdge = (value: unknown): value is Edge =>
  !!value &&
  typeof value === "object" &&
  typeof (value as Edge).source === "string" &&
  typeof (value as Edge).target === "string";

const SIDES = new Set(["left", "right", "top", "bottom"]);

const canBeDrawn = (handler: Partial<NodeHandler> | null): boolean =>
  typeof handler?.id === "string" && /^(source|target)$/.test(handler.type ?? "") && SIDES.has(handler.position ?? "");

// A block saved without settings gets empty ones, so building its exits can't throw.
// Without its broken handles, the block gets its type's own.
const withData = (node: Node): Node => {
  const data = node.data && typeof node.data === "object" ? node.data : {};
  return { ...node, data: { ...data, handlers: Array.isArray(data.handlers) ? data.handlers.filter(canBeDrawn) : [] } };
};

// React Flow reads handle ids as text. Anything else counts as no handle named.
const handleId = (id: unknown): string | undefined =>
  typeof id === "string" || typeof id === "number" ? String(id) : undefined;

// React Flow leaves out a connection to a handle the block doesn't have, but the engine still uses it.
// So each block gets the handles its connections are missing.
const withHandles = (node: Node, edges: Edge[]): Node => {
  const handlers: NodeHandler[] = [...node.data.handlers];
  const addMissing = (type: NodeHandler["type"], id: string | null | undefined) => {
    const own = handlers.filter((handler) => handler.type === type);
    // Like React Flow: a lone handle takes any connection, and the first one takes a connection that names none.
    if (own.length === 1 || own.some((handler) => !id || handler.id === id)) return;
    handlers.push({ id: id || type, type, position: type === "source" ? "right" : "left", compatibility: "any" });
  };
  for (const edge of edges) {
    if (edge.source === node.id) addMissing("source", edge.sourceHandle);
    if (edge.target === node.id) addMissing("target", edge.targetHandle);
  }
  return { ...node, data: { ...node.data, handlers } };
};

// Groups are only a frame on the builder canvas, so the design shows the blocks inside them.
export const designGraph = (graph: TemplateGraph | null | undefined): { nodes: Node[]; edges: Edge[] } => {
  const rawNodes = Array.isArray(graph?.nodes) ? graph.nodes.filter(isNode).map(withData) : [];
  const nodes = flattenGroups(rawNodes).map((node) => nodeRegistry.hydrateNode(node));
  const ids = new Set(nodes.map((node) => node.id));
  const rawEdges = Array.isArray(graph?.edges) ? graph.edges.filter(isEdge) : [];
  const edges = rawEdges
    .filter((edge) => ids.has(edge.source) && ids.has(edge.target))
    .map((edge) => ({ ...edge, sourceHandle: handleId(edge.sourceHandle), targetHandle: handleId(edge.targetHandle) }));
  return { nodes: nodes.map((node) => withHandles(node, edges)), edges };
};

// The style the template was saved in. Its positions are spaced for that style's block size.
export const designNodeStyle = (graph: TemplateGraph | null | undefined): WorkflowNodeStyle => {
  const style = (graph?.settings as { nodeStyle?: unknown } | null | undefined)?.nodeStyle;
  return style === "compact" || style === "detailed" ? style : DEFAULT_NODE_STYLE;
};

const hasPosition = (node: Node): boolean =>
  Number.isFinite(node.position?.x) && Number.isFinite(node.position?.y);

// Builder blocks are 400px wide, and their settings rows make them tall.
const BLOCK_SIZE = { nodeW: 400, nodeH: 240 };

// Blocks sit where the builder left them. A graph saved without places is laid out in layers.
export const canvasPositions = (nodes: Node[], edges: Edge[]): Record<string, XYPosition> => {
  if (nodes.every(hasPosition)) return Object.fromEntries(nodes.map((node) => [node.id, node.position]));
  return computeLayeredLayout(
    nodes.map((node) => node.id),
    withoutLoopBackEdges(edges).map((edge) => ({ source: edge.source, target: edge.target })),
    BLOCK_SIZE
  );
};

export interface ConnectionNeed {
  nodeId: string;
  type: string;
  typeLabel: string;
  block: string;
  fields: string[];
}

// The same fields the Setup Wizard asks for once the template is installed, so only ones left empty.
export const connectionsToMake = (nodes: Node[], schemas: NodeSchemas): ConnectionNeed[] => {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return buildSetupSteps(nodes, schemas)
    .filter((step) => !step.completed)
    .map((step) => ({
      nodeId: step.nodeId,
      type: step.nodeType,
      typeLabel: step.label,
      block: blockName(byId.get(step.nodeId) as Node),
      fields: step.missingFields,
    }));
};

// A setup card has room for this many fields. Past that, its last line counts the rest.
export const CARD_FIELDS = 3;

export const cardFields = (fields: string[]): { shown: string[]; more: number } =>
  fields.length <= CARD_FIELDS
    ? { shown: fields, more: 0 }
    : { shown: fields.slice(0, CARD_FIELDS - 1), more: fields.length - CARD_FIELDS + 1 };

export const moreLabel = (count: number): string => `+${count} more`;

// Blocks with the most to set up come first. Ties keep the workflow's order.
export const byMostFields = (needs: ConnectionNeed[]): ConnectionNeed[] =>
  [...needs].sort((a, b) => b.fields.length - a.fields.length);

export const AGENT_NAME_MAX = 100;

export const defaultAgentName = (title: string): string => title.trim().slice(0, AGENT_NAME_MAX);

export const agentNameError = (name: string): string | null => {
  const trimmed = name.trim();
  if (!trimmed) return "Enter a name for the agent.";
  if (trimmed.length > AGENT_NAME_MAX) return `Use ${AGENT_NAME_MAX} characters or fewer.`;
  return null;
};

export const installedMessage = (agentName: string): string =>
  `"${agentName}" added as an inactive draft. Review it, then activate or delete it.`;
