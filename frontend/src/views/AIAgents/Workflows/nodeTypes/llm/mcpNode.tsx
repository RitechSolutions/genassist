import React, { useState } from "react";
import { NodeProps } from "reactflow";
import { HTTPConnectionConfig, MCPNodeData } from "../../types/nodes";
import { getNodeColor } from "../../utils/nodeColors";
import { MCPDialog } from "../../nodeDialogs/MCPDialog";
import BaseNodeContainer from "../BaseNodeContainer";
import nodeRegistry from "../../registry/nodeRegistry";
import { NodeContentRow } from "../nodeContent";
import { extractDynamicVariablesAsRecord } from "../../utils/helpers";
import { MCP_NODE_TYPE, mcpConnectionSummary, trimmedText } from "../../utils/mcpConnection";

function httpAuthSummary(cfg: HTTPConnectionConfig): string {
  const at = cfg.auth_type || "api_key";
  if (at === "none") return "None";
  if (at === "api_key") {
    return trimmedText(cfg.api_key) ? "API key" : "API key (not set)";
  }
  const disc = trimmedText(cfg.oauth2_issuer_url);
  if (disc) {
    return disc.length > 52 ? `${disc.slice(0, 50)}…` : disc;
  }
  if (trimmedText(cfg.oauth2_token_url)) return "OAuth 2.0 (direct token URL)";
  return "OAuth 2.0 (incomplete)";
}

function httpAuthLabel(cfg: HTTPConnectionConfig): string {
  const at = cfg.auth_type || "api_key";
  if (at === "oauth2") return "OAuth2 / OIDC";
  if (at === "none") return "Auth";
  return "Auth";
}

const MCPNode: React.FC<NodeProps<MCPNodeData>> = ({
  id,
  data,
  selected,
}) => {
  const nodeDefinition = nodeRegistry.getNodeType(MCP_NODE_TYPE);
  const color = getNodeColor(nodeDefinition.category);
  const [isEditDialogOpen, setIsEditDialogOpen] = useState(false);

  const onUpdate = (updatedData: MCPNodeData) => {
    if (data.updateNodeData) {
      const dataToUpdate: Partial<MCPNodeData> = {
        ...data,
        ...updatedData,
      };

      data.updateNodeData(id, dataToUpdate);
    }
  };

  // A block from a template has no connection or tool lists until it is set up
  const connectionInfo = mcpConnectionSummary(data);
  const httpCfg = connectionInfo.http;
  const whitelistedCount = Array.isArray(data.whitelistedTools) ? data.whitelistedTools.length : 0;

  const nodeContent: NodeContentRow[] = [
    { label: "Description", value: data.description },
    {
      label: "Connection Type",
      value: connectionInfo.type,
      placeholder: "Not configured",
    },
    {
      label: data.connectionType === "stdio" ? "Command" : "Server URL",
      value: connectionInfo.value,
      placeholder: "Not configured",
    },
    ...(httpCfg
      ? [
          {
            label: httpAuthLabel(httpCfg),
            value: httpAuthSummary(httpCfg),
            placeholder: "",
          } as NodeContentRow,
        ]
      : []),
    {
      label: "Whitelisted Tools",
      value: whitelistedCount === 0 ? "" : `${whitelistedCount} tool${whitelistedCount === 1 ? "" : "s"}`,
      placeholder: "None selected",
    },
    {
      label: "Variables",
      value: extractDynamicVariablesAsRecord(JSON.stringify(data)),
      areDynamicVars: true,
    },
  ];

  return (
    <>
      <BaseNodeContainer
        id={id}
        data={data}
        selected={selected}
        iconName={nodeDefinition.icon}
        title={data.name || nodeDefinition.label}
        subtitle={nodeDefinition.shortDescription}
        color={color}
        nodeType="mcpNode"
        nodeContent={nodeContent}
        onSettings={() => setIsEditDialogOpen(true)}
      />

      {/* Edit Dialog */}
      <MCPDialog
        isOpen={isEditDialogOpen}
        onClose={() => setIsEditDialogOpen(false)}
        data={data}
        onUpdate={onUpdate}
        nodeId={id}
        nodeType={MCP_NODE_TYPE}
      />
    </>
  );
};

export default React.memo(MCPNode);

