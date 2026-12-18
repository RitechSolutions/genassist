import { useEffect, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/label";
import { Textarea } from "@/components/ui/textarea";
import { Switch } from "@/components/switch";
import { Checkbox } from "@/components/checkbox";
import { Button } from "@/components/button";
import { toast } from "react-hot-toast";
import { X, Plus, Copy, Check, RefreshCw, AlertTriangle } from "lucide-react";
import {
  MCPServer,
  MCPServerAuthType,
  MCPServerCreatePayload,
  MCPServerUpdatePayload,
  MCPServerWorkflow,
} from "@/interfaces/mcp-server.interface";
import { createMCPServer, updateMCPServer } from "@/services/mcpServer";
import { getAllWorkflows } from "@/services/workflows";
import { Workflow } from "@/interfaces/workflow.interface";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { extractInboundOAuthHintsFromJwt } from "@/helpers/mcpOauthInboundJwt";
import { extractErrorMessage } from "@/helpers/apiError";
import { CRUDDialog, CRUDForm } from "@/components/ui/crud-dialog";
import { BUILTIN_TOOL_GROUPS } from "../constants";

interface Props {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onServerSaved?: () => void;
  onServerUpdated?: (server: MCPServer) => void;
  mode?: "create" | "edit";
  serverToEdit?: MCPServer | null;
}

type MCPServerFormValues = {
  name: string;
  authType: MCPServerAuthType;
  apiKey: string;
  oauth2ClientId: string;
  oauth2ClientSecret: string;
  oauth2IssuerUrl: string;
  oauth2Scope: string;
  oauth2Audience: string;
  description: string;
  isActive: boolean;
  builtinTools: string[];
};

export function MCPServerDialog({
  isOpen,
  onOpenChange,
  onServerSaved,
  onServerUpdated,
  mode = "create",
  serverToEdit,
}: Props) {
  // Fetched options + dynamic list + one-shot UI state live in the component body
  // and are referenced by the render prop / handlers through closure. The scalar
  // form fields are owned by CRUDDialog (see `values` / `setField`).
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [selectedWorkflows, setSelectedWorkflows] = useState<MCPServerWorkflow[]>([]);
  const [isLoadingWorkflows, setIsLoadingWorkflows] = useState(false);
  const [isApiKeyGenerated, setIsApiKeyGenerated] = useState(false);
  const [isApiKeyCopied, setIsApiKeyCopied] = useState(false);
  /** Paste JWT to fill issuer URL / scope hints (client-side only; never submitted). */
  const [sampleJwtPaste, setSampleJwtPaste] = useState("");

  // Mirror of the CRUDDialog form controller so body-level handlers (which run
  // after render) can read/write the current form values.
  const formRef = useRef<CRUDForm<MCPServerFormValues> | null>(null);

  useEffect(() => {
    if (isOpen) {
      const fetchWorkflows = async () => {
        setIsLoadingWorkflows(true);
        try {
          const workflowsData = await getAllWorkflows();
          setWorkflows(workflowsData);
        } catch (error) {
          toast.error("Failed to load workflows");
        } finally {
          setIsLoadingWorkflows(false);
        }
      };

      fetchWorkflows();

      if (mode === "edit" && serverToEdit) {
        setSelectedWorkflows(serverToEdit.workflows || []);
        setIsApiKeyGenerated(false);
        setIsApiKeyCopied(false);
      } else {
        setSelectedWorkflows([]);
        setIsApiKeyGenerated(false);
        setIsApiKeyCopied(false);
      }
    }
  }, [isOpen, mode, serverToEdit]);

  const generateApiKey = () => {
    // Generate a cryptographically secure random API key
    // Format: mcp_ followed by 32 random hex characters
    const array = new Uint8Array(16);
    crypto.getRandomValues(array);
    const hexString = Array.from(array, byte => byte.toString(16).padStart(2, '0')).join('');
    const newApiKey = `mcp_${hexString}`;
    formRef.current?.setField("apiKey", newApiKey);
    setIsApiKeyGenerated(true);
    setIsApiKeyCopied(false);
    // Auto-copy to clipboard
    copyApiKeyToClipboard(newApiKey);
  };

  const copyApiKeyToClipboard = async (keyToCopy?: string) => {
    const key = keyToCopy || formRef.current?.values.apiKey || "";
    if (!key) return;

    try {
      await navigator.clipboard.writeText(key);
      setIsApiKeyCopied(true);
      toast.success("API key copied to clipboard");
      setTimeout(() => setIsApiKeyCopied(false), 3000);
    } catch (error) {
      toast.error("Failed to copy API key");
    }
  };

  const addWorkflow = (workflowId: string) => {
    const workflow = workflows.find((w) => w.id === workflowId);
    if (!workflow) return;

    // Check if already added
    if (selectedWorkflows.some((w) => w.workflow_id === workflowId)) {
      toast.error("Workflow already added");
      return;
    }

    setSelectedWorkflows([
      ...selectedWorkflows,
      {
        workflow_id: workflowId,
        tool_name: workflow.name.toLowerCase().replace(/\s+/g, "_"),
        tool_description: workflow.description || `Execute ${workflow.name} workflow`,
      },
    ]);
  };

  const removeWorkflow = (workflowId: string) => {
    setSelectedWorkflows(selectedWorkflows.filter((w) => w.workflow_id !== workflowId));
  };

  const updateWorkflowToolName = (workflowId: string, toolName: string) => {
    setSelectedWorkflows(
      selectedWorkflows.map((w) =>
        w.workflow_id === workflowId ? { ...w, tool_name: toolName } : w
      )
    );
  };

  const updateWorkflowToolDescription = (
    workflowId: string,
    toolDescription: string
  ) => {
    setSelectedWorkflows(
      selectedWorkflows.map((w) =>
        w.workflow_id === workflowId
          ? { ...w, tool_description: toolDescription }
          : w
      )
    );
  };

  const availableWorkflows = workflows.filter(
    (w) => !selectedWorkflows.some((sw) => sw.workflow_id === w.id)
  );

  const handleDialogClose = (open: boolean) => {
    if (
      !open &&
      isApiKeyGenerated &&
      !isApiKeyCopied &&
      (formRef.current?.values.apiKey ?? "")
    ) {
      // Warn user if they're closing without copying
      const confirmed = window.confirm(
        "You haven't copied the API key yet. This key can only be viewed once. Are you sure you want to close without copying it?"
      );
      if (!confirmed) {
        return;
      }
    }
    // Reset states when closing
    if (!open) {
      setIsApiKeyGenerated(false);
      setIsApiKeyCopied(false);
      setSampleJwtPaste("");
    }
    onOpenChange(open);
  };

  const applyOAuthHintsFromSampleJwt = () => {
    const hints = extractInboundOAuthHintsFromJwt(sampleJwtPaste);
    if (!hints) {
      toast.error(
        "Could not read that token. Paste a JWT access token (three segments separated by dots)."
      );
      return;
    }
    const clientIdWasEmpty = !(formRef.current?.values.oauth2ClientId ?? "").trim();
    formRef.current?.setField("oauth2IssuerUrl", hints.issuerUrl);
    if (hints.scopeHint) {
      formRef.current?.setField("oauth2Scope", hints.scopeHint);
    }
    if (hints.clientIdHint && clientIdWasEmpty) {
      formRef.current?.setField("oauth2ClientId", hints.clientIdHint);
    }
    const filled = ["Issuer URL"];
    if (hints.scopeHint) filled.push("Scope");
    if (hints.clientIdHint && clientIdWasEmpty) filled.push("Client ID");
    toast.success(`Updated ${filled.join(", ")} from token (parsed in your browser only).`);
  };

  return (
    <CRUDDialog<MCPServerFormValues>
      open={isOpen}
      onOpenChange={handleDialogClose}
      mode={mode}
      maxWidth="700px"
      resetKey={serverToEdit?.id ?? null}
      closeOnSuccess={false}
      initialValues={{
        name: "",
        authType: "api_key",
        apiKey: "",
        oauth2ClientId: "",
        oauth2ClientSecret: "",
        oauth2IssuerUrl: "",
        oauth2Scope: "",
        oauth2Audience: "",
        description: "",
        isActive: true,
        builtinTools: [],
      }}
      editValues={
        serverToEdit
          ? {
              name: serverToEdit.name,
              authType: serverToEdit.auth_type === "oauth2" ? "oauth2" : "api_key",
              // Don't show existing API key / secret for security
              apiKey: "",
              oauth2ClientSecret: "",
              oauth2ClientId:
                typeof serverToEdit.auth_values?.oauth2_client_id === "string"
                  ? serverToEdit.auth_values.oauth2_client_id
                  : "",
              oauth2IssuerUrl:
                typeof serverToEdit.auth_values?.oauth2_issuer_url === "string"
                  ? serverToEdit.auth_values.oauth2_issuer_url.trim()
                  : "",
              oauth2Scope:
                typeof serverToEdit.auth_values?.oauth2_scope === "string"
                  ? serverToEdit.auth_values.oauth2_scope
                  : "",
              oauth2Audience:
                typeof serverToEdit.auth_values?.oauth2_audience === "string"
                  ? serverToEdit.auth_values.oauth2_audience.trim()
                  : "",
              description: serverToEdit.description || "",
              isActive: serverToEdit.is_active === 1,
              builtinTools: serverToEdit.builtin_tools,
            }
          : null
      }
      title={{ create: "Add New MCP Server", edit: "Edit MCP Server" }}
      successMessage={{
        create: "MCP server created successfully.",
        edit: "MCP server updated successfully.",
      }}
      errorMessage={(err, m) => {
        const data = (
          err as {
            response?: { data?: { error_key?: unknown; error_detail?: unknown } };
          } | null
        )?.response?.data;
        const detail =
          data?.error_key === "API_KEY_NAME_EXISTS" && !data.error_detail
            ? "A server with this name already exists."
            : extractErrorMessage(err, "");
        return `Failed to ${m} MCP server${detail ? `: ${detail}` : "."}`;
      }}
      validate={(values) => {
        const missingFields: string[] = [];
        if (!values.name.trim()) missingFields.push("Name");
        if (mode === "create" && values.authType === "api_key" && !values.apiKey.trim()) {
          missingFields.push("API Key");
        }
        if (mode === "create" && values.authType === "oauth2") {
          if (!values.oauth2ClientId.trim()) missingFields.push("OAuth Client ID");
          if (!values.oauth2ClientSecret.trim()) missingFields.push("OAuth Client Secret");
          if (!values.oauth2IssuerUrl.trim()) {
            missingFields.push("OIDC issuer URL");
          }
        }
        if (mode === "edit" && serverToEdit) {
          const prevAuth: MCPServerAuthType =
            serverToEdit.auth_type === "oauth2" ? "oauth2" : "api_key";
          if (values.authType === "oauth2" && prevAuth !== "oauth2") {
            if (!values.oauth2ClientId.trim()) missingFields.push("OAuth Client ID");
            if (!values.oauth2ClientSecret.trim()) missingFields.push("OAuth Client Secret");
            if (!values.oauth2IssuerUrl.trim()) {
              missingFields.push("OIDC issuer URL");
            }
          }
          if (values.authType === "api_key" && prevAuth !== "api_key") {
            if (!values.apiKey.trim()) missingFields.push("API Key");
          }
        }
        if (selectedWorkflows.length === 0 && values.builtinTools.length === 0)
          missingFields.push("At least one workflow or built-in tool");

        if (missingFields.length > 0) {
          if (missingFields.length === 1) {
            toast.error(`${missingFields[0]} is required.`);
          } else {
            toast.error(`Please provide: ${missingFields.join(", ")}.`);
          }
          return { name: "invalid" };
        }

        // Validate all workflows have tool names and descriptions
        const invalidWorkflows = selectedWorkflows.filter(
          (w) => !w.tool_name.trim() || !w.tool_description.trim()
        );
        if (invalidWorkflows.length > 0) {
          toast.error("All workflows must have a tool name and description.");
          return { name: "invalid" };
        }

        return null;
      }}
      onSubmit={async (values, { mode: m }) => {
        if (m === "create") {
          const payload: MCPServerCreatePayload = {
            name: values.name,
            auth_type: values.authType,
            description: values.description || undefined,
            is_active: values.isActive ? 1 : 0,
            workflows: selectedWorkflows,
            builtin_tools: values.builtinTools,
            ...(values.authType === "api_key"
              ? { api_key: values.apiKey }
              : {
                  oauth2_client_id: values.oauth2ClientId.trim(),
                  oauth2_client_secret: values.oauth2ClientSecret.trim(),
                  oauth2_issuer_url: values.oauth2IssuerUrl.trim(),
                  ...(values.oauth2Scope.trim()
                    ? { oauth2_scope: values.oauth2Scope.trim() }
                    : {}),
                  ...(values.oauth2Audience.trim()
                    ? { oauth2_audience: values.oauth2Audience.trim() }
                    : {}),
                }),
          };
          await createMCPServer(payload);
          // Reset API key state after saving
          setIsApiKeyGenerated(false);
          setIsApiKeyCopied(false);
          onServerSaved?.();
          onOpenChange(false);
        } else {
          if (!serverToEdit) {
            throw new Error("MCP server is required for update.");
          }
          const updatePayload: MCPServerUpdatePayload = {};

          if (values.name !== serverToEdit.name) updatePayload.name = values.name;
          if (
            (values.description || undefined) !==
            (serverToEdit.description || undefined)
          )
            updatePayload.description = values.description || undefined;
          if ((values.isActive ? 1 : 0) !== serverToEdit.is_active)
            updatePayload.is_active = values.isActive ? 1 : 0;

          const prevAuth: MCPServerAuthType =
            serverToEdit.auth_type === "oauth2" ? "oauth2" : "api_key";
          if (values.authType !== prevAuth) {
            updatePayload.auth_type = values.authType;
          }
          if (values.authType === "api_key" && values.apiKey.trim())
            updatePayload.api_key = values.apiKey;
          if (values.authType === "oauth2") {
            const prevAv = serverToEdit.auth_values ?? {};
            const prevIss =
              typeof prevAv.oauth2_issuer_url === "string"
                ? prevAv.oauth2_issuer_url.trim()
                : "";
            if (values.oauth2IssuerUrl.trim() !== prevIss.trim()) {
              updatePayload.oauth2_issuer_url = values.oauth2IssuerUrl.trim();
            }
            const prevScope =
              typeof prevAv.oauth2_scope === "string" ? prevAv.oauth2_scope.trim() : "";
            const nextScope = values.oauth2Scope.trim();
            if (nextScope !== prevScope) {
              updatePayload.oauth2_scope = nextScope || "";
            }
            const prevAudience =
              typeof prevAv.oauth2_audience === "string"
                ? prevAv.oauth2_audience.trim()
                : "";
            const nextAudience = values.oauth2Audience.trim();
            if (nextAudience !== prevAudience) {
              updatePayload.oauth2_audience = nextAudience || "";
            }
            const prevCid =
              typeof prevAv.oauth2_client_id === "string" ? prevAv.oauth2_client_id : "";
            if (
              values.oauth2ClientId.trim() &&
              values.oauth2ClientId.trim() !== prevCid.trim()
            ) {
              updatePayload.oauth2_client_id = values.oauth2ClientId.trim();
            }
            if (values.oauth2ClientSecret.trim()) {
              updatePayload.oauth2_client_secret = values.oauth2ClientSecret.trim();
            }
          }

          const workflowsChanged =
            selectedWorkflows.length !== (serverToEdit.workflows || []).length ||
            selectedWorkflows.some((sw) => {
              const orig = (serverToEdit.workflows || []).find(
                (w) => w.workflow_id === sw.workflow_id
              );
              return (
                !orig ||
                orig.tool_name !== sw.tool_name ||
                orig.tool_description !== sw.tool_description
              );
            });
          if (workflowsChanged) updatePayload.workflows = selectedWorkflows;

          const prevBuiltinTools = serverToEdit.builtin_tools;
          if (
            values.builtinTools.length !== prevBuiltinTools.length ||
            values.builtinTools.some((group) => !prevBuiltinTools.includes(group))
          )
            updatePayload.builtin_tools = values.builtinTools;

          const updated = await updateMCPServer(serverToEdit.id, updatePayload);

          onServerUpdated?.(updated);

          onOpenChange(false);
        }
      }}
      footer={(form) => (
        <div className="flex justify-end gap-3 w-full">
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={form.isSubmitting}
          >
            Cancel
          </Button>
          <Button type="submit" disabled={form.isSubmitting}>
            {form.isSubmitting
              ? "Saving..."
              : form.mode === "create"
              ? "Create MCP Server"
              : "Update MCP Server"}
          </Button>
        </div>
      )}
    >
      {(form) => {
        formRef.current = form;
        const { values, setField, isSubmitting } = form;
        return (
          <div className="grid gap-4 pb-4">
            <div>
              <Label htmlFor="name">Name *</Label>
              <Input
                id="name"
                value={values.name}
                onChange={(e) => setField("name", e.target.value)}
                placeholder="My MCP Server"
              />
            </div>

            <div>
              <Label htmlFor="auth-type">Authentication *</Label>
              <Select
                value={values.authType}
                onValueChange={(v) => setField("authType", v as MCPServerAuthType)}
                disabled={isSubmitting}
              >
                <SelectTrigger id="auth-type" className="w-full mt-1">
                  <SelectValue placeholder="Select method" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="api_key">API key</SelectItem>
                  <SelectItem value="oauth2">OAuth 2.0 / OIDC — inbound JWT (discovery)</SelectItem>
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground mt-1">
                {values.authType === "api_key"
                  ? `MCP clients send Authorization: Bearer <api_key>.`
                  : `Inbound auth: callers send Authorization: Bearer <JWT access_token>. Provide the full OIDC issuer URL (…/.well-known/openid-configuration); JWKS and issuer checks use that document. Client ID must match the application id in the token (e.g. azp, client_id, appid). Optional scope (space-separated) requires matching scope/scp claims in the token.`}
              </p>
            </div>

            {values.authType === "api_key" && (
            <div>
              <div className="flex items-center justify-between mb-2">
                <Label htmlFor="api-key">
                  API Key {mode === "create" ? "*" : "(leave blank to keep existing)"}
                </Label>
                {mode === "create" && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={generateApiKey}
                    className="h-7 text-xs"
                  >
                    <RefreshCw className="h-3 w-3 mr-1" />
                    Generate
                  </Button>
                )}
              </div>

              {isApiKeyGenerated && (
                <div className="mb-3 p-3 bg-yellow-50 border border-yellow-200 dark:bg-yellow-500/15 dark:border-yellow-500/30 rounded-md">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="h-4 w-4 text-yellow-600 dark:text-yellow-400 mt-0.5 flex-shrink-0" />
                    <div className="flex-1">
                      <p className="text-xs font-medium text-yellow-800 dark:text-yellow-400 mb-1">
                        Important: Copy this API key now
                      </p>
                      <p className="text-xs text-yellow-700 dark:text-yellow-400">
                        This API key can only be viewed once. Make sure to copy and save it securely before continuing.
                      </p>
                    </div>
                  </div>
                </div>
              )}

              <div className="flex items-center gap-2">
                <Input
                  id="api-key"
                  type={isApiKeyGenerated ? "text" : "password"}
                  value={values.apiKey}
                  onChange={(e) => {
                    setField("apiKey", e.target.value);
                    setIsApiKeyGenerated(false);
                    setIsApiKeyCopied(false);
                  }}
                  placeholder={mode === "edit" ? "Enter new API key or leave blank" : "Click Generate or enter API key"}
                  className={isApiKeyGenerated ? "font-mono text-sm" : ""}
                  readOnly={isApiKeyGenerated}
                />
                {values.apiKey && (
                  <Button
                    type="button"
                    variant="outline"
                    size="icon"
                    className="h-10 w-10 flex-shrink-0"
                    onClick={() => copyApiKeyToClipboard()}
                    title="Copy API key"
                  >
                    {isApiKeyCopied ? (
                      <Check className="h-4 w-4 text-green-600 dark:text-green-400" />
                    ) : (
                      <Copy className="h-4 w-4" />
                    )}
                  </Button>
                )}
              </div>
              <p className="text-xs text-muted-foreground mt-1">
                {isApiKeyGenerated
                  ? "API key generated. Copy it now - you won't be able to see it again after saving."
                  : "API key for authenticating MCP client requests"}
              </p>
            </div>
            )}

            {values.authType === "oauth2" && (
              <div className="space-y-3 rounded-md border p-3">
                <p className="text-xs font-medium text-muted-foreground">
                  OAuth 2.0 + OpenID Connect — inbound JWT validation
                </p>
                <p className="text-xs text-muted-foreground -mt-2">
                  This form configures how Genassist <strong>verifies</strong> tokens clients send to{" "}
                  <strong>this</strong> hosted MCP server. It is not used to fetch tokens (that is the workflow
                  MCP node when it calls an external server).
                </p>

                <div
                  className="rounded-md border border-border bg-muted/90 px-3 py-2.5 text-xs text-muted-foreground"
                  role="region"
                  aria-label="Inbound OIDC fields reference"
                >
                  <p className="font-semibold text-foreground mb-2">Hosted MCP — OIDC discovery configuration</p>
                  <dl className="space-y-1.5">
                    <div className="flex flex-col sm:flex-row sm:gap-2">
                      <dt className="shrink-0 text-muted-foreground sm:w-32">Issuer URL</dt>
                      <dd className="font-mono text-[11px] text-foreground break-all">
                        …/.well-known/openid-configuration
                      </dd>
                    </div>
                    <div className="flex flex-col sm:flex-row sm:gap-2">
                      <dt className="shrink-0 text-muted-foreground sm:w-32">Client ID</dt>
                      <dd className="text-foreground">Must match the app id embedded in callers&apos; JWTs</dd>
                    </div>
                    <div className="flex flex-col sm:flex-row sm:gap-2">
                      <dt className="shrink-0 text-muted-foreground sm:w-32">Client secret</dt>
                      <dd className="text-foreground">Stored encrypted (aligned with your IdP registration)</dd>
                    </div>
                    <div className="flex flex-col sm:flex-row sm:gap-2">
                      <dt className="shrink-0 text-muted-foreground sm:w-32">Scope</dt>
                      <dd className="text-foreground">
                        Optional — if set, JWT <code className="text-[10px]">scope</code> /{" "}
                        <code className="text-[10px]">scp</code> must include these values
                      </dd>
                    </div>
                  </dl>
                </div>

                <details className="rounded-md border border-dashed border-amber-200/80 bg-amber-50/50 dark:border-amber-500/30 dark:bg-amber-500/15 p-3 text-xs text-muted-foreground">
                  <summary className="cursor-pointer font-medium text-foreground select-none">
                    Don&apos;t know the issuer URL yet?
                  </summary>
                  <div className="mt-3 space-y-3">
                    <p>
                      <strong>Issuer URL</strong> is the full address of your IdP&apos;s OpenID
                      configuration document (usually ends in{" "}
                      <code className="text-xs">/.well-known/openid-configuration</code>). You do not need to
                      copy it from a portal first: obtain any <strong>access token</strong> from the same M2M
                      application (client credentials in Postman, <code className="text-xs">az login</code>,
                      etc.), paste it below, and click <strong>Fill fields from token</strong>. Only the payload
                      is decoded <strong>in your browser</strong>; the token is not sent to Genassist.
                    </p>
                    <div className="space-y-2">
                      <Label htmlFor="mcp-sample-jwt" className="text-xs">
                        Sample access token (JWT)
                      </Label>
                      <Textarea
                        id="mcp-sample-jwt"
                        value={sampleJwtPaste}
                        onChange={(e) => setSampleJwtPaste(e.target.value)}
                        placeholder="eyJhbGciOiJSUzI1NiIs..."
                        className="font-mono text-xs min-h-[72px]"
                        autoComplete="off"
                      />
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        className="w-full sm:w-auto"
                        onClick={applyOAuthHintsFromSampleJwt}
                      >
                        Fill fields from token
                      </Button>
                    </div>
                  </div>
                </details>

                {mode === "edit" && serverToEdit?.auth_type === "oauth2" && (
                  <div className="rounded-md bg-muted border border-border p-3 space-y-2 mb-1">
                    <p className="text-xs font-semibold text-foreground">
                      Current configuration (from server)
                    </p>
                    <dl className="grid gap-2 text-xs text-muted-foreground">
                      <div>
                        <dt className="text-muted-foreground font-normal">OIDC issuer URL</dt>
                        <dd className="font-mono break-all mt-0.5">
                          {values.oauth2IssuerUrl.trim() || "—"}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground font-normal">Client ID (must match token)</dt>
                        <dd className="font-mono break-all mt-0.5">
                          {values.oauth2ClientId.trim() || "—"}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground font-normal">Scope</dt>
                        <dd className="font-mono break-all mt-0.5">
                          {values.oauth2Scope.trim() ? values.oauth2Scope : "None — scope/scp not enforced"}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground font-normal">Client secret</dt>
                        <dd className="mt-0.5">
                          {serverToEdit.auth_values?.oauth2_client_secret_set
                            ? "Stored (hidden) — enter a new secret below to replace it"
                            : "Not set"}
                        </dd>
                      </div>
                    </dl>
                    <p className="text-xs text-muted-foreground pt-1 border-t border-border">
                      Edit the fields below to change values. Leave Client secret empty to keep the current
                      secret. Use the same Client ID as in your IdP; inbound JWTs are matched by hashing this id
                      (case-insensitive).
                    </p>
                  </div>
                )}

                <div className="space-y-2">
                  <Label htmlFor="oauth-discovery">OIDC issuer URL *</Label>
                  <Input
                    id="oauth-discovery"
                    value={values.oauth2IssuerUrl}
                    onChange={(e) => setField("oauth2IssuerUrl", e.target.value)}
                    placeholder="http://localhost:8000/.well-known/openid-configuration"
                    className="font-mono text-sm"
                  />
                  <p className="text-xs text-muted-foreground">
                    Full URL to the OpenID configuration document. The JWT{" "}
                    <code className="text-xs">iss</code> must match the <code className="text-xs">issuer</code>{" "}
                    field from this document. JWKS comes from <code className="text-xs">jwks_uri</code> in the
                    same JSON.
                  </p>
                </div>

                <div className="space-y-2">
                  <Label htmlFor="oauth-client-id">
                    OAuth Client ID {mode === "create" ? "*" : "(optional if unchanged)"}
                  </Label>
                  <Input
                    id="oauth-client-id"
                    value={values.oauth2ClientId}
                    onChange={(e) => setField("oauth2ClientId", e.target.value)}
                    placeholder="Application (M2M) client id — must appear in the access token"
                    className="font-mono text-sm"
                    autoComplete="off"
                  />
                  <p className="text-xs text-muted-foreground">
                    Same id you use at the IdP. The token should include it as{" "}
                    <code className="text-xs">azp</code>, <code className="text-xs">client_id</code>, or on
                    Azure often <code className="text-xs">appid</code>.
                  </p>
                </div>

                <div className="space-y-2">
                  <Label htmlFor="oauth-client-secret">
                    Client secret {mode === "create" ? "*" : "(optional if unchanged)"}
                  </Label>
                  <Input
                    id="oauth-client-secret"
                    type="password"
                    value={values.oauth2ClientSecret}
                    onChange={(e) => setField("oauth2ClientSecret", e.target.value)}
                    placeholder={
                      mode === "edit" && serverToEdit?.auth_values?.oauth2_client_secret_set
                        ? "Leave empty to keep current secret"
                        : "Client secret from your IdP app registration"
                    }
                    className="font-mono text-sm"
                    autoComplete="new-password"
                  />
                  <p className="text-xs text-muted-foreground">
                    Stored encrypted. Required when you first create an OAuth2 server. Inbound callers are
                    validated with JWKS; the secret is for management and IdP-aligned features.
                  </p>
                </div>

                <div className="space-y-2">
                  <Label htmlFor="oauth-scope">Scope</Label>
                  <Input
                    id="oauth-scope"
                    value={values.oauth2Scope}
                    onChange={(e) => setField("oauth2Scope", e.target.value)}
                    placeholder="openid mcp"
                    className="font-mono text-sm"
                  />
                  <p className="text-xs text-muted-foreground">
                    Optional. Space-separated values that must all appear in the token&apos;s{" "}
                    <code className="text-xs">scope</code> or <code className="text-xs">scp</code> claims. Leave
                    empty to skip scope checks (signature and issuer are still validated).
                  </p>
                </div>

                <div className="space-y-2">
                  <Label htmlFor="oauth-audience">Audience</Label>
                  <Input
                    id="oauth-audience"
                    value={values.oauth2Audience}
                    onChange={(e) => setField("oauth2Audience", e.target.value)}
                    placeholder="api://your-api-id, https://api.example.com"
                    className="font-mono text-sm"
                    autoComplete="off"
                  />
                  <p className="text-xs text-muted-foreground">
                    Optional. Comma-separated allowlist for JWT <code className="text-xs">aud</code>. Leave
                    empty to skip audience checks.
                  </p>
                </div>
              </div>
            )}

            <div>
              <Label htmlFor="description">Description</Label>
              <Textarea
                id="description"
                value={values.description}
                onChange={(e) => setField("description", e.target.value)}
                rows={3}
                placeholder="Optional description for this MCP server"
              />
            </div>

            <div>
              <Label>Workflows</Label>
              <p className="text-xs text-muted-foreground mb-3">
                Select workflows to expose as MCP tools. Each workflow will be available as a tool with a custom name and description.
              </p>

              {selectedWorkflows.length === 0 && availableWorkflows.length === 0 ? (
                <div className="text-sm text-muted-foreground text-center py-8 border-2 border-dashed rounded-md bg-muted">
                  <p className="mb-1">No workflows available</p>
                  <p className="text-xs">Create workflows first to expose them as MCP tools</p>
                </div>
              ) : (
                <div className="space-y-3 max-h-[400px] overflow-y-auto pr-2">
                  {selectedWorkflows.map((sw) => {
                    const workflow = workflows.find((w) => w.id === sw.workflow_id);
                    return (
                      <div
                        key={sw.workflow_id}
                        className="border rounded-lg p-4 space-y-3 bg-card shadow-sm"
                      >
                        <div className="flex items-start justify-between">
                          <div className="flex-1 min-w-0">
                            <p className="font-medium text-sm truncate">
                              {workflow?.name || "Unknown Workflow"}
                            </p>
                            {workflow?.description && (
                              <p className="text-xs text-muted-foreground mt-1 line-clamp-1">
                                {workflow.description}
                              </p>
                            )}
                          </div>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            className="h-7 w-7 flex-shrink-0 ml-2"
                            onClick={() => removeWorkflow(sw.workflow_id)}
                            title="Remove workflow"
                          >
                            <X className="h-4 w-4" />
                          </Button>
                        </div>

                        <div className="grid grid-cols-1 gap-3">
                          <div>
                            <Label htmlFor={`tool-name-${sw.workflow_id}`} className="text-xs font-medium">
                              Tool Name *
                            </Label>
                            <Input
                              id={`tool-name-${sw.workflow_id}`}
                              value={sw.tool_name}
                              onChange={(e) =>
                                updateWorkflowToolName(sw.workflow_id, e.target.value)
                              }
                              placeholder="e.g., execute_my_workflow"
                              className="text-sm mt-1"
                            />
                            <p className="text-xs text-muted-foreground mt-1">
                              Name to expose this workflow as in MCP (use lowercase with underscores)
                            </p>
                          </div>

                          <div>
                            <Label htmlFor={`tool-desc-${sw.workflow_id}`} className="text-xs font-medium">
                              Tool Description *
                            </Label>
                            <Textarea
                              id={`tool-desc-${sw.workflow_id}`}
                              value={sw.tool_description}
                              onChange={(e) =>
                                updateWorkflowToolDescription(
                                  sw.workflow_id,
                                  e.target.value
                                )
                              }
                              placeholder="Description of what this tool does"
                              rows={2}
                              className="text-sm mt-1"
                            />
                            <p className="text-xs text-muted-foreground mt-1">
                              Description that will be shown to MCP clients
                            </p>
                          </div>
                        </div>
                      </div>
                    );
                  })}

                  {availableWorkflows.length > 0 && (
                    <div className="relative">
                      <Select
                        onValueChange={addWorkflow}
                        disabled={isLoadingWorkflows}
                      >
                        <SelectTrigger className="w-full border-2 border-dashed rounded-lg p-4 hover:border-primary hover:bg-primary/5 transition-colors h-auto">
                          <div className="flex items-center justify-center gap-2 text-sm text-muted-foreground">
                            <Plus className="h-4 w-4" />
                            <span>Add Workflow</span>
                          </div>
                        </SelectTrigger>
                        <SelectContent>
                          {availableWorkflows.map((workflow) => (
                            <SelectItem key={workflow.id} value={workflow.id || ""}>
                              {workflow.name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="space-y-2">
              <Label>Built-in tools</Label>
              <p className="text-xs text-muted-foreground">
                Tools GenAssist provides. They use the server owner's access.
              </p>
              <div className="border rounded-lg p-2 space-y-1">
                {BUILTIN_TOOL_GROUPS.map((group) => (
                  <div
                    key={group.key}
                    className="flex items-start gap-3 p-2 rounded-md hover:bg-muted/50"
                  >
                    <Checkbox
                      id={`builtin-tools-${group.key}`}
                      checked={values.builtinTools.includes(group.key)}
                      onCheckedChange={() =>
                        setField(
                          "builtinTools",
                          values.builtinTools.includes(group.key)
                            ? values.builtinTools.filter((key) => key !== group.key)
                            : [...values.builtinTools, group.key]
                        )
                      }
                      className="mt-0.5"
                    />
                    <div className="flex-1 min-w-0">
                      <label
                        htmlFor={`builtin-tools-${group.key}`}
                        className="text-sm font-medium cursor-pointer"
                      >
                        {group.name}
                      </label>
                      <p className="text-xs text-muted-foreground mt-0.5">
                        {group.description}
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="flex items-center space-x-2 pt-2">
              <Switch
                id="is-active"
                checked={values.isActive}
                onCheckedChange={(checked) => setField("isActive", checked)}
              />
              <Label htmlFor="is-active">Active</Label>
            </div>
          </div>
        );
      }}
    </CRUDDialog>
  );
}
