import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import type { Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import type { NodeData, NodeTypeDefinition } from "@/views/AIAgents/Workflows/types/nodes";
import type { ConnectionLists } from "@/views/AIAgents/Workflows/utils/setupConnections";
import { SetupStep, buildSetupSteps } from "@/views/AIAgents/Workflows/utils/setupSteps";
import { REFERENCE_FIELDS, ReferenceTarget } from "@/views/AIAgents/Workflows/utils/workflowReferences";

const field = (over: Partial<FieldSchema>): FieldSchema =>
  ({ name: "n", label: "Name", type: "text", required: false, ...over }) as FieldSchema;

const node = (id: string, type: string, data: Record<string, unknown> = {}): Node =>
  ({ id, type, position: { x: 0, y: 0 }, data }) as Node;

const schemas = {
  agentNode: [
    field({ name: "name", label: "Node Name" }),
    field({ name: "providerId", label: "LLM Provider", type: "select", required: true }),
    field({ name: "systemPrompt", label: "System Prompt", required: true }),
  ],
  chatInputNode: [field({ name: "name", label: "Node Name" })],
};

describe("buildSetupSteps", () => {
  it("lists each block whose form has required fields, with the ones still empty", () => {
    const steps = buildSetupSteps(
      [
        node("a", "agentNode", { systemPrompt: "Be brief." }),
        node("b", "agentNode", { providerId: "p1", systemPrompt: "Be kind." }),
      ],
      schemas
    );

    expect(steps.map(({ nodeId, missingFields, completed }) => ({ nodeId, missingFields, completed }))).toEqual([
      { nodeId: "a", missingFields: ["LLM Provider"], completed: false },
      { nodeId: "b", missingFields: [], completed: true },
    ]);
  });

  it("leaves out blocks without a form or without required fields", () => {
    const steps = buildSetupSteps([node("c", "chatInputNode"), node("g", "groupNode")], schemas);
    expect(steps).toEqual([]);
  });

  it("lists an MCP block, which has no form, until its connection and tools are set", () => {
    const steps = buildSetupSteps(
      [
        node("fromTemplate", "mcpNode", { connectionType: "http" }),
        node("command", "mcpNode", { connectionType: "stdio" }),
        node("set", "mcpNode", {
          connectionType: "http",
          connectionConfig: { url: "https://mcp.example.com/mcp" },
          availableTools: [{ name: "add", description: "Adds", inputSchema: {} }],
          whitelistedTools: ["add"],
        }),
      ],
      schemas
    );

    expect(steps.map(({ nodeId, missingFields, completed }) => ({ nodeId, missingFields, completed }))).toEqual([
      { nodeId: "fromTemplate", missingFields: ["MCP Server URL", "Available Tools"], completed: false },
      { nodeId: "command", missingFields: ["Command"], completed: false },
      { nodeId: "set", missingFields: [], completed: true },
    ]);
  });

  it("asks for the workflow of the formless blocks that run one", () => {
    const steps = buildSetupSteps(
      [
        node("run", "workflowExecutorNode"),
        node("plan", "createWorkflowScheduleNode", { agentId: "" }),
        node("set", "workflowExecutorNode", { workflowId: "w1" }),
      ],
      schemas
    );

    expect(steps.map(({ nodeId, missingFields }) => ({ nodeId, missingFields }))).toEqual([
      { nodeId: "run", missingFields: ["Workflow"] },
      { nodeId: "plan", missingFields: ["Workflow"] },
      { nodeId: "set", missingFields: [] },
    ]);
  });

  it("names a block by its type's label", () => {
    nodeRegistry.register({
      type: "__setupStepsAgent__",
      label: "Agent",
      category: "ai",
      defaultData: {},
    } as unknown as NodeTypeDefinition<NodeData>);

    const steps = buildSetupSteps(
      [node("a", "__setupStepsAgent__"), node("b", "unknownNode")],
      { __setupStepsAgent__: schemas.agentNode, unknownNode: schemas.agentNode }
    );

    expect(steps.map((step) => step.label)).toEqual(["Agent", "unknown"]);
  });
});

// The wizard opens a block's dialog on the first field tagged with one of these keys
describe("the fields a step has to fix", () => {
  const SRC = fileURLToPath(new URL("../../../../../src/views/AIAgents/", import.meta.url));
  const tags = new Set(
    readdirSync(SRC, { recursive: true, encoding: "utf8" })
      .filter((file) => file.endsWith(".tsx"))
      .flatMap((file) => [...readFileSync(`${SRC}${file}`, "utf8").matchAll(/data-field="(\w+)"/g)])
      .map(([, key]) => key)
  );

  it("are the missing ones and the connections that don't exist here", () => {
    const [agent, run, mcp] = buildSetupSteps(
      [
        node("a", "agentNode", { providerId: "gone" }),
        node("run", "workflowExecutorNode"),
        node("m", "mcpNode", { connectionType: "http", connectionConfig: { auth_type: "oauth2" } }),
      ],
      schemas,
      { llmProvider: [] }
    );
    expect(agent.toFix).toEqual(["systemPrompt", "providerId"]);
    expect(run.toFix).toEqual(["workflowId"]);
    expect(mcp.toFix).toEqual([
      "url",
      "oauth2_issuer_url",
      "oauth2_client_id",
      "oauth2_client_secret",
      "whitelistedTools",
    ]);
    for (const key of [...agent.toFix, ...run.toFix, ...mcp.toFix]) expect(tags).toContain(key);
  });

  it("are none for a block with nothing to fix", () => {
    const [done] = buildSetupSteps([node("a", "agentNode", { providerId: "p1", systemPrompt: "Hi" })], schemas);
    expect(done.toFix).toEqual([]);
  });

  it("include every kind of connection a block can hold", () => {
    const keys = Object.values(REFERENCE_FIELDS).flatMap((fields) => fields.map(({ key }) => key));
    expect([...new Set(keys)].filter((key) => !tags.has(key))).toEqual([]);
  });
});

describe("buildSetupSteps with the tenant's connections", () => {
  const target = (id: string): ReferenceTarget => ({ id, name: id, label: id, isActive: true });
  const lists: ConnectionLists = {
    llmProvider: [target("p1")],
    knowledgeBase: [target("kb1")],
    workflow: [target("w1")],
  };
  const formSchemas = {
    ...schemas,
    sqlNode: [
      field({ name: "mode", label: "Mode", type: "select", required: true }),
      field({
        name: "providerId",
        label: "LLM Provider",
        type: "select",
        required: true,
        conditional: { field: "mode", value: "humanQuery" },
      }),
    ],
    knowledgeBaseNode: [field({ name: "selectedBases", label: "Knowledge Bases", type: "tags", required: true })],
    guardrailNode: [field({ name: "providerId", label: "Judge model", type: "select" })],
  };
  const agent = (id: string, data: Record<string, unknown>) =>
    node(id, "agentNode", { systemPrompt: "Be brief.", ...data });

  const steps = (nodes: Node[], with_: ConnectionLists = lists): SetupStep[] =>
    buildSetupSteps(nodes, formSchemas, with_);
  const notFound = (nodes: Node[]) =>
    steps(nodes).map((step) => ({ id: step.nodeId, notFound: step.notFound, completed: step.completed }));

  it("doesn't count a connection that isn't in this tenant, and names it by its form's label", () => {
    expect(notFound([agent("old", { providerId: "from-another-tenant" }), agent("ok", { providerId: "p1" })])).toEqual([
      { id: "old", notFound: ["LLM Provider"], completed: false },
      { id: "ok", notFound: [], completed: true },
    ]);
  });

  it("reports a connection once it is deleted", () => {
    const nodes = [agent("a", { providerId: "p1" })];
    expect(steps(nodes)[0].completed).toBe(true);
    expect(steps(nodes, { llmProvider: [] })[0]).toMatchObject({ notFound: ["LLM Provider"], completed: false });
  });

  it("reports a list with one unknown id, and an optional connection, since both fail at run time", () => {
    expect(
      notFound([
        node("kb", "knowledgeBaseNode", { selectedBases: ["kb1", "gone"] }),
        agent("a", { providerId: "p1", memory: true, compactingModel: "gone" }),
      ])
    ).toEqual([
      { id: "kb", notFound: ["Knowledge Bases"], completed: false },
      { id: "a", notFound: ["Compacting model"], completed: false },
    ]);
  });

  it("adds the target's name when the block kept it", () => {
    expect(notFound([node("run", "workflowExecutorNode", { workflowId: "gone", workflowName: "Refunds" })])).toEqual([
      { id: "run", notFound: ["Workflow (Refunds)"], completed: false },
    ]);
  });

  it("lists a block without required fields only while it uses a connection", () => {
    expect(
      notFound([
        node("empty", "guardrailNode"),
        node("words", "guardrailNode", { providerId: "gone", blocked_words: ["refund"] }),
        node("old", "guardrailNode", { providerId: "gone", prompt_attack: "high" }),
        node("ok", "guardrailNode", { providerId: "p1", prompt_attack: "high" }),
      ])
    ).toEqual([
      { id: "old", notFound: ["Judge model"], completed: false },
      { id: "ok", notFound: [], completed: true },
    ]);
  });

  it("ignores a connection the form hides, and a variable", () => {
    expect(
      notFound([
        node("sql", "sqlNode", { mode: "sqlQuery", providerId: "gone" }),
        node("ai", "sqlNode", { mode: "humanQuery", providerId: "gone" }),
        agent("var", { providerId: "{{session.provider}}" }),
      ])
    ).toEqual([
      { id: "sql", notFound: [], completed: true },
      { id: "ai", notFound: ["LLM Provider"], completed: false },
      { id: "var", notFound: [], completed: true },
    ]);
  });

  it("leaves out a deactivated block, which doesn't run", () => {
    expect(
      steps([
        agent("unknown", { providerId: "gone", deactivated: true }),
        agent("empty", { deactivated: true }),
        node("run", "workflowExecutorNode", { deactivated: true }),
      ])
    ).toEqual([]);
  });

  it("ignores the compacting model while memory is off, also by default", () => {
    const withDefault = (on: boolean) => ({
      agentNode: [...schemas.agentNode, field({ name: "memory", label: "Memory", type: "boolean", default: on })],
    });
    const nodes = [
      agent("off", { providerId: "p1", memory: false, compactingModel: "gone" }),
      agent("unset", { providerId: "p1", compactingModel: "gone" }),
    ];
    const completed = (on: boolean) =>
      buildSetupSteps(nodes, withDefault(on), lists).map((step) => step.completed);
    expect(completed(false)).toEqual([true, true]);
    expect(completed(true)).toEqual([true, false]);
  });

  it("can't tell for a list that leaves out what the user can't see", () => {
    const nodes = [node("plan", "createWorkflowScheduleNode", { agentId: "other-group" })];
    const agents: ConnectionLists = { agent: [target("mine")] };
    expect(buildSetupSteps(nodes, formSchemas, agents)[0]).toMatchObject({ notFound: ["Agent"], completed: false });
    expect(buildSetupSteps(nodes, formSchemas, agents, ["agent"])[0]).toMatchObject({
      notFound: [],
      unchecked: ["Agent"],
      toFix: [],
      completed: true,
    });
  });

  it("holds a block back while its list loads, and says when the list can't be read", () => {
    const nodes = [agent("a", { providerId: "p1" })];
    expect(steps(nodes, { llmProvider: "loading" })[0]).toMatchObject({
      checking: ["LLM Provider"],
      completed: false,
    });
    expect(steps(nodes, { llmProvider: null })[0]).toMatchObject({
      unchecked: ["LLM Provider"],
      completed: true,
    });
  });
});
