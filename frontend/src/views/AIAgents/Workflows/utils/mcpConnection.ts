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

export interface FieldToSet {
  // The field's `data-field` in the block's dialog
  key: string;
  label: string;
}

// What the block still needs, named by its dialog's labels
export const mcpFieldsToSet = (data: StoredMCPNodeData): FieldToSet[] => {
  const config = connectionFields(data) ?? {};
  if (data.connectionType === "stdio") {
    // A command block's dialog has no tools to pick, so only its command is asked for
    return trimmedText(config.command) ? [] : [{ key: "command", label: "Command" }];
  }
  const missing: FieldToSet[] = [];
  const need = (key: string, label: string) => {
    if (!trimmedText(config[key])) missing.push({ key, label });
  };
  need("url", "MCP Server URL");
  if (config.auth_type === "oauth2") {
    need("oauth2_issuer_url", "OIDC issuer URL");
    need("oauth2_client_id", "Client ID");
    need("oauth2_client_secret", "Client Secret");
  }
  // Only a tool picked from what the server offered reaches the agent
  const offered = new Set(names(data.availableTools, (tool) => (tool as { name?: unknown } | null)?.name));
  if (!names(data.whitelistedTools).some((name) => offered.has(name))) {
    missing.push({ key: "whitelistedTools", label: "Available Tools" });
  }
  return missing;
};

export const mcpMissingFields = (data: StoredMCPNodeData): string[] =>
  mcpFieldsToSet(data).map(({ label }) => label);
