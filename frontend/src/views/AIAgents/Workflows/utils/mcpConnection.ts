import type { HTTPConnectionConfig, MCPConnectionConfig, MCPNodeData } from "../types/nodes";

export const MCP_NODE_TYPE = "mcpNode";

// Template cleaning drops the connection and both tool lists, so any of them can be missing (GEN-146)
export type StoredMCPNodeData = Partial<
  Pick<MCPNodeData, "connectionType" | "connectionConfig" | "availableTools" | "whitelistedTools">
>;

export interface MCPConnectionSummary {
  type: string;
  value: string;
  http: HTTPConnectionConfig | null;
}

// Stored data can come from an imported file, so nothing is trusted to have its declared type
export const isConnectionConfig = (value: unknown): value is MCPConnectionConfig =>
  !!value && typeof value === "object" && !Array.isArray(value);

const connectionFields = (data: StoredMCPNodeData): Record<string, unknown> | null =>
  isConnectionConfig(data.connectionConfig) ? (data.connectionConfig as unknown as Record<string, unknown>) : null;

// A stored value as trimmed text, or "" when it is missing or not text
export const trimmedText = (value: unknown): string => (typeof value === "string" ? value.trim() : "");

const names = (values: unknown, read: (value: unknown) => unknown = (value) => value): string[] =>
  Array.isArray(values) ? values.map(read).filter((name): name is string => typeof name === "string") : [];

export const mcpConnectionSummary = (data: StoredMCPNodeData): MCPConnectionSummary => {
  const config = connectionFields(data);
  if (data.connectionType === "stdio" && config && typeof config.command === "string") {
    const args = names(config.args);
    return { type: "STDIO", value: config.command + (args.length ? ` ${args.join(" ")}` : ""), http: null };
  }
  if ((data.connectionType === "http" || data.connectionType === "sse") && config && typeof config.url === "string") {
    return { type: data.connectionType.toUpperCase(), value: config.url, http: config as unknown as HTTPConnectionConfig };
  }
  return { type: "Not configured", value: "", http: null };
};

// What the block still needs, named by its dialog's labels
export const mcpMissingFields = (data: StoredMCPNodeData): string[] => {
  const config = connectionFields(data) ?? {};
  if (data.connectionType === "stdio") {
    // A command block's dialog has no tools to pick, so only its command is asked for
    return trimmedText(config.command) ? [] : ["Command"];
  }
  const missing: string[] = [];
  if (!trimmedText(config.url)) missing.push("MCP Server URL");
  if (config.auth_type === "oauth2") {
    if (!trimmedText(config.oauth2_issuer_url)) missing.push("OIDC issuer URL");
    if (!trimmedText(config.oauth2_client_id)) missing.push("Client ID");
    if (!trimmedText(config.oauth2_client_secret)) missing.push("Client Secret");
  }
  // Only a tool picked from what the server offered reaches the agent
  const offered = new Set(names(data.availableTools, (tool) => (tool as { name?: unknown } | null)?.name));
  if (!names(data.whitelistedTools).some((name) => offered.has(name))) missing.push("Available Tools");
  return missing;
};
