import React from "react";
import toast from "react-hot-toast";
import { BaseLLMNodeData, SubAgentMode, SubAgentNodeData } from "../types/nodes";
import { Button } from "@/components/button";
import { Label } from "@/components/label";
import { Textarea } from "@/components/ui/textarea";
import { RichInput } from "@/components/richInput";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { ModelConfiguration } from "../components/ModelConfiguration";
import { NodeConfigPanel } from "../components/NodeConfigPanel";
import { BaseNodeDialogProps } from "./base";
import { useNodeDialogState } from "./useNodeDialogState";
import { clampToolName } from "../utils/subAgentGraph";

type SubAgentDialogProps = BaseNodeDialogProps<SubAgentNodeData, SubAgentNodeData>;

const MODE_HELP: Record<SubAgentMode, string> = {
  single_turn: "Answers once and returns to the parent automatically. No clarifying questions.",
  task: "Does a bounded job. May ask the user clarifying questions, then calls finish_task.",
  chat: "Takes over the conversation and owns turns until it hands control back to the parent.",
};

export const SubAgentDialog: React.FC<SubAgentDialogProps> = (props) => {
  const { onClose, data } = props;

  const { values, setValues, setField, merged, handleSave } =
    useNodeDialogState(
      props,
      () => data,
      (v) => {
        const name = (v.name || "").trim();
        const description = (v.description || "").trim();
        const timeout = Number(v.timeoutSeconds ?? 120);
        return { ...v, name, description, timeoutSeconds: timeout };
      }
    );

  // ModelConfiguration edits the shared LLM fields
  const handleModelConfigChange = (updated: BaseLLMNodeData) => {
    setValues((prev) => ({ ...prev, ...updated }) as SubAgentNodeData);
  };

  const handleSaveClick = () => {
    const name = (values.name || "").trim();
    const description = (values.description || "").trim();
    if (!name) {
      toast.error("Give the sub-agent a name.");
      return;
    }
    if (!clampToolName(name)) {
      toast.error("Sub-agent name must contain at least one letter or number.");
      return;
    }
    if (!values.providerId) {
      toast.error("Select an LLM provider for the sub-agent.");
      return;
    }
    if (!description) {
      toast.error("Add a description so the parent agent knows when to delegate.");
      return;
    }
    const timeout = Number(values.timeoutSeconds ?? 120);
    if (!Number.isFinite(timeout) || timeout < 5 || timeout > 300) {
      toast.error("Timeout must be between 5 and 300 seconds.");
      return;
    }

    handleSave();
  };

  return (
    <NodeConfigPanel
      footer={
        <>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={handleSaveClick}>Save Changes</Button>
        </>
      }
      {...props}
      data={merged}
    >
      <ModelConfiguration
        id="sub-agent-config"
        nodeId={props.nodeId}
        nodeType={props.nodeType}
        config={values}
        onConfigChange={handleModelConfigChange}
        typeSelect="agent"
        allowedAgentTypes={["ToolSelector", "ReActAgent", "ReActAgentLC"]}
        fieldsAfterName={
          <>
            <div className="space-y-2" data-field="mode">
              <Label htmlFor="sub-agent-mode">Collaboration Mode</Label>
              <Select
                value={values.mode}
                onValueChange={(mode) => setField("mode", mode as SubAgentMode)}
              >
                <SelectTrigger id="sub-agent-mode" className="w-full">
                  <SelectValue placeholder="Select a mode" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="single_turn">Single Turn</SelectItem>
                  <SelectItem value="task">Task</SelectItem>
                  <SelectItem value="chat">Chat</SelectItem>
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                {MODE_HELP[values.mode]}
              </p>
            </div>

            <div className="space-y-2" data-field="description">
              <Label htmlFor="sub-agent-description">
                Delegation Description
              </Label>
              <Textarea
                id="sub-agent-description"
                size="description"
                value={values.description || ""}
                onChange={(e) => setField("description", e.target.value)}
                placeholder="What this sub-agent handles, e.g. searches flights and checks fares"
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="sub-agent-timeout">Timeout (seconds)</Label>
              <RichInput
                id="sub-agent-timeout"
                type="number"
                min={5}
                max={300}
                step={5}
                value={values.timeoutSeconds ?? 120}
                onChange={(e) =>
                  setField("timeoutSeconds", parseInt(e.target.value) || 120)
                }
                placeholder="120"
              />
            </div>
          </>
        }
        showUserPrompt={false}
      />
    </NodeConfigPanel>
  );
};
