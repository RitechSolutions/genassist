import { describe, expect, it } from "vitest";
import { AxiosError, AxiosResponse } from "axios";
import type { Edge, Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import { DEFAULT_NODE_STYLE } from "@/interfaces/workflow.interface";
import { buildSwitchHandlers } from "@/views/AIAgents/Workflows/nodeTypes/router/switchCases";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import type { NodeData, NodeTypeDefinition, SwitchNodeData } from "@/views/AIAgents/Workflows/types/nodes";
import { buildSetupSteps } from "@/views/AIAgents/Workflows/utils/setupSteps";
import {
  AGENT_NAME_MAX,
  agentNameError,
  blockName,
  byMostFields,
  CARD_FIELDS,
  canvasPositions,
  cardFields,
  connectionsToMake,
  defaultAgentName,
  designGraph,
  designNodeStyle,
  installedMessage,
  installsLabel,
  isNotFound,
  isTemplate,
  isTemplateId,
  moreLabel,
  ORIGIN_COPY,
  setupPath,
  templateOrigin,
  templatePath,
} from "@/views/Templates/templateDetail";

const ID = "3f2b9c1e-8a4d-4e6f-9b2a-1c3d5e7f9a0b";

const field = (over: Partial<FieldSchema>): FieldSchema =>
  ({ name: "n", label: "Name", type: "text", required: false, ...over }) as FieldSchema;

const node = (id: string, type: string, data: Record<string, unknown> = {}, extra: Partial<Node> = {}): Node =>
  ({ id, type, position: { x: 0, y: 0 }, data, ...extra }) as Node;

const httpError = (status: number) =>
  new AxiosError("Request failed", "ERR_BAD_REQUEST", undefined, undefined, { status } as AxiosResponse);

const agentSchema = [
  field({ name: "name", label: "Node Name" }),
  field({ name: "providerId", label: "LLM Provider", type: "select", required: true }),
  field({ name: "systemPrompt", label: "System Prompt", required: true }),
  field({
    name: "type",
    label: "Agent Type",
    type: "select",
    required: true,
    options: [{ value: "ToolSelection", label: "Tool Selection" }],
  }),
  field({ name: "memory", label: "Enable Memory", type: "boolean" }),
  field({ name: "maxIterations", label: "Max Iterations", type: "number" }),
];

const slackSchema = [
  field({ name: "app_settings_id", label: "Configuration Vars", type: "select", required: true }),
  field({ name: "channel", label: "Channel ID", required: true }),
];

const routerSchema = [
  field({ name: "smartModeEnabled", label: "Smart Mode", type: "boolean" }),
  field({
    name: "compare_value",
    label: "Compare Value",
    required: true,
    conditional: { field: "smartModeEnabled", value: false },
  }),
];

const schemas = { agentNode: agentSchema, slackMessageNode: slackSchema, routerNode: routerSchema };

describe("paths", () => {
  it("opens a template at /templates/{id} and a new agent with the Setup Wizard", () => {
    expect(templatePath(ID)).toBe(`/templates/${ID}`);
    expect(setupPath("agent-1")).toBe("/ai-agents/workflow/agent-1?setup=true");
  });
});

describe("not-found state", () => {
  it("accepts only template ids, so /templates/review never asks for the review queue", () => {
    expect(isTemplateId(ID)).toBe(true);
    expect(isTemplateId(ID.toUpperCase())).toBe(true);
    for (const id of [undefined, "", "review", "abc", `${ID}x`]) {
      expect(isTemplateId(id)).toBe(false);
    }
  });

  it("treats a 404 as not found and other failures as errors", () => {
    expect(isNotFound(httpError(404))).toBe(true);
    expect(isNotFound(httpError(500))).toBe(false);
    expect(isNotFound(new Error("Network Error"))).toBe(false);
  });

  it("treats an empty or unexpected answer as no template", () => {
    // A 403 reaches the page as null.
    expect(isTemplate(null)).toBe(false);
    expect(isTemplate([{ id: ID, graph: {} }])).toBe(false);
    expect(isTemplate({ id: ID })).toBe(false);
    expect(isTemplate({ id: ID, graph: { nodes: [], edges: [] } })).toBe(true);
  });
});

describe("where the template comes from", () => {
  it("tells official, community and the user's own templates apart", () => {
    expect(templateOrigin({ is_official: true, is_global: false })).toBe("official");
    expect(templateOrigin({ is_official: false, is_global: true })).toBe("community");
    expect(templateOrigin({ is_official: false, is_global: false })).toBe("mine");
    expect(ORIGIN_COPY.mine.label).toBe("My template");
  });

  it("counts installs", () => {
    expect(installsLabel(0)).toBe("No installs yet");
    expect(installsLabel(1)).toBe("1 install");
    expect(installsLabel(12)).toBe("12 installs");
  });
});

describe("designGraph", () => {
  it("draws the blocks inside a group where they sit on the canvas, without the group", () => {
    const graph = {
      nodes: [
        node("group-1", "groupNode", { name: "Intake" }, { position: { x: 100, y: 50 } }),
        node("a", "chatInputNode", {}, { parentId: "group-1", position: { x: 10, y: 20 } } as Partial<Node>),
        node("b", "agentNode"),
      ],
      edges: [
        { id: "e1", source: "a", target: "b" },
        { id: "e2", source: "b", target: "gone" },
      ],
    };

    const design = designGraph(graph);

    expect(design.nodes.map((n) => n.id)).toEqual(["a", "b"]);
    expect(design.nodes[0].position).toEqual({ x: 110, y: 70 });
    expect(design.edges.map((e) => e.id)).toEqual(["e1"]);
  });

  it("copes with a missing graph or broken entries", () => {
    expect(designGraph(undefined)).toEqual({ nodes: [], edges: [] });
    expect(designGraph({ nodes: [null, "x", node("a", "agentNode")], edges: [{ id: "e" }] })).toEqual({
      nodes: [expect.objectContaining({ id: "a" })],
      edges: [],
    });
  });

  it("shows a block saved without settings", () => {
    // Registered like the router, which builds its exits from its settings.
    nodeRegistry.register({
      type: "bareRouterNode",
      label: "Router",
      category: "routing",
      defaultData: { name: "Router", handlers: [] },
      getHandlers: (data: SwitchNodeData) => buildSwitchHandlers(data.cases ?? []),
    } as unknown as NodeTypeDefinition<NodeData>);
    const bare = { id: "r", type: "bareRouterNode", position: { x: 0, y: 0 } } as Node;

    const [router] = designGraph({ nodes: [bare], edges: [] }).nodes;

    expect(router.data).toEqual({ handlers: buildSwitchHandlers([]) });
  });

  it("gives a block the handles its connections are missing, so each connection is drawn", () => {
    const entry = (id: string) => ({ id, type: "target", position: "left", compatibility: "any" });
    const exit = (id: string) => ({ id, type: "source", position: "right", compatibility: "any" });
    const own = {
      oneExitNode: [exit("output")],
      twoEntriesNode: [entry("input"), entry("input_tools"), exit("output")],
      lastNode: [entry("input")],
    };
    for (const [type, handlers] of Object.entries(own)) {
      nodeRegistry.register({ type, label: type, defaultData: { handlers } } as unknown as NodeTypeDefinition<NodeData>);
    }
    const graph = {
      nodes: [
        // Neither saved handle can be drawn, so the block gets its type's own.
        node("tool", "oneExitNode", { handlers: [{ ...exit("output"), position: "nowhere" }, { id: "x" }, null] }),
        node("agent", "twoEntriesNode"),
        node("end", "lastNode"),
        node("after", "lastNode", { handlers: [{ ...entry("input"), position: "bottom" }] }),
      ],
      edges: [
        { id: "e1", source: "tool", target: "agent", sourceHandle: "output", targetHandle: "input_tools" },
        { id: "e2", source: "tool", target: "agent", sourceHandle: "renamed", targetHandle: "x_tools" },
        { id: "e3", source: "tool", target: "agent", targetHandle: 5 },
        { id: "e4", source: "agent", target: "end", sourceHandle: null, targetHandle: null },
        { id: "e5", source: "end", target: "after", targetHandle: "input" },
        { id: "e6", source: "tool", target: "agent", targetHandle: { toString: null } },
      ],
    };

    const design = designGraph(graph);
    const handlers = Object.fromEntries(design.nodes.map((n) => [n.id, n.data.handlers]));

    expect(handlers).toEqual({
      tool: own.oneExitNode,
      agent: [...own.twoEntriesNode, entry("x_tools"), entry("5")],
      end: [...own.lastNode, exit("source")],
      after: [{ ...entry("input"), position: "bottom" }],
    });
    expect(design.edges[2].targetHandle).toBe("5");
    expect(design.edges[5].targetHandle).toBeUndefined();
  });
});

describe("designNodeStyle", () => {
  it("draws the blocks in the style the template was saved in", () => {
    expect(designNodeStyle({ nodes: [], edges: [], settings: { nodeStyle: "compact" } })).toBe("compact");
    expect(designNodeStyle({ nodes: [], edges: [], settings: { nodeStyle: "detailed" } })).toBe("detailed");
  });

  it("falls back to the builder's default style", () => {
    expect(designNodeStyle(undefined)).toBe(DEFAULT_NODE_STYLE);
    for (const settings of [undefined, null, "compact", {}, { nodeStyle: "huge" }, { nodeStyle: ["compact"] }]) {
      expect(designNodeStyle({ nodes: [], edges: [], settings })).toBe(DEFAULT_NODE_STYLE);
    }
  });
});

describe("canvasPositions", () => {
  const edges = [{ id: "e", source: "a", target: "b" }] as Edge[];

  it("keeps each block where the builder left it", () => {
    const nodes = [
      node("a", "agentNode", {}, { position: { x: 40, y: 80 } }),
      node("b", "slackMessageNode", {}, { position: { x: 600, y: 80 } }),
    ];
    expect(canvasPositions(nodes, edges)).toEqual({ a: { x: 40, y: 80 }, b: { x: 600, y: 80 } });
  });

  it("lays out a graph saved without places, each block after the one feeding it", () => {
    const nodes = [node("a", "agentNode"), node("b", "slackMessageNode", {}, { position: undefined })];
    const positions = canvasPositions(nodes, edges);
    expect(positions.b.x).toBeGreaterThanOrEqual(positions.a.x + 400);
  });
});

describe("connectionsToMake", () => {
  const nodes = [
    node("agent", "agentNode", { name: "Support agent", systemPrompt: "Be brief.", type: "ToolSelection" }),
    node("slack", "slackMessageNode", { channel: "C123" }),
    node("done", "agentNode", { providerId: "p1", systemPrompt: "Hi", type: "ToolSelection" }),
    node("router", "routerNode", { smartModeEnabled: true }),
    node("tool", "mcpNode"),
  ];

  it("names what the Setup Wizard will ask for, block by block", () => {
    expect(connectionsToMake(nodes, schemas)).toEqual([
      { nodeId: "agent", type: "agentNode", typeLabel: "agent", block: "Support agent", fields: ["LLM Provider"] },
      {
        nodeId: "slack",
        type: "slackMessageNode",
        typeLabel: "slackMessage",
        block: "slackMessage",
        fields: ["Configuration Vars"],
      },
      // An MCP block has no form, but its connection is dropped from the template (GEN-146)
      { nodeId: "tool", type: "mcpNode", typeLabel: "mcp", block: "mcp", fields: ["MCP Server URL", "Available Tools"] },
    ]);
  });

  it("shows every field that fits on a card", () => {
    const fields = Array.from({ length: CARD_FIELDS }, (_, index) => `Field ${index}`);
    expect(cardFields(fields)).toEqual({ shown: fields, more: 0 });
  });

  it("puts the blocks with the most to set up first, ties in workflow order", () => {
    const need = (nodeId: string, count: number) => ({
      nodeId,
      type: "slackMessageNode",
      typeLabel: "Slack Messenger",
      block: nodeId,
      fields: Array.from({ length: count }, (_, index) => `Field ${index}`),
    });
    const needs = [need("a", 1), need("b", 3), need("c", 1), need("d", 2)];
    expect(byMostFields(needs).map((item) => item.nodeId)).toEqual(["b", "d", "a", "c"]);
    expect(needs.map((item) => item.nodeId)).toEqual(["a", "b", "c", "d"]);
  });

  it("past the card's room, gives its last line to the fields left over", () => {
    const fields = Array.from({ length: CARD_FIELDS + 2 }, (_, index) => `Field ${index}`);
    const { shown, more } = cardFields(fields);
    expect(shown).toEqual(fields.slice(0, CARD_FIELDS - 1));
    expect(more).toBe(3);
    expect(moreLabel(more)).toBe("+3 more");
  });

  it("asks for the same fields as the Setup Wizard", () => {
    const wizard = buildSetupSteps(nodes, schemas).filter((step) => !step.completed);
    expect(connectionsToMake(nodes, schemas).map((need) => [need.nodeId, need.fields])).toEqual(
      wizard.map((step) => [step.nodeId, step.missingFields])
    );
  });
});

describe("block names", () => {
  it("uses the block's own name, then its type", () => {
    expect(blockName(node("a", "agentNode", { name: "Support agent" }))).toBe("Support agent");
    expect(blockName(node("a", "agentNode", { name: "  " }))).toBe("agent");
  });
});

describe("the name prompt", () => {
  it("starts from the template's title, cut to the longest name an agent can have", () => {
    expect(defaultAgentName("  Support Assistant ")).toBe("Support Assistant");
    expect(defaultAgentName("x".repeat(120))).toHaveLength(AGENT_NAME_MAX);
  });

  it("needs a name of at most 100 characters", () => {
    expect(agentNameError("Support Assistant")).toBeNull();
    expect(agentNameError("")).toBe("Enter a name for the agent.");
    expect(agentNameError("   ")).toBe("Enter a name for the agent.");
    expect(agentNameError("x".repeat(101))).toBe("Use 100 characters or fewer.");
  });

  it("confirms the new agent by its name", () => {
    expect(installedMessage("Support desk")).toBe(
      '"Support desk" added as an inactive draft. Review it, then activate or delete it.'
    );
  });
});
