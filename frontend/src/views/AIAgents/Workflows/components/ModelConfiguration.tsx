import React, { useEffect, useState } from "react";
import { Label } from "@/components/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getAllLLMProviders } from "@/services/llmProviders";
import { getAllFallbackChains } from "@/services/fallbackChains";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import { LLMProvider } from "@/interfaces/llmProvider.interface";
import { Switch } from "@/components/switch";
import { BaseLLMNodeData } from "../types/nodes";
import { DraggableTextArea } from "./custom/DraggableTextArea";
import { RichInput } from "@/components/richInput";
import { LLMProviderDialog } from "@/views/LlmProviders/components/LLMProviderDialog";
import { CreateNewSelectItem } from "@/components/CreateNewSelectItem";
import { Info, X } from "lucide-react";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/RadixTooltip";
import { Badge } from "@/components/badge";
import RagVectorConfigSection from "@/views/KnowledgeBase/components/RagVectorConfigSection";
import { useWorkflow } from "../context/WorkflowContext";
import { PromptEditorButton } from "./PromptEditor/PromptEditorButton";
import { FirstToolField } from "./FirstToolField";
import { PromptCachingHint, fallbackChainProviders, promptCachingHint } from "../utils/promptCachingHint";

/** The only agent type that supports "Always call this tool first". */
const FIRST_TOOL_AGENT_TYPE: BaseLLMNodeData["type"] = "ReActAgentLC";

const PROMPT_CACHING_TONE_CLASS: Record<PromptCachingHint["tone"], string> = {
  info: "text-muted-foreground",
  warning: "text-amber-700 dark:text-amber-400",
};

const DEFAULT_AGENT_TYPE_OPTIONS: string[] = [
  "ReActAgent",
  "ToolSelector",
  "SimpleToolExecutor",
  "ReActAgentLC",
];

export interface ModelConfigurationProps {
  id: string;
  nodeId: string;
  nodeType: string;
  config: BaseLLMNodeData;
  onConfigChange: (config: BaseLLMNodeData) => void;
  typeSelect: "agent" | "model";
  /** Render additional fields immediately after Node Name. */
  fieldsAfterName?: React.ReactNode;
  /** Hide the User Prompt block */
  showUserPrompt?: boolean;
  /** Restrict the agent-type select; defaults to every supported type */
  allowedAgentTypes?: BaseLLMNodeData["type"][];
  /** Offer "Always call this tool first" for the ReActAgentLC agent type */
  showFirstTool?: boolean;
}

export const ModelConfiguration: React.FC<ModelConfigurationProps> = ({
  id,
  nodeId,
  nodeType,
  config,
  onConfigChange,
  typeSelect = "model",
  fieldsAfterName,
  showUserPrompt = true,
  allowedAgentTypes,
  showFirstTool = false,
}) => {
  const [systemPrompt, setSystemPrompt] = useState(config.systemPrompt);
  const [userPrompt, setUserPrompt] = useState(config.userPrompt);
  const [isCreateProviderOpen, setIsCreateProviderOpen] = useState(false);
  const [entityInput, setEntityInput] = useState("");
  const queryClient = useQueryClient();
  const { workflow } = useWorkflow();

  const { data: allProviders = [] } = useQuery({
    queryKey: ["llmProviders"],
    queryFn: getAllLLMProviders,
  });
  // Active-only for the selectable options; capability checks resolve from the full
  // list, since a saved node or chain can still reference an inactive provider.
  const providers = allProviders.filter((p: LLMProvider) => p.is_active === 1);

  // Fallback chains are flag-gated: skip the fetch entirely where the feature is off,
  // otherwise every model config would call an endpoint that isn't routed there.
  const fallbackChainsEnabled = useFeatureFlagVisible(
    FeatureFlags.LLM_SETTINGS.SHOW_FALLBACK_CHAINS,
  );

  const { data: allFallbackChains = [] } = useQuery({
    queryKey: ["fallbackChains"],
    queryFn: getAllFallbackChains,
    enabled: fallbackChainsEnabled,
  });

  const activeFallbackChains = allFallbackChains.filter(
    (c) => c.is_active === 1,
  );
  const selectedFallbackChain = allFallbackChains.find(
    (c) => c.id === config.fallbackChainId,
  );
  const selectedFallbackChainInactive =
    !!selectedFallbackChain && selectedFallbackChain.is_active !== 1;

  const handleFallbackChainSelect = (value: string) => {
    onConfigChange({
      ...config,
      fallbackChainId: value === "__none__" ? undefined : value,
    });
  };

  // Reset local state when config changes
  useEffect(() => {
    setSystemPrompt(config.systemPrompt);
    setUserPrompt(config.userPrompt);
  }, [config]);

  const handleProviderSelect = (providerId: string) => {
    const provider = providers.find((p) => p.id === providerId);
    if (provider) {
      onConfigChange({
        ...config,
        providerId,
      });
    }
  };

  useEffect(() => {
    if (config.providerId === undefined && providers.length > 0) {
      handleProviderSelect(providers[0].id);
    }
  }, []);

  const handleAgentTypeSelect = (type: BaseLLMNodeData["type"]) => {
    const keepsFirstTool = type === FIRST_TOOL_AGENT_TYPE;
    onConfigChange({
      ...config,
      type,
      ...(keepsFirstTool ? {} : { firstTool: undefined }),
    });
  };

  const handleSystemPromptChange = (
    e: React.ChangeEvent<HTMLTextAreaElement>
  ) => {
    const newValue = e.target.value;
    setSystemPrompt(newValue);
    onConfigChange({
      ...config,
      systemPrompt: newValue,
    });
  };

  const handleUserPromptChange = (
    e: React.ChangeEvent<HTMLTextAreaElement>
  ) => {
    const newValue = e.target.value;
    setUserPrompt(newValue);
    onConfigChange({
      ...config,
      userPrompt: newValue,
    });
  };

  const handleMemoryChange = (checked: boolean) => {
    onConfigChange({
      ...config,
      memory: checked,
    });
  };

  const handlePiiMaskingChange = (checked: boolean) => {
    onConfigChange({
      ...config,
      piiMasking: checked,
    });
  };

  const handlePromptCachingChange = (checked: boolean) => {
    onConfigChange({
      ...config,
      promptCaching: checked,
    });
  };

  // The runtime chain is the node's provider plus the chain's others, so the hint
  // judges that same effective set.
  const promptCachingNotice = promptCachingHint(
    config.promptCaching,
    allProviders.find((p) => p.id === config.providerId),
    typeSelect,
    config.type,
    fallbackChainProviders(allProviders, config.providerId, selectedFallbackChain),
    systemPrompt
  );

  const handleMemoryTrimmingModeChange = (mode: "message_count" | "token_budget" | "message_compacting" | "rag_retrieval") => {
    onConfigChange({
      ...config,
      memoryTrimmingMode: mode,
    });
  };

  const handleRagPassthroughThresholdChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragPassthroughThreshold: Number.parseInt(e.target.value) || 30 });
  };

  const handleRagGroupSizeChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragGroupSize: Number.parseInt(e.target.value) || 4 });
  };

  const handleRagGroupOverlapChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragGroupOverlap: Number.parseInt(e.target.value) || 0 });
  };

  const handleRagQueryContextMessagesChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragQueryContextMessages: Number.parseInt(e.target.value) || 3 });
  };

  const handleRagTopKChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragTopK: Number.parseInt(e.target.value) || 3 });
  };

  const handleRagRecentMessagesChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragRecentMessages: Number.parseInt(e.target.value) || 6 });
  };

  const handleRagMaxHistoryHoursChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({ ...config, ragMaxHistoryHours: Number.parseInt(e.target.value) || 10000 });
  };

  const handleRagVectorConfigChange = (ragVectorConfig: Record<string, unknown>) => {
    onConfigChange({ ...config, ragVectorConfig });
  };

  const handleMaxMessagesChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({
      ...config,
      maxMessages: Number.parseInt(e.target.value) || 10,
    });
  };

  const handleTokenBudgetChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({
      ...config,
      tokenBudget: Number.parseInt(e.target.value) || 10000,
    });
  };

  const handleConversationHistoryTokensChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({
      ...config,
      conversationHistoryTokens: Number.parseInt(e.target.value) || 5000,
    });
  };

  const handleNameChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const newValue = e.target.value;
    onConfigChange({
      ...config,
      name: newValue,
    });
  };

  const handleCompactingThresholdChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({
      ...config,
      compactingThreshold: Number.parseInt(e.target.value) || 20,
    });
  };

  const handleCompactingKeepRecentChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onConfigChange({
      ...config,
      compactingKeepRecent: Number.parseInt(e.target.value) || 10,
    });
  };

  const handleCompactingModelChange = (providerId: string) => {
    onConfigChange({
      ...config,
      compactingModel: providerId,
    });
  };

  const handleAddImportantEntity = () => {
    const trimmed = entityInput.trim();
    if (!trimmed) return;
    const current = config.compactingImportantEntities || [];
    if (current.includes(trimmed)) return;
    onConfigChange({
      ...config,
      compactingImportantEntities: [...current, trimmed],
    });
    setEntityInput("");
  };

  const handleRemoveImportantEntity = (entity: string) => {
    const current = config.compactingImportantEntities || [];
    onConfigChange({
      ...config,
      compactingImportantEntities: current.filter((e) => e !== entity),
    });
  };

  const providerId = config.providerId;
  const firstToolVisible = showFirstTool && config.type === FIRST_TOOL_AGENT_TYPE;
  return (
    <TooltipProvider>
    <div className="space-y-4">
      <div className="space-y-2">
        <Label htmlFor={`name-input-${id}`}>Node Name</Label>
        <RichInput
          id={`name-input-${id}`}
          value={config.name || ""}
          onChange={handleNameChange}
          placeholder={
            typeSelect === "agent" ? "e.g., Agent" : "e.g., LLM Model"
          }
          className="w-full"
        />
      </div>
      {fieldsAfterName}
      <div className="space-y-2" data-field="providerId">
        <Label htmlFor={`provider-select-${id}`}>Select Provider</Label>
        <Select
          value={providerId || ""}
          onValueChange={(val) => {
            if (val === "__create__") {
              setIsCreateProviderOpen(true);
              return;
            }
            handleProviderSelect(val);
          }}
        >
          <SelectTrigger id={`provider-select-${id}`} className="w-full">
            <SelectValue placeholder="Select provider" />
          </SelectTrigger>
          <SelectContent>
            {providers.map((provider) => (
              <SelectItem key={provider.id} value={provider.id}>
                {provider.name} ({provider.llm_model_provider} -{" "}
                {provider.llm_model})
              </SelectItem>
            ))}
            <CreateNewSelectItem />
          </SelectContent>
        </Select>
      </div>
      {fallbackChainsEnabled && (
        <div className="space-y-2" data-field="fallbackChainId">
          <Label htmlFor={`fallback-chain-select-${id}`}>Fallback Chain (optional)</Label>
          <Select
            value={config.fallbackChainId || "__none__"}
            onValueChange={handleFallbackChainSelect}
          >
            <SelectTrigger id={`fallback-chain-select-${id}`} className="w-full">
              <SelectValue placeholder="None (use provider only)" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__none__">None</SelectItem>
              {activeFallbackChains.map((chain) => (
                <SelectItem key={chain.id} value={chain.id}>
                  {chain.name}
                </SelectItem>
              ))}
              {selectedFallbackChainInactive && (
                <SelectItem value={selectedFallbackChain.id} disabled>
                  {selectedFallbackChain.name} (inactive)
                </SelectItem>
              )}
            </SelectContent>
          </Select>
          {selectedFallbackChainInactive && (
            <p className="text-xs text-muted-foreground">
              This fallback chain has been deactivated. Choose an active chain or
              None to change it.
            </p>
          )}
        </div>
      )}
      <div className="space-y-2" data-field="systemPrompt">
        <div className="flex items-center justify-between">
          <Label htmlFor={`system-prompt-input-${id}`}>System Prompt</Label>
          {workflow?.id && (
            <PromptEditorButton
              workflowId={workflow.id}
              nodeId={nodeId}
              nodeType={nodeType}
              nodeLabel={config.name}
              promptField="systemPrompt"
              currentValue={systemPrompt || ""}
              onPromptChange={(val) => {
                setSystemPrompt(val);
                onConfigChange({ ...config, systemPrompt: val });
              }}
              defaultProviderId={config.providerId}
            />
          )}
        </div>
        <DraggableTextArea
          id={`system-prompt-input-${id}`}
          size="prompt"
          value={systemPrompt}
          onChange={handleSystemPromptChange}
          placeholder="Enter system prompt"
        />
      </div>
      {showUserPrompt && (
        <div className="space-y-2" data-field="userPrompt">
          <div className="flex items-center justify-between">
            <Label htmlFor={`user-prompt-input-${id}`}>User Prompt</Label>
            {workflow?.id && (
              <PromptEditorButton
                workflowId={workflow.id}
                nodeId={nodeId}
                nodeType={nodeType}
                nodeLabel={config.name}
                promptField="userPrompt"
                currentValue={userPrompt || ""}
                onPromptChange={(val) => {
                  setUserPrompt(val);
                  onConfigChange({ ...config, userPrompt: val });
                }}
                defaultProviderId={config.providerId}
              />
            )}
          </div>
          <DraggableTextArea
            id={`user-prompt-input-${id}`}
            size="body"
            value={userPrompt}
            onChange={handleUserPromptChange}
            placeholder="Enter user prompt"
          />
        </div>
      )}
      {typeSelect && (
        <div className="flex flex-row gap-2 space-y-2 w-full justify-center items-center">
          <div className="flex-1 space-y-2" data-field="type">
            <Label htmlFor={`agent-type-select-${id}`}>Select Agent Type</Label>
            <Select
              value={config.type}
              onValueChange={handleAgentTypeSelect}
              defaultValue={typeSelect === "agent" ? "ToolSelector" : "Base"}
            >
              <SelectTrigger id={`agent-type-select-${id}`} className="w-full">
                <SelectValue placeholder="Select type" />
              </SelectTrigger>
              {typeSelect === "agent" && (
                <SelectContent>
                  {(allowedAgentTypes ?? DEFAULT_AGENT_TYPE_OPTIONS).map(
                    (agentType) => (
                      <SelectItem key={agentType} value={agentType}>
                        {agentType}
                      </SelectItem>
                    )
                  )}
                </SelectContent>
              )}
              {typeSelect === "model" && (
                <SelectContent>
                  <SelectItem value="Base">Base</SelectItem>
                  <SelectItem value="Chain-of-Thought">
                    Chain-of-Thought
                  </SelectItem>
                </SelectContent>
              )}
            </Select>
          </div>
          {typeSelect === "agent" && (
            <div className="space-y-2">
              <Label htmlFor={`system-prompt-input-${id}`}>
                Max Iterations
              </Label>
              <RichInput
                id={`max-iterations-input-${id}`}
                value={config.maxIterations || 7}
                type="number"
                onChange={(e) =>
                  onConfigChange({
                    ...config,
                    maxIterations: Number.parseInt(e.target.value) || 7,
                  })
                }
                placeholder="Enter max iterations"
              />
            </div>
          )}
        </div>
      )}
      {firstToolVisible && (
        <FirstToolField
          id={id}
          value={config.firstTool ?? ""}
          onChange={(firstTool) => onConfigChange({ ...config, firstTool })}
        />
      )}
      <div className="space-y-2 flex items-center gap-2 w-full">
        <Label htmlFor={`memory-switch-${id}`}>Enable Memory</Label>
        <div className="flex-1" />
        <Switch
          id={`memory-switch-${id}`}
          checked={config.memory}
          onCheckedChange={handleMemoryChange}
        />
      </div>
      <div className="space-y-2 flex items-center gap-2 w-full">
        <div className="flex flex-col gap-0.5">
          <Label htmlFor={`pii-masking-switch-${id}`}>Enable PII Masking</Label>
          <span className="text-xs text-muted-foreground">
            Masks emails, phones, national IDs, credit cards and IPs before sending to the LLM
          </span>
        </div>
        <div className="flex-1" />
        <Switch
          id={`pii-masking-switch-${id}`}
          checked={config.piiMasking ?? false}
          onCheckedChange={handlePiiMaskingChange}
        />
      </div>
      <div className="space-y-2 w-full">
        <div className="flex items-center gap-2 w-full">
          <div className="flex flex-col gap-0.5">
            <Label htmlFor={`prompt-caching-switch-${id}`}>
              Enable Prompt Caching
            </Label>
            <span className="text-xs text-muted-foreground">
              Caches the stable start of the system prompt for 5 minutes on
              Anthropic and supported Bedrock models. Cache writes can cost
              more than input.
            </span>
          </div>
          <div className="flex-1" />
          <Switch
            id={`prompt-caching-switch-${id}`}
            checked={config.promptCaching === true}
            onCheckedChange={handlePromptCachingChange}
          />
        </div>
        {promptCachingNotice && (
          <p className={`text-xs ${PROMPT_CACHING_TONE_CLASS[promptCachingNotice.tone]}`}>
            {promptCachingNotice.text}
          </p>
        )}
      </div>
      {config.memory && (
        <>
          <div className="space-y-2">
            <Label htmlFor={`memory-trimming-mode-${id}`}>Memory Trimming Mode</Label>
            <Select
              value={config.memoryTrimmingMode || "message_count"}
              onValueChange={handleMemoryTrimmingModeChange}
            >
              <SelectTrigger id={`memory-trimming-mode-${id}`} className="w-full">
                <SelectValue placeholder="Select trimming mode" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="message_count">Last N Messages</SelectItem>
                <SelectItem value="token_budget">Token Budget</SelectItem>
                <SelectItem value="message_compacting">Message Compacting</SelectItem>
                <SelectItem value="rag_retrieval">RAG Retrieval</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {config.memoryTrimmingMode === "message_count" || !config.memoryTrimmingMode ? (
            <div className="space-y-2">
              <Label htmlFor={`max-messages-${id}`}>Max Messages</Label>
              <RichInput
                id={`max-messages-${id}`}
                type="number"
                min={1}
                step={1}
                value={config.maxMessages || 10}
                onChange={handleMaxMessagesChange}
                placeholder="10"
              />
            </div>
          ) : config.memoryTrimmingMode === "message_compacting" ? (
            <>
              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`compacting-threshold-${id}`}>Compacting Threshold (messages)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Compacting threshold info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Trigger compaction when total messages exceed this count
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`compacting-threshold-${id}`}
                  type="number"
                  min={10}
                  max={100}
                  step={5}
                  value={config.compactingThreshold || 20}
                  onChange={handleCompactingThresholdChange}
                  placeholder="20"
                />
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`compacting-keep-recent-${id}`}>Recent Messages to Keep</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Recent messages info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Number of recent messages to include in context (older messages are compacted into summaries)
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`compacting-keep-recent-${id}`}
                  type="number"
                  min={5}
                  max={50}
                  step={5}
                  value={config.compactingKeepRecent || 10}
                  onChange={handleCompactingKeepRecentChange}
                  placeholder="10"
                />
              </div>

              <div className="space-y-2" data-field="compactingModel">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`compacting-model-${id}`}>Compacting Model</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Compacting model info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      LLM provider to use for compaction (defaults to node's provider)
                    </TooltipContent>
                  </Tooltip>
                </div>
                <Select
                  value={config.compactingModel || config.providerId || ""}
                  onValueChange={handleCompactingModelChange}
                >
                  <SelectTrigger id={`compacting-model-${id}`} className="w-full">
                    <SelectValue placeholder="Use node's provider" />
                  </SelectTrigger>
                  <SelectContent>
                    {providers.map((provider) => (
                      <SelectItem key={provider.id} value={provider.id}>
                        {provider.name} ({provider.llm_model_provider} -{" "}
                        {provider.llm_model})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label>Important Entities to Preserve</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Important entities info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Entities that must always be retained in the compaction summary (e.g. "client name", "project ID")
                    </TooltipContent>
                  </Tooltip>
                </div>
                <div className="flex gap-2">
                  <RichInput
                    value={entityInput}
                    onChange={(e) => setEntityInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        handleAddImportantEntity();
                      }
                    }}
                    placeholder="e.g. client name"
                    className="flex-1"
                  />
                  <button
                    type="button"
                    onClick={handleAddImportantEntity}
                    className="px-3 py-1.5 rounded-md border border-input bg-background text-sm hover:bg-accent hover:text-accent-foreground"
                  >
                    Add
                  </button>
                </div>
                {(config.compactingImportantEntities || []).length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {(config.compactingImportantEntities || []).map((entity) => (
                      <Badge
                        key={entity}
                        variant="secondary"
                        className="flex items-center gap-1 pr-1"
                      >
                        {entity}
                        <button
                          type="button"
                          onClick={() => handleRemoveImportantEntity(entity)}
                          className="ml-0.5 rounded-full hover:bg-muted-foreground/20"
                          aria-label={`Remove ${entity}`}
                        >
                          <X className="h-3 w-3" />
                        </button>
                      </Badge>
                    ))}
                  </div>
                )}
              </div>
            </>
          ) : config.memoryTrimmingMode === "rag_retrieval" ? (
            <>
              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-passthrough-${id}`}>Passthrough Threshold (messages)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Passthrough threshold info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Below this total message count, all messages are passed verbatim to the LLM without any vector operations.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-passthrough-${id}`}
                  type="number"
                  min={4}
                  max={500}
                  step={1}
                  value={config.ragPassthroughThreshold ?? 30}
                  onChange={handleRagPassthroughThresholdChange}
                  placeholder="30"
                />
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-group-size-${id}`}>Group Size (messages)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Group size info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Number of messages per indexed group. Must be even — each pair is one Q&amp;A exchange.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-group-size-${id}`}
                  type="number"
                  min={2}
                  max={20}
                  step={2}
                  value={config.ragGroupSize ?? 4}
                  onChange={handleRagGroupSizeChange}
                  placeholder="4"
                />
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-group-overlap-${id}`}>Group Overlap (messages)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Group overlap info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Overlapping messages between consecutive groups, preserving context at group boundaries. Must be less than group size.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-group-overlap-${id}`}
                  type="number"
                  min={0}
                  max={(config.ragGroupSize ?? 4) - 1}
                  step={1}
                  value={config.ragGroupOverlap ?? 2}
                  onChange={handleRagGroupOverlapChange}
                  placeholder="2"
                />
                {(config.ragGroupOverlap ?? 2) >= (config.ragGroupSize ?? 4) && (
                  <p className="text-xs text-destructive">Overlap must be less than group size</p>
                )}
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-query-context-${id}`}>Query Context Messages</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Query context info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Recent messages combined with the current message to form a richer retrieval query embedding.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-query-context-${id}`}
                  type="number"
                  min={1}
                  max={10}
                  step={1}
                  value={config.ragQueryContextMessages ?? 3}
                  onChange={handleRagQueryContextMessagesChange}
                  placeholder="3"
                />
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-top-k-${id}`}>Retrieved Groups (top-k)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Top-k info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Maximum number of historical message groups to retrieve from the vector store per request.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-top-k-${id}`}
                  type="number"
                  min={1}
                  max={10}
                  step={1}
                  value={config.ragTopK ?? 3}
                  onChange={handleRagTopKChange}
                  placeholder="3"
                />
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-recent-messages-${id}`}>Recent Messages (verbatim)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Recent messages info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Most recent messages always included verbatim in context alongside the retrieved historical groups.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-recent-messages-${id}`}
                  type="number"
                  min={2}
                  max={50}
                  step={2}
                  value={config.ragRecentMessages ?? 6}
                  onChange={handleRagRecentMessagesChange}
                  placeholder="6"
                />
              </div>
              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`rag-max-history-hours-${id}`}>Max History Age (hours)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Max history age info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Exclude retrieved history older than this many hours. Set to 0 to disable (no age limit). Default 10000 ≈ ~416 days.
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`rag-max-history-hours-${id}`}
                  type="number"
                  min={0}
                  max={100000}
                  step={1}
                  value={config.ragMaxHistoryHours ?? 100000}
                  onChange={handleRagMaxHistoryHoursChange}
                  placeholder="100000"
                />
              </div>
              <div className="space-y-2">
                <Label className="text-sm font-medium">Vector Store Configuration</Label>
                <RagVectorConfigSection
                  config={(config.ragVectorConfig as Record<string, unknown>) ?? {}}
                  onChange={handleRagVectorConfigChange}
                />
              </div>
            </>
          ) : (
            <>
              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`token-budget-${id}`}>Total Token Budget</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Total token budget info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      Includes user prompt, system prompt & message history (RAG not included)
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`token-budget-${id}`}
                  type="number"
                  min={1000}
                  max={50000}
                  step={100}
                  value={config.tokenBudget || 10000}
                  onChange={handleTokenBudgetChange}
                  placeholder="10000"
                />
              </div>
              <div className="space-y-2">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor={`conversation-history-tokens-${id}`}>Conversation History Allocation (tokens)</Label>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        className="inline-flex rounded-full text-muted-foreground hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
                        aria-label="Conversation history allocation info"
                      >
                        <Info className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs text-balance">
                      estimate 0.75 words = 1 token
                    </TooltipContent>
                  </Tooltip>
                </div>
                <RichInput
                  id={`conversation-history-tokens-${id}`}
                  type="number"
                  min={0}
                  max={20000}
                  step={100}
                  value={config.conversationHistoryTokens || 5000}
                  onChange={handleConversationHistoryTokensChange}
                  placeholder="5000"
                />
              </div>
            </>
          )}
        </>
      )}
      <LLMProviderDialog
        isOpen={isCreateProviderOpen}
        onOpenChange={(open) => setIsCreateProviderOpen(open)}
        onProviderSaved={(prov) => {
          queryClient.invalidateQueries({ queryKey: ["llmProviders"] });
          if (prov?.id) {
            handleProviderSelect(prov.id);
          }
          setIsCreateProviderOpen(false);
        }}
        mode="create"
      />
    </div>
    </TooltipProvider>
  );
};
