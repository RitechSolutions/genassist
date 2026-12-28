import React, { useState, useEffect } from "react";
import { MCPNodeData, MCPTool, MCPConnectionType, MCPAuthType, STDIOConnectionConfig, HTTPConnectionConfig } from "../types/nodes";
import { Button } from "@/components/button";
import { RichInput } from "@/components/richInput";
import { Label } from "@/components/label";
import { Checkbox } from "@/components/checkbox";
import { ScrollArea } from "@/components/scroll-area";
import { RichTextarea } from "@/components/richTextarea";
import { Save, RefreshCw } from "lucide-react";
import { NodeConfigPanel } from "../components/NodeConfigPanel";
import { BaseNodeDialogProps } from "./base";
import { useNodeDialogState } from "./useNodeDialogState";
import { DraggableInput } from "../components/custom/DraggableInput";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import toast from "react-hot-toast";
import { discoverMCPTools } from "@/services/mcp";
import { isConnectionConfig } from "../utils/mcpConnection";

type MCPDialogProps = BaseNodeDialogProps<MCPNodeData, MCPNodeData>;

export const MCPDialog: React.FC<MCPDialogProps> = (props) => {
  const { isOpen, onClose, data, onUpdate } = props;

  // Initialize with default values if not provided
  const getInitialConnectionType = (): MCPConnectionType => {
    return data.connectionType || "http";
  };

  const getInitialConnectionConfig = (): STDIOConnectionConfig | HTTPConnectionConfig => {
    // A block from a template or an imported file may have no connection, or a malformed one (GEN-146)
    if (isConnectionConfig(data.connectionConfig)) {
      return data.connectionConfig;
    }

    const type = getInitialConnectionType();
    if (type === "stdio") {
      return { command: "" };
    } else {
      return { url: "" };
    }
  };

  const [connectionType, setConnectionType] = useState<MCPConnectionType>(
    getInitialConnectionType()
  );

  const [connectionConfig, setConnectionConfig] = useState<STDIOConnectionConfig | HTTPConnectionConfig>(
    getInitialConnectionConfig()
  );

  const [availableTools, setAvailableTools] = useState<MCPTool[]>(
    Array.isArray(data.availableTools) ? data.availableTools : []
  );
  const [whitelistedTools, setWhitelistedTools] = useState<string[]>(
    Array.isArray(data.whitelistedTools) ? data.whitelistedTools : []
  );
  const [isLoadingTools, setIsLoadingTools] = useState(false);

  // `name`/`description` are the only saved fields not driven by the async
  // tool-discovery handlers or the connection-config builder effect below, so the
  // hook owns their seed/re-seed. The remaining saved fields stay as their own
  // state (mutated by those effects) and are folded into `merged` via toPayload.
  const { values, setField, merged } = useNodeDialogState(
    props,
    () => ({
      name: data.name || "",
      description: data.description || "",
    }),
    (v) => ({
      name: v.name,
      description: v.description,
      connectionType,
      connectionConfig,
      availableTools,
      whitelistedTools,
    })
  );

  // STDIO-specific state
  const [stdioCommand, setStdioCommand] = useState(
    connectionType === "stdio" && "command" in connectionConfig
      ? connectionConfig.command
      : ""
  );
  const [stdioArgs, setStdioArgs] = useState(
    connectionType === "stdio" && "args" in connectionConfig
      ? connectionConfig.args?.join(", ") || ""
      : ""
  );
  const [stdioEnv, setStdioEnv] = useState(
    connectionType === "stdio" && "env" in connectionConfig
      ? JSON.stringify(connectionConfig.env || {}, null, 2)
      : "{}"
  );

  // HTTP/SSE-specific state
  const [httpUrl, setHttpUrl] = useState(
    (connectionType === "http" || connectionType === "sse") && "url" in connectionConfig
      ? connectionConfig.url
      : ""
  );
  const [authType, setAuthType] = useState<MCPAuthType>(
    (connectionType === "http" || connectionType === "sse") && "auth_type" in connectionConfig
      ? (connectionConfig.auth_type || "api_key")
      : "api_key"
  );
  const [httpApiKey, setHttpApiKey] = useState(
    (connectionType === "http" || connectionType === "sse") && "api_key" in connectionConfig
      ? connectionConfig.api_key || ""
      : ""
  );
  // OAuth2 state
  const [oauth2ClientId, setOauth2ClientId] = useState(
    (connectionType === "http" || connectionType === "sse") && "oauth2_client_id" in connectionConfig
      ? connectionConfig.oauth2_client_id || ""
      : ""
  );
  const [oauth2ClientSecret, setOauth2ClientSecret] = useState(
    (connectionType === "http" || connectionType === "sse") && "oauth2_client_secret" in connectionConfig
      ? connectionConfig.oauth2_client_secret || ""
      : ""
  );
  const initialDiscovery = (cfg: HTTPConnectionConfig) => {
    return cfg.oauth2_issuer_url?.trim() || "";
  };
  const [oauth2DiscoveryUrl, setOauth2DiscoveryUrl] = useState(
    (connectionType === "http" || connectionType === "sse") && "url" in connectionConfig
      ? initialDiscovery(connectionConfig)
      : ""
  );
  const [oauth2Scopes, setOauth2Scopes] = useState(
    (connectionType === "http" || connectionType === "sse") && "oauth2_scopes" in connectionConfig
      ? (connectionConfig.oauth2_scopes || []).join(" ")
      : ""
  );
  const [oauth2Audience, setOauth2Audience] = useState(
    (connectionType === "http" || connectionType === "sse") && "oauth2_audience" in connectionConfig
      ? connectionConfig.oauth2_audience || ""
      : ""
  );
  const [httpTimeout, setHttpTimeout] = useState(
    (connectionType === "http" || connectionType === "sse") && "timeout" in connectionConfig
      ? connectionConfig.timeout?.toString() || "30"
      : "30"
  );
  const [httpHeaders, setHttpHeaders] = useState(
    (connectionType === "http" || connectionType === "sse") && "headers" in connectionConfig
      ? JSON.stringify(connectionConfig.headers || {}, null, 2)
      : "{}"
  );

  useEffect(() => {
    if (isOpen) {
      setConnectionType(data.connectionType || "http");

      if (isConnectionConfig(data.connectionConfig)) {
        setConnectionConfig(data.connectionConfig);

        if ("command" in data.connectionConfig) {
          setStdioCommand(data.connectionConfig.command || "");
          setStdioArgs(data.connectionConfig.args?.join(", ") || "");
          setStdioEnv(JSON.stringify(data.connectionConfig.env || {}, null, 2));
        } else {
          setHttpUrl(data.connectionConfig.url || "");
          setAuthType(data.connectionConfig.auth_type || "api_key");
          setHttpApiKey(data.connectionConfig.api_key || "");
          setOauth2ClientId(data.connectionConfig.oauth2_client_id || "");
          setOauth2ClientSecret(data.connectionConfig.oauth2_client_secret || "");
          setOauth2DiscoveryUrl(initialDiscovery(data.connectionConfig));
          setOauth2Scopes((data.connectionConfig.oauth2_scopes || []).join(" "));
          setOauth2Audience(data.connectionConfig.oauth2_audience || "");
          setHttpTimeout(data.connectionConfig.timeout?.toString() || "30");
          setHttpHeaders(JSON.stringify(data.connectionConfig.headers || {}, null, 2));
        }
      } else {
        // Initialize with defaults
        const type = data.connectionType || "http";
        if (type === "stdio") {
          setStdioCommand("");
          setStdioArgs("");
          setStdioEnv("{}");
        } else {
          setHttpUrl("");
          setAuthType("api_key");
          setHttpApiKey("");
          setOauth2ClientId("");
          setOauth2ClientSecret("");
          setOauth2DiscoveryUrl("");
          setOauth2Scopes("");
          setOauth2Audience("");
          setHttpTimeout("30");
          setHttpHeaders("{}");
        }
      }

      setAvailableTools(Array.isArray(data.availableTools) ? data.availableTools : []);
      setWhitelistedTools(Array.isArray(data.whitelistedTools) ? data.whitelistedTools : []);
    }
  }, [isOpen, data]);

  // Update connection config when connection type changes
  useEffect(() => {
    if (connectionType === "stdio") {
      setConnectionConfig({
        command: stdioCommand,
        args: stdioArgs ? stdioArgs.split(",").map((arg) => arg.trim()).filter(Boolean) : undefined,
        env: parseJsonSafely(stdioEnv, {}),
      });
    } else {
      const cfg: HTTPConnectionConfig = {
        url: httpUrl,
        auth_type: authType,
        timeout: httpTimeout ? parseInt(httpTimeout, 10) : undefined,
        headers: parseJsonSafely(httpHeaders, {}),
      };
      if (authType === "api_key") {
        cfg.api_key = httpApiKey || undefined;
      } else if (authType === "oauth2") {
        cfg.oauth2_flow = "client_credentials";
        cfg.oauth2_client_id = oauth2ClientId || undefined;
        cfg.oauth2_client_secret = oauth2ClientSecret || undefined;
        if (oauth2DiscoveryUrl.trim()) {
          cfg.oauth2_issuer_url = oauth2DiscoveryUrl.trim();
          cfg.oauth2_token_url = undefined;
        }
        cfg.oauth2_scopes = oauth2Scopes
          ? oauth2Scopes.split(/\s+/).filter(Boolean)
          : undefined;
        cfg.oauth2_audience = oauth2Audience.trim() ? oauth2Audience.trim() : undefined;
      }
      setConnectionConfig(cfg);
    }
  }, [
    connectionType, stdioCommand, stdioArgs, stdioEnv,
    httpUrl, authType, httpApiKey,
    oauth2ClientId, oauth2ClientSecret, oauth2DiscoveryUrl, oauth2Scopes, oauth2Audience,
    httpTimeout, httpHeaders,
  ]);

  const parseJsonSafely = (jsonString: string, defaultValue: Record<string, string>): Record<string, string> => {
    try {
      const parsed = JSON.parse(jsonString);
      if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
        // Convert all values to strings
        const result: Record<string, string> = {};
        for (const [key, value] of Object.entries(parsed)) {
          result[key] = String(value);
        }
        return result;
      }
      return defaultValue;
    } catch {
      return defaultValue;
    }
  };

  const handleSave = () => {
    // Validate based on connection type
    if (connectionType === "stdio") {
      if (!stdioCommand.trim()) {
        toast.error("Command is required for STDIO connections");
        return;
      }
    } else {
      if (!httpUrl.trim()) {
        toast.error("Server URL is required for HTTP/SSE connections");
        return;
      }
      if (authType === "oauth2") {
        if (!oauth2ClientId.trim() || !oauth2ClientSecret.trim()) {
          toast.error("OAuth2 requires Client ID and Client Secret");
          return;
        }
        if (!oauth2DiscoveryUrl.trim()) {
          toast.error("OAuth2 requires an OIDC issuer URL (…/.well-known/openid-configuration)");
          return;
        }
      }
    }

    // Validate JSON fields
    if (connectionType === "stdio") {
      try {
        JSON.parse(stdioEnv);
      } catch {
        toast.error("Invalid JSON in environment variables");
        return;
      }
    } else {
      try {
        JSON.parse(httpHeaders);
      } catch {
        toast.error("Invalid JSON in headers");
        return;
      }
    }

    onUpdate(merged);
    onClose();
  };

  const handleDiscoverTools = async () => {
    if (connectionType === "stdio") {
      toast.error("Tool discovery is not available for STDIO connections. Tools will be discovered automatically when the workflow runs.");
      return;
    }

    if (!httpUrl.trim()) {
      toast.error("Please enter a server URL first");
      return;
    }

    setIsLoadingTools(true);
    try {
      // Use the new connection config format
      const tools = await discoverMCPTools(
        connectionType,
        connectionConfig as HTTPConnectionConfig
      );
      setAvailableTools(tools);

      // Keep only whitelisted tools that still exist in the new list
      setWhitelistedTools((prev) =>
        prev.filter((toolName) =>
          tools.some((tool) => tool.name === toolName)
        )
      );

      if (tools.length === 0) {
        toast.success("No tools found on the MCP server");
      } else {
        toast.success(`Discovered ${tools.length} tool(s)`);
      }
    } catch (error) {
      toast.error("Failed to fetch tools from MCP server");
      console.error("Error discovering tools:", error);
    } finally {
      setIsLoadingTools(false);
    }
  };

  const toggleTool = (toolName: string) => {
    setWhitelistedTools((prev) =>
      prev.includes(toolName)
        ? prev.filter((name) => name !== toolName)
        : [...prev, toolName]
    );
  };

  const selectAllTools = () => {
    setWhitelistedTools(availableTools.map((tool) => tool.name));
  };

  const deselectAllTools = () => {
    setWhitelistedTools([]);
  };

  return (
    <NodeConfigPanel
      isOpen={isOpen}
      onClose={onClose}
      footer={
        <>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={handleSave}>
            <Save className="h-4 w-4 mr-2" />
            Save Changes
          </Button>
        </>
      }
      {...props}
      data={merged}
    >
      <div className="space-y-2">
        <Label htmlFor="name">Node Name</Label>
        <RichInput
          id="name"
          value={values.name}
          onChange={(e) => setField("name", e.target.value)}
          placeholder="MCP Server"
          className="w-full"
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="description">Description</Label>
        <RichTextarea
          id="description"
          size="description"
          value={values.description}
          onChange={(e) => setField("description", e.target.value)}
          placeholder="MCP server tool connector"
          className="w-full"
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="connectionType">Connection Type</Label>
        <Select
          value={connectionType}
          onValueChange={(value) => setConnectionType(value as MCPConnectionType)}
        >
          <SelectTrigger id="connectionType">
            <SelectValue placeholder="Select connection type" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="http">HTTP</SelectItem>
            <SelectItem value="sse">SSE (Server-Sent Events)</SelectItem>
            <SelectItem value="stdio">STDIO (Local Process)</SelectItem>
          </SelectContent>
        </Select>
        <div className="text-xs text-muted-foreground break-words">
          {connectionType === "stdio" && "Run a local MCP server as a child process"}
          {connectionType === "sse" && "Connect to a remote MCP server using Server-Sent Events"}
          {connectionType === "http" && "Connect to a remote MCP server using standard HTTP"}
        </div>
      </div>

      {connectionType === "stdio" ? (
        <>
          <div className="space-y-2" data-field="command">
            <Label htmlFor="stdioCommand">Command *</Label>
            <DraggableInput
              id="stdioCommand"
              value={stdioCommand}
              onChange={(e) => setStdioCommand(e.target.value)}
              placeholder="python"
              className="w-full"
            />
            <div className="text-xs text-muted-foreground break-words">
              Command to run the MCP server (e.g., "python", "node", "/usr/bin/mcp-server")
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="stdioArgs">Arguments (comma-separated)</Label>
            <DraggableInput
              id="stdioArgs"
              value={stdioArgs}
              onChange={(e) => setStdioArgs(e.target.value)}
              placeholder="-m, mcp_server"
              className="w-full"
            />
            <div className="text-xs text-muted-foreground break-words">
              Command arguments separated by commas (e.g., "-m", "mcp_server")
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="stdioEnv">Environment Variables (JSON)</Label>
            <RichTextarea
              id="stdioEnv"
              value={stdioEnv}
              onChange={(e) => setStdioEnv(e.target.value)}
              placeholder='{"API_KEY": "secret"}'
              className="w-full font-mono text-sm"
              size="description"
            />
            <div className="text-xs text-muted-foreground break-words">
              Environment variables as JSON object (e.g., {"{"}"API_KEY": "secret"{"}"})
            </div>
          </div>
        </>
      ) : (
        <>
          <div className="space-y-2" data-field="url">
            <Label htmlFor="httpUrl">MCP Server URL *</Label>
            <DraggableInput
              id="httpUrl"
              value={httpUrl}
              onChange={(e) => setHttpUrl(e.target.value)}
              placeholder="https://mcp-server.example.com"
              className="w-full"
            />
            <div className="text-xs text-muted-foreground break-words">
              {connectionType === "sse"
                ? "Enter the SSE endpoint URL of your MCP server"
                : "Enter the URL of your MCP server"}
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="authType">Authentication</Label>
            <Select
              value={authType}
              onValueChange={(value) => setAuthType(value as MCPAuthType)}
            >
              <SelectTrigger id="authType">
                <SelectValue placeholder="Select auth type" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="api_key">API Key</SelectItem>
                <SelectItem value="oauth2">OAuth 2.0 / OIDC (client credentials)</SelectItem>
                <SelectItem value="none">None</SelectItem>
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground break-words">
              {authType === "api_key" &&
                "Static bearer secret sent to the MCP server URL above."}
              {authType === "oauth2" &&
                "Machine-to-machine: issuer URL → token endpoint, then Bearer access token to MCP."}
              {authType === "none" && "No Authorization header (only if the remote server allows it)."}
            </p>
          </div>

          {authType === "api_key" && (
            <div className="space-y-2">
              <Label htmlFor="httpApiKey">API Key</Label>
              <DraggableInput
                id="httpApiKey"
                type="password"
                value={httpApiKey}
                onChange={(e) => setHttpApiKey(e.target.value)}
                placeholder="Enter API key"
                className="w-full"
              />
              <div className="text-xs text-muted-foreground break-words">
                Sent as <code>Authorization: Bearer &lt;key&gt;</code>
              </div>
            </div>
          )}

          {authType === "oauth2" && (
            <div className="space-y-3 rounded-md border p-3">
              <p className="text-xs font-medium text-muted-foreground">
                OAuth 2.0 / OpenID Connect — client credentials (outbound)
              </p>
              <p className="text-xs text-muted-foreground -mt-2 break-words">
                Genassist fetches <code className="text-xs">token_endpoint</code> from the discovery document
                whenever it needs a new access token (nothing hard-coded except your issuer URL). This differs
                from <em>MCP Servers</em> in Settings, which define how <strong>this app&apos;s</strong> hosted
                MCP endpoints <strong>validate</strong> inbound JWTs.
              </p>

              <div
                className="rounded-md border border-border bg-muted/90 px-3 py-2.5 text-xs text-muted-foreground"
                role="region"
                aria-label="OIDC fields reference"
              >
                <p className="font-semibold text-foreground mb-2">Typical OIDC client-credentials setup</p>
                <dl className="space-y-1.5">
                  <div className="flex flex-col sm:flex-row sm:gap-2">
                    <dt className="shrink-0 text-muted-foreground sm:w-32">Issuer URL</dt>
                    <dd className="font-mono text-[11px] text-foreground break-all">
                      …/.well-known/openid-configuration
                    </dd>
                  </div>
                  <div className="flex flex-col sm:flex-row sm:gap-2">
                    <dt className="shrink-0 text-muted-foreground sm:w-32">Client ID</dt>
                    <dd className="text-foreground">M2M / service client at your IdP</dd>
                  </div>
                  <div className="flex flex-col sm:flex-row sm:gap-2">
                    <dt className="shrink-0 text-muted-foreground sm:w-32">Client secret</dt>
                    <dd className="text-foreground">Matching secret for the client</dd>
                  </div>
                  <div className="flex flex-col sm:flex-row sm:gap-2">
                    <dt className="shrink-0 text-muted-foreground sm:w-32">Scope</dt>
                    <dd className="font-mono text-[11px] text-foreground">e.g. openid mcp</dd>
                  </div>
                </dl>
              </div>

              <div className="space-y-2" data-field="oauth2_issuer_url">
                <Label htmlFor="oauth2DiscoveryUrl">OIDC issuer URL *</Label>
                <DraggableInput
                  id="oauth2DiscoveryUrl"
                  value={oauth2DiscoveryUrl}
                  onChange={(e) => setOauth2DiscoveryUrl(e.target.value)}
                  placeholder="http://localhost:8000/.well-known/openid-configuration"
                  className="w-full"
                />
                <div className="text-xs text-muted-foreground break-words">
                  Full URL to <code className="text-xs">openid-configuration</code> — client id, secret, and
                  scopes below are sent to the discovered token endpoint.
                </div>
              </div>

              <div className="space-y-2" data-field="oauth2_client_id">
                <Label htmlFor="oauth2ClientId">Client ID *</Label>
                <DraggableInput
                  id="oauth2ClientId"
                  value={oauth2ClientId}
                  onChange={(e) => setOauth2ClientId(e.target.value)}
                  placeholder="service-account"
                  className="w-full"
                />
              </div>

              <div className="space-y-2" data-field="oauth2_client_secret">
                <Label htmlFor="oauth2ClientSecret">Client Secret *</Label>
                <DraggableInput
                  id="oauth2ClientSecret"
                  type="password"
                  value={oauth2ClientSecret}
                  onChange={(e) => setOauth2ClientSecret(e.target.value)}
                  placeholder="service-secret"
                  className="w-full"
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="oauth2Scopes">Scope</Label>
                <DraggableInput
                  id="oauth2Scopes"
                  value={oauth2Scopes}
                  onChange={(e) => setOauth2Scopes(e.target.value)}
                  placeholder="openid mcp"
                  className="w-full"
                />
                <div className="text-xs text-muted-foreground break-words">
                  Space-separated; sent as the <code className="text-xs">scope</code> parameter on the token
                  request. Many MCP / OIDC setups use something like{" "}
                  <code className="text-xs">openid mcp</code>.
                </div>
              </div>

              <div className="space-y-2">
                <Label htmlFor="oauth2Audience">Audience</Label>
                <DraggableInput
                  id="oauth2Audience"
                  value={oauth2Audience}
                  onChange={(e) => setOauth2Audience(e.target.value)}
                  placeholder="https://api.example.com"
                  className="w-full"
                />
                <div className="text-xs text-muted-foreground break-words">
                  Optional. Some providers require an <code className="text-xs">audience</code> parameter on
                  the token request (e.g., Auth0). Leave empty if your IdP does not use it.
                </div>
              </div>
            </div>
          )}

          <div className="space-y-2">
            <Label htmlFor="httpTimeout">Timeout (seconds)</Label>
            <RichInput
              id="httpTimeout"
              type="number"
              value={httpTimeout}
              onChange={(e) => setHttpTimeout(e.target.value)}
              placeholder="30"
              className="w-full"
              min="1"
            />
            <div className="text-xs text-muted-foreground break-words">
              Request timeout in seconds (default: 30)
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="httpHeaders">Custom Headers (JSON)</Label>
            <RichTextarea
              id="httpHeaders"
              value={httpHeaders}
              onChange={(e) => setHttpHeaders(e.target.value)}
              placeholder='{"X-Custom-Header": "value"}'
              className="w-full font-mono text-sm"
              size="description"
            />
            <div className="text-xs text-muted-foreground break-words">
              Custom HTTP headers as JSON object (e.g., {"{"}"X-Custom-Header": "value"{"}"})
            </div>
          </div>
        </>
      )}

      <div className="space-y-2" data-field="whitelistedTools">
        <div className="flex justify-between items-center">
          <Label>Available Tools</Label>
          <Button
            size="sm"
            variant="outline"
            onClick={handleDiscoverTools}
            disabled={isLoadingTools || connectionType === "stdio" || !httpUrl.trim()}
          >
            <RefreshCw
              className={`h-3 w-3 mr-1 ${isLoadingTools ? "animate-spin" : ""}`}
            />
            Discover Tools
          </Button>
        </div>
        {connectionType === "stdio" && (
          <div className="text-xs text-muted-foreground mb-2">
            Tools will be discovered automatically when the workflow runs for STDIO connections.
          </div>
        )}
        {availableTools.length > 0 && (
          <div className="flex gap-2 mb-2">
            <Button
              size="sm"
              variant="outline"
              onClick={selectAllTools}
              className="text-xs"
            >
              Select All
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={deselectAllTools}
              className="text-xs"
            >
              Deselect All
            </Button>
          </div>
        )}
        <ScrollArea className="h-60 border rounded-md p-2 w-full">
          {availableTools.length === 0 ? (
            <div className="text-sm text-muted-foreground text-center py-4">
              {connectionType === "stdio"
                ? "Tools will be discovered automatically when the workflow runs"
                : connectionType === "sse"
                ? "Enter a server URL and click 'Discover Tools' to fetch available tools"
                : httpUrl.trim()
                ? "Click 'Discover Tools' to fetch available tools from the MCP server"
                : "Enter a server URL and click 'Discover Tools' to fetch available tools"}
            </div>
          ) : (
            <div className="space-y-2">
              {availableTools.map((tool) => (
                <div
                  key={tool.name}
                  className="flex items-start space-x-2 w-full p-2 hover:bg-muted rounded"
                >
                  <Checkbox
                    id={`tool-${tool.name}`}
                    checked={whitelistedTools.includes(tool.name)}
                    onCheckedChange={() => toggleTool(tool.name)}
                    className="mt-1"
                  />
                  <div className="flex-1 min-w-0">
                    <Label
                      htmlFor={`tool-${tool.name}`}
                      className="text-sm font-medium cursor-pointer block"
                    >
                      {tool.name}
                    </Label>
                    {tool.description && (
                      <p className="text-xs text-muted-foreground mt-1 break-words">
                        {tool.description}
                      </p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </ScrollArea>
        <p className="text-xs text-muted-foreground break-words">
          Select which tools to expose to your agent. Only whitelisted tools will
          be available for the agent to use.
        </p>
      </div>
    </NodeConfigPanel>
  );
};
