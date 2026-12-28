import { beforeAll, describe, expect, it } from "vitest";
import type { Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import { createPreprocessingStep } from "@/views/AIAgents/Workflows/nodeDialogs/training/preprocessingConfig";
import { registerAllNodeTypes } from "@/views/AIAgents/Workflows/nodeTypes";
import { DEFAULT_SWITCH_CASES, nextSwitchCaseId } from "@/views/AIAgents/Workflows/nodeTypes/router/switchCases";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import { designGraph } from "@/views/Templates/templateDetail";
import {
  agentTexts,
  blockTexts,
  pathLabel,
  readBeforeApproving,
  REVIEW_QUEUE_PATH,
  reviewPath,
  sampleTexts,
  templatesTab,
  textCount,
  textCountLabel,
} from "@/views/Templates/templateReview";

const ID = "3f2b9c1e-8a4d-4e6f-9b2a-1c3d5e7f9a0b";

const field = (over: Partial<FieldSchema>): FieldSchema =>
  ({ name: "n", label: "Name", type: "text", required: false, ...over }) as FieldSchema;

const node = (id: string, type: string, data: Record<string, unknown> = {}, x = 0, y = 0): Node =>
  ({ id, type, position: { x, y }, data }) as Node;

const agentSchema = [
  field({ name: "name", label: "Node Name" }),
  field({ name: "providerId", label: "LLM Provider", type: "select", required: true }),
  field({ name: "systemPrompt", label: "System Prompt", required: true }),
  field({ name: "userPrompt", label: "User Prompt" }),
  field({ name: "type", label: "Agent Type", type: "select", required: true }),
  field({ name: "memory", label: "Enable Memory", type: "boolean" }),
  field({ name: "maxIterations", label: "Max Iterations", type: "number" }),
  field({ name: "compactingImportantEntities", label: "Important Entities", type: "tags" }),
];

const slackSchema = [
  field({ name: "app_settings_id", label: "Configuration Vars", type: "select", required: true }),
  field({ name: "channel", label: "Channel ID", required: true }),
  field({ name: "message", label: "Message", required: true }),
];

const readMailsSchema = [
  field({ name: "searchCriteria.from", label: "From" }),
  field({ name: "searchCriteria.label", label: "Label", type: "select" }),
  field({ name: "searchCriteria.max_results", label: "Max results", type: "number" }),
];

const schemas = { agentNode: agentSchema, slackMessageNode: slackSchema, readMailsNode: readMailsSchema };

beforeAll(() => {
  registerAllNodeTypes();
});

describe("paths", () => {
  it("opens a submission at /templates/{id}/review and goes back to the review tab", () => {
    expect(reviewPath(ID)).toBe(`/templates/${ID}/review`);
    expect(REVIEW_QUEUE_PATH).toBe("/templates?tab=review");
  });

  it("reads the gallery's tab from the address, and Review only for reviewers", () => {
    expect(templatesTab("review", true)).toBe("review");
    expect(templatesTab("review", false)).toBe("all");
    expect(templatesTab("mine", false)).toBe("mine");
    for (const param of [null, "", "drafts"]) {
      expect(templatesTab(param, true)).toBe("all");
    }
  });
});

describe("blockTexts", () => {
  it("lists what the author typed, with the form's labels", () => {
    const agent = node("a", "agentNode", {
      name: "Billing agent",
      providerId: null,
      systemPrompt: "You answer billing questions.\nNever share card numbers.",
      userPrompt: "{{session.message}}",
      type: "ToolSelector",
      memory: true,
      maxIterations: 7,
      compactingImportantEntities: ["invoice", " ", "refund"],
    });

    expect(blockTexts(agent, schemas)).toEqual([
      { label: "System Prompt", value: "You answer billing questions.\nNever share card numbers." },
      { label: "User Prompt", value: "{{session.message}}" },
      { label: "Important Entities", value: "invoice\nrefund" },
    ]);
  });

  it("lists settings in the form's order, whatever order they were saved in", () => {
    const agent = node("a", "agentNode", { userPrompt: "{{session.message}}", name: "Agent", systemPrompt: "Be brief." });

    expect(blockTexts(agent, schemas).map((text) => text.label)).toEqual(["System Prompt", "User Prompt"]);
  });

  it("skips text a new block starts with, since nobody wrote it", () => {
    const stock: Record<string, unknown> = { ...nodeRegistry.getNodeType("agentNode")?.defaultData };
    const agent = node("a", "agentNode", { ...stock, systemPrompt: "Be brief." });

    expect(blockTexts(agent, schemas)).toEqual([{ label: "System Prompt", value: "Be brief." }]);
  });

  it("walks nested settings and names them by their place", () => {
    const input = node("in", "chatInputNode", {
      name: "Start",
      inputSchema: {
        message: { type: "string", description: "The message received from the user", required: true },
        account_id: { type: "string", description: "The caller's account", defaultValue: "ACME-001" },
      },
    });

    expect(blockTexts(input, schemas)).toEqual([
      { label: "Input fields", value: "account_id" },
      { label: "Input schema › Account id › Description", value: "The caller's account" },
      { label: "Input schema › Account id › Default value", value: "ACME-001" },
    ]);
  });

  it("lists an input field the author added, even with nothing else set", () => {
    const input = node("in", "chatInputNode", {
      name: "Start",
      inputSchema: { message: { type: "string", required: true }, "jane.doe@example.com": { type: "string", required: false } },
    });

    expect(blockTexts(input, schemas)).toEqual([{ label: "Input fields", value: "jane.doe@example.com" }]);
  });

  it.each([
    ["apiToolNode", "parameters", "Parameter names"],
    ["sqlNode", "parameters", "Parameter names"],
    ["workflowExecutorNode", "inputParameters", "Input parameter names"],
    ["mlModelInferenceNode", "inferenceInputs", "Inference input names"],
    ["trainModelNode", "modelParameters", "Model parameter names"],
  ])("lists the names in a %s's %s as typed, even without values", (type, key, label) => {
    const block = node("b", type, { name: "Block", [key]: { "jane.doe@example.com": "", "": "" } });

    expect(blockTexts(block, schemas)).toEqual([{ label, value: "jane.doe@example.com" }]);
  });

  it("lists entries of a list by number and leaves out their ids", () => {
    const route = node("s", "switchNode", {
      name: "Topic",
      cases: [
        { id: "case_1", label: "Refunds", value: "refund" },
        { id: "case_9", label: "Case 2", value: "" },
      ],
    });

    const texts = blockTexts(route, schemas);

    expect(texts).toContainEqual({ label: "Cases › 1 › Label", value: "Refunds" });
    expect(texts).toContainEqual({ label: "Cases › 1 › Value", value: "refund" });
    expect(texts.some((text) => text.value.startsWith("case_"))).toBe(false);
  });

  it("lists ids the author typed, as in Zendesk's custom fields", () => {
    const ticket = node("z", "zendeskTicketNode", {
      name: "Ticket",
      custom_fields: [
        { id: "360012345678", value: "vip" },
        { id: "", value: "" },
      ],
    });

    expect(blockTexts(ticket, schemas)).toEqual([
      { label: "Custom fields › 1 › Id", value: "360012345678" },
      { label: "Custom fields › 1 › Value", value: "vip" },
    ]);
  });

  it.each([
    ["switchNode", nextSwitchCaseId(DEFAULT_SWITCH_CASES), (id: string) => ({ cases: [{ id }] })],
    ["trainModelNode", `feature_${Date.now()}`, (id: string) => ({ featureEngineering: [{ id }] })],
    ["preprocessingNode", createPreprocessingStep("remove_duplicates").id, (id: string) => ({ preprocessingConfig: { steps: [{ id }] } })],
  ])("leaves out an id the builder made in a %s, but not one typed there", (type, made, settings) => {
    expect(blockTexts(node("n", type, settings(made)), schemas)).toEqual([]);
    expect(blockTexts(node("n", type, settings("Jane Doe")), schemas).map((text) => text.value)).toEqual(["Jane Doe"]);
  });

  it("matches a form's dotted names, so picked values stay out", () => {
    const reader = node("r", "readMailsNode", {
      name: "Inbox",
      searchCriteria: { from: "billing@example.com", label: "INBOX", max_results: 5 },
    });

    expect(blockTexts(reader, schemas)).toEqual([{ label: "From", value: "billing@example.com" }]);
  });

  it("leaves out the builder's own bookkeeping and the block name", () => {
    const [agent] = designGraph({
      nodes: [node("a", "agentNode", { name: "Typed name", label: "AI Agent", aiChange: "changed", systemPrompt: "Hi" })],
      edges: [],
    }).nodes;

    expect(Array.isArray(agent.data.handlers)).toBe(true);
    expect(blockTexts(agent, schemas)).toEqual([{ label: "System Prompt", value: "Hi" }]);
  });

  it("lists every value when the forms are missing, rather than miss typed text", () => {
    const agent = node("a", "agentNode", { name: "Agent", type: "Base", systemPrompt: "Hi" });

    expect(blockTexts(agent, undefined)).toEqual([
      { label: "Type", value: "Base" },
      { label: "System prompt", value: "Hi" },
    ]);
  });
});

describe("agentTexts and sampleTexts", () => {
  it("lists the agent's welcome and greeting, without repeating the page's title and description", () => {
    const texts = agentTexts({
      title: "Support desk",
      description: "Answers billing questions",
      agent_config: {
        name: "Support desk",
        description: "Answers billing questions",
        welcome_title: "Hi there",
        welcome_message: "Ask me about your bill.",
        possible_queries: ["Where is my invoice?", "Change my plan"],
        greet_on_start: true,
        greeting_prompt: null,
      },
    });

    expect(texts).toEqual([
      { label: "Welcome title", value: "Hi there" },
      { label: "Welcome message", value: "Ask me about your bill." },
      { label: "Suggested questions", value: "Where is my invoice?\nChange my plan" },
    ]);
  });

  it("lists text saved in a number or switch field, but not the numbers and switches", () => {
    const form = {
      agentNode: [field({ name: "maxIterations", label: "Max iterations", type: "number" }), field({ name: "memory", label: "Memory", type: "boolean" })],
    };
    const typed = node("a", "agentNode", { name: "AI Agent", maxIterations: "call 555-0100", memory: true });
    const picked = node("b", "agentNode", { name: "AI Agent", maxIterations: "12", memory: "false" });

    expect(blockTexts(typed, form)).toEqual([{ label: "Max iterations", value: "call 555-0100" }]);
    expect(blockTexts(picked, form)).toEqual([]);

    // The tool builder's form calls its forward template a switch.
    const tool = node("t", "toolBuilderNode", { name: "Tool Builder", forwardTemplate: '{"id": "{{id}}"}' });
    const toolForm = { toolBuilderNode: [field({ name: "forwardTemplate", label: "Return data directly as agent output", type: "boolean" })] };
    expect(blockTexts(tool, toolForm)).toEqual([{ label: "Forward template", value: '{"id": "{{id}}"}' }]);
  });

  it("lists numbers, unless the form has the author pick them", () => {
    expect(sampleTexts({ account: 20931004, ok: true })).toEqual([{ label: "Account", value: "20931004" }]);
    const kb = node("kb", "knowledgeBaseNode", { name: "KB", limit: 9, extra: { chatId: 1234567 } });
    const numberField = { knowledgeBaseNode: [field({ name: "limit", label: "Limit", type: "number" })] };

    expect(blockTexts(kb, numberField)).toEqual([{ label: "Extra › Chat id", value: "1234567" }]);
  });

  it("lists the saved sample input by field", () => {
    expect(sampleTexts({ message: "What do I owe?", account_id: "", attachments: [] })).toEqual([
      { label: "Message", value: "What do I owe?" },
    ]);
    expect(sampleTexts({ cases: [{ id: "case_1042" }] })).toEqual([{ label: "Cases › 1 › Id", value: "case_1042" }]);
    expect(sampleTexts(undefined)).toEqual([]);
  });
});

describe("readBeforeApproving", () => {
  const template = {
    title: "Support desk",
    description: null,
    agent_config: { welcome_message: "Hello" },
    graph: { nodes: [], edges: [], testInput: { message: "Hi" } },
  };

  it("goes block by block in the canvas's reading order, with what each tenant sets up", () => {
    const design = designGraph({
      nodes: [
        node("slack", "slackMessageNode", { name: "Notify", app_settings_id: null, channel: "", message: "New ticket: {{title}}" }, 900, 0),
        node("agent", "agentNode", { name: "Agent", providerId: null, systemPrompt: "Be brief." }, 400, 0),
        node("out", "chatOutputNode", { name: "Finish" }, 1300, 0),
        node("in", "chatInputNode", { name: "Start" }, 0, 0),
      ],
      edges: [],
    });

    const items = readBeforeApproving(template, design.nodes, design.edges, schemas);

    expect(items.agent).toEqual([{ label: "Welcome message", value: "Hello" }]);
    expect(items.sample).toEqual([{ label: "Message", value: "Hi" }]);
    expect(items.blocks.map((block) => [block.nodeId, block.named, block.texts.length, block.setup])).toEqual([
      ["agent", true, 1, ["LLM Provider", "Agent Type"]],
      ["slack", true, 1, ["Configuration Vars", "Channel ID"]],
    ]);
    expect(items.blocks[1]).toMatchObject({ block: "Notify", typeLabel: "Slack Messenger" });
    expect(textCount(items)).toBe(6);
  });

  it("lists group names, which tenants get even though the canvas shows no groups", () => {
    const graph = {
      nodes: [
        { id: "g1", type: "groupNode", position: { x: 0, y: 0 }, data: { name: "Escalations" } },
        { id: "g2", type: "groupNode", position: { x: 0, y: 0 }, data: { name: "Untitled Group" } },
        { ...node("agent", "agentNode", { name: "Agent", systemPrompt: "Be brief." }, 40, 80), parentNode: "g1" },
      ],
      edges: [],
    };
    const design = designGraph(graph);

    const items = readBeforeApproving({ ...template, graph }, design.nodes, design.edges, schemas);

    expect(items.groups).toEqual([{ label: "Group name", value: "Escalations" }]);
    expect(design.nodes.map((n) => n.id)).toEqual(["agent"]);
    expect(textCount(items)).toBe(4);
  });

  it("lists a block whose name is all the author typed, and counts the name", () => {
    const design = designGraph({
      nodes: [
        node("in", "chatInputNode", { name: "Start" }, 0, 0),
        node("out", "chatOutputNode", { name: "Ask Jane Doe, 555-0100" }, 400, 0),
      ],
      edges: [],
    });

    const items = readBeforeApproving({ ...template, agent_config: null }, design.nodes, design.edges, schemas);

    expect(items.blocks).toMatchObject([{ nodeId: "out", block: "Ask Jane Doe, 555-0100", named: true, texts: [] }]);
    expect(textCount(items)).toBe(2);
  });

  it("lists nothing to set up until the forms load", () => {
    const design = designGraph({ nodes: [node("agent", "agentNode", { name: "Agent", providerId: null })], edges: [] });

    const items = readBeforeApproving(template, design.nodes, design.edges, undefined);

    expect(items.blocks.map((block) => block.setup)).toEqual([[]]);
  });

  it("counts the texts to read", () => {
    expect(textCountLabel(0)).toBe("No text to read");
    expect(textCountLabel(1)).toBe("1 text to read");
    expect(textCountLabel(5)).toBe("5 texts to read");
  });
});

describe("pathLabel", () => {
  it("turns setting names into words and list places into numbers", () => {
    expect(pathLabel(["requestBody"])).toBe("Request body");
    expect(pathLabel(["custom_fields", 0, "value"])).toBe("Custom fields › 1 › Value");
  });
});
