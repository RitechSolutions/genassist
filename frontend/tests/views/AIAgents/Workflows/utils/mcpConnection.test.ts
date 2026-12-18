import { describe, expect, it } from "vitest";
import {
  isConnectionConfig,
  mcpConnectionSummary,
  mcpMissingFields,
  type StoredMCPNodeData,
} from "@/views/AIAgents/Workflows/utils/mcpConnection";

// What template cleaning leaves of an MCP block: its connection type only
const cleaned = (connectionType: "http" | "sse" | "stdio"): StoredMCPNodeData => ({ connectionType });

describe("mcpConnectionSummary", () => {
  it.each(["http", "sse", "stdio"] as const)("reads a %s block from a template as not configured", (type) => {
    expect(mcpConnectionSummary(cleaned(type))).toEqual({ type: "Not configured", value: "", http: null });
  });

  it("shows a command block's command with its arguments", () => {
    const data: StoredMCPNodeData = { connectionType: "stdio", connectionConfig: { command: "npx", args: ["-y", "server"] } };
    expect(mcpConnectionSummary(data)).toEqual({ type: "STDIO", value: "npx -y server", http: null });
  });

  it("shows an HTTP block's URL and keeps its settings for the auth line", () => {
    const config = { url: "https://mcp.example.com/mcp", auth_type: "none" as const };
    expect(mcpConnectionSummary({ connectionType: "http", connectionConfig: config })).toEqual({
      type: "HTTP",
      value: "https://mcp.example.com/mcp",
      http: config,
    });
  });

  it("treats settings of the other connection type as not configured", () => {
    expect(mcpConnectionSummary({ connectionType: "stdio", connectionConfig: { url: "https://mcp.example.com" } }).type).toBe(
      "Not configured"
    );
  });
});

describe("mcpMissingFields", () => {
  const tools = { availableTools: [{ name: "add", description: "Adds", inputSchema: {} }], whitelistedTools: ["add"] };

  it("asks a block from a template for the field its connection type needs, and HTTP blocks for their tools", () => {
    expect(mcpMissingFields(cleaned("http"))).toEqual(["MCP Server URL", "Available Tools"]);
    expect(mcpMissingFields(cleaned("sse"))).toEqual(["MCP Server URL", "Available Tools"]);
    expect(mcpMissingFields({})).toEqual(["MCP Server URL", "Available Tools"]);
  });

  it("asks a command block only for its command, since its dialog has no tools to pick", () => {
    expect(mcpMissingFields(cleaned("stdio"))).toEqual(["Command"]);
    expect(mcpMissingFields({ connectionType: "stdio", connectionConfig: { command: "npx" } })).toEqual([]);
  });

  it("counts a blank value as missing", () => {
    expect(mcpMissingFields({ ...tools, connectionType: "http", connectionConfig: { url: "  " } })).toEqual(["MCP Server URL"]);
    expect(mcpMissingFields({ connectionType: "stdio", connectionConfig: { command: "" } })).toEqual(["Command"]);
  });

  it("still asks for tools once the URL is set, since a block without them gives the agent nothing", () => {
    const url = { connectionType: "http" as const, connectionConfig: { url: "https://mcp.example.com/mcp" } };
    expect(mcpMissingFields(url)).toEqual(["Available Tools"]);
    expect(mcpMissingFields({ ...url, whitelistedTools: [] })).toEqual(["Available Tools"]);
    // A picked name the server never offered is dropped when the workflow runs
    expect(mcpMissingFields({ ...url, whitelistedTools: ["add"], availableTools: [] })).toEqual(["Available Tools"]);
  });

  it("asks for nothing once the connection and tools are set", () => {
    expect(mcpMissingFields({ ...tools, connectionType: "http", connectionConfig: { url: "https://mcp.example.com/mcp" } })).toEqual([]);
  });

  it("asks for what the dialog requires for OAuth", () => {
    const oauth = { url: "https://mcp.example.com/mcp", auth_type: "oauth2" as const };
    expect(mcpMissingFields({ ...tools, connectionType: "http", connectionConfig: oauth })).toEqual([
      "OIDC issuer URL",
      "Client ID",
      "Client Secret",
    ]);
    const credentials = { oauth2_client_id: "client", oauth2_client_secret: "secret" };
    expect(
      mcpMissingFields({ ...tools, connectionType: "http", connectionConfig: { ...oauth, ...credentials, oauth2_issuer_url: "https://id.example.com" } })
    ).toEqual([]);
    // The dialog asks for the issuer even when a token URL is stored
    expect(
      mcpMissingFields({ ...tools, connectionType: "http", connectionConfig: { ...oauth, ...credentials, oauth2_token_url: "https://id.example.com/token" } })
    ).toEqual(["OIDC issuer URL"]);
  });

  it("reads malformed stored data, as from an imported file, without throwing", () => {
    const malformed = [
      { connectionType: "http", connectionConfig: "https://mcp.example.com/mcp", whitelistedTools: "add" },
      { connectionType: "http", connectionConfig: { url: 42 }, availableTools: [null, { name: 7 }], whitelistedTools: [7] },
      { connectionType: "stdio", connectionConfig: { command: "npx", args: "-y" } },
      { connectionType: "stdio", connectionConfig: null },
    ] as unknown as StoredMCPNodeData[];
    for (const data of malformed) {
      expect(() => mcpMissingFields(data)).not.toThrow();
      expect(() => mcpConnectionSummary(data)).not.toThrow();
    }
    expect(mcpConnectionSummary(malformed[2])).toEqual({ type: "STDIO", value: "npx", http: null });
    expect(mcpMissingFields(malformed[0])).toEqual(["MCP Server URL", "Available Tools"]);
    expect(mcpMissingFields(malformed[1])).toEqual(["MCP Server URL", "Available Tools"]);
  });
});

describe("isConnectionConfig", () => {
  it("takes only an object as a connection", () => {
    expect(isConnectionConfig({ url: "" })).toBe(true);
    for (const value of [undefined, null, "https://mcp.example.com", 42, ["url"]]) expect(isConnectionConfig(value)).toBe(false);
  });
});
