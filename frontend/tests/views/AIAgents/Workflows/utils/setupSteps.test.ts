import { describe, expect, it } from "vitest";
import type { Node } from "reactflow";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import type { NodeData, NodeTypeDefinition } from "@/views/AIAgents/Workflows/types/nodes";
import { buildSetupSteps } from "@/views/AIAgents/Workflows/utils/setupSteps";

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
