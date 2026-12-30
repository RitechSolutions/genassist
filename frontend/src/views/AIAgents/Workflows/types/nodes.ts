import { Node, NodeProps } from "reactflow";
import { ComponentType } from "react";
import { NodeSchema } from "./schemas";
import { CSVAnalysisResult } from "@/services/mlModels";
import { MLModelTypeValue } from "@/constants/mlModelTypes";
import type { PreprocessingConfig } from "../nodeDialogs/training/preprocessingConfig";
import type { GuardrailCheckSettings } from "@/interfaces/guardrails.interface";

// Define compatibility types
export type NodeCompatibility =
  | "text"
  | "tools"
  | "llm"
  | "json"
  | "audio"
  | "sub_agents"
  | "any";

// Define handler types
export interface NodeHandler {
  id: string;
  type: "source" | "target";
  position: "left" | "right" | "top" | "bottom";
  compatibility: NodeCompatibility;
  schema?: NodeSchema;
  /** Optional human-readable name shown in the handle tooltip (e.g. a Switch case). */
  label?: string;
}

// Base node data interface
export interface BaseNodeData {
  name: string;
  handlers?: NodeHandler[];
  unwrap?: boolean;
  // When true, the node is bypassed at execution time: the engine forwards the
  // upstream node's output straight to the downstream node(s), as if this node
  // were not present. Persisted inside the node's `data` (workflows.nodes JSONB).
  deactivated?: boolean;
  // Set on the canvas only, never persisted: the assistant's latest change is
  // highlighted until the person keeps or undoes it (see utils/assistantDraft).
  aiChange?: "added" | "changed";
  updateNodeData?: <T extends BaseNodeData>(
    nodeId: string,
    data: Partial<T>,
  ) => void;
}

export interface ToolBaseNodeData extends BaseNodeData {
  description: string;
  inputSchema: NodeSchema;
  outputSchema?: NodeSchema;
  returnDirect?: boolean;
  skipToolResultCheck?: boolean;
  forwardTemplate?: string;
}

// Chat input node data
export interface ChatInputNodeData extends BaseNodeData {
  inputSchema: NodeSchema;
}

// Webhook Trigger node data — endpoint settings (method, auth, secret, rate
// limit) live on the backend endpoint row, not here, so publishing a new
// workflow version never rotates a secret. Paths are dotted and start at the
// delivery envelope: body.*, headers.*, query.*
export interface WebhookFieldMapping {
  key: string;
  path: string;
  required?: boolean;
  default?: string;
}

export interface WebhookTriggerNodeData extends BaseNodeData {
  fieldMappings?: WebhookFieldMapping[];
  messagePath?: string;
  messageRequired?: boolean;
  threadIdPath?: string;
  idempotencyPath?: string;
  samplePayload?: string;
}

// Human In The Loop node data — collects structured data from the user mid-flow
export interface HumanInTheLoopFormField {
  name: string;
  type: "text" | "textarea" | "number" | "select" | "boolean" | "date";
  label: string;
  required?: boolean;
  placeholder?: string;
  description?: string;
  options?: Array<{ value: string; label: string }>;
}

export interface HumanInTheLoopNodeData extends BaseNodeData {
  message?: string;
  form_fields: HumanInTheLoopFormField[];
  ask_once?: boolean;
}

// Prompt Template node data
export interface TemplateNodeData extends BaseNodeData {
  template: string;
}

// Chat Output node data
export type ChatOutputNodeData = BaseNodeData;

// Finalize Conversation ("End Conversation") node data — pass-through, optional display name only
export type FinalizeConversationNodeData = BaseNodeData;

// Slack Output node data
export interface SlackOutputNodeData extends BaseNodeData {
  channel: string; // target Slack channel or user ID/email
  message: string; // the most recent message to send to Slack
  app_settings_id?: string; // ID of the app setting to use for this node
}

// Whatsapp Output Node Data
export interface WhatsappNodeData extends BaseNodeData {
  recipient_number?: string;
  message?: string;
  app_settings_id?: string; // ID of the app setting to use for this node
}

export interface RouterNodeData extends BaseNodeData {
  /** Stored as boolean; string "true"/"false" may appear from older persisted JSON. */
  smartModeEnabled?: boolean | string;
  providerId?: string;
  smartPrompt?: string;
  systemPrompt?: string;
  /** Must be "true" or "false" when Smart Mode is on; invalid values normalize to "false" at runtime. */
  fallbackRoute?: string;
  first_value?: string;
  compare_condition?:
    | "equal"
    | "not_equal"
    | "contains"
    | "not_contain"
    | "starts_with"
    | "not_starts_with"
    | "ends_with"
    | "not_ends_with"
    | "regex";
  second_value?: string;
}

// Switch node data — deterministic N-way routing on a single value. Each case
// owns an `output_<case.id>` source handle; unmatched values take `output_default`.
export type SwitchMatchMode =
  | "equal"
  | "contains"
  | "starts_with"
  | "ends_with"
  | "regex";

export interface SwitchCase {
  id: string;
  label: string;
  value: string;
}

export interface SwitchNodeData extends BaseNodeData {
  /** When on, an LLM picks the case (from smartPrompt) instead of comparing switchValue. */
  smartModeEnabled?: boolean | string;
  providerId?: string;
  smartPrompt?: string;
  systemPrompt?: string;
  switchValue?: string;
  matchMode?: SwitchMatchMode;
  caseSensitive?: boolean;
  cases?: SwitchCase[];
}

// Filter node data — a gate with one output: the branch continues only while
// `field <operator> value` holds. Operators mirror engine/conditions.py.
export type FilterOperator =
  | "equal"
  | "not_equal"
  | "contains"
  | "not_contain"
  | "starts_with"
  | "not_starts_with"
  | "ends_with"
  | "not_ends_with"
  | "regex"
  | "greater_than"
  | "greater_than_or_equal"
  | "less_than"
  | "less_than_or_equal"
  | "is_empty"
  | "is_not_empty";

export interface FilterNodeData extends BaseNodeData {
  field?: string;
  operator?: FilterOperator;
  value?: string;
  caseSensitive?: boolean;
  /** Chat reply used when the filter stops the conversation's main path. */
  stopMessage?: string;
}

// Loop node data — repeats its body per list item or until a condition holds.
// The stop condition uses the same operators as the Filter node.
export type LoopMode = "forEach" | "repeatUntil";

export type LoopOnError = "stop" | "continue";

/** What the Done output keeps in `results`. */
export type LoopCollect = "all" | "last" | "none";

export interface LoopNodeData extends BaseNodeData {
  mode?: LoopMode;
  /** The list to go through (For each item), usually a variable. */
  items?: string;
  /** Items per pass (For each item); above 1 the body receives a list. */
  batchSize?: number;
  maxIterations?: number;
  stopField?: string;
  stopOperator?: FilterOperator;
  stopValue?: string;
  stopCaseSensitive?: boolean;
  onError?: LoopOnError;
  /** Seconds to wait between passes; doubled after every pass with `delayBackoff`. */
  delaySeconds?: number;
  delayBackoff?: boolean;
  /** No new pass starts once the loop has run this long; 0 = no limit. */
  timeLimitSeconds?: number;
  collect?: LoopCollect;
}

// NLP (Text Analysis) node data — unified classify/sentiment/extract/summarize
export interface NlpNodeData extends BaseNodeData {
  providerId?: string;
  inputField?: string;
  task?: "classify" | "sentiment" | "extract" | "summarize";
  // task === "classify"
  categories?: string[];
  multiLabel?: boolean;
  // task === "sentiment"
  scale?: "1-5" | "1-10";
  // task === "extract"
  schema?: string;
  // task === "summarize"
  maxLength?: number;
  style?: "concise" | "bullets" | "detailed";
}

export interface AggregatorNodeData extends BaseNodeData {
  aggregationStrategy?: "list" | "merge" | "first" | "last";
  timeoutSeconds?: number;
  forwardTemplate?: string;
  requireAllInputs?: boolean;
}

export interface ZendeskTicketNodeData extends BaseNodeData {
  subject: string;
  description: string;
  requester_name?: string;
  requester_email?: string;
  tags?: string[];
  custom_fields?: Array<{ id: string; value: string | number }>;
  app_settings_id?: string;
}

export interface SalesforceCaseNodeData extends BaseNodeData {
  subject: string;
  description: string;
  /** Fill the Case's SuppliedEmail / SuppliedName / SuppliedPhone. */
  web_email?: string;
  web_name?: string;
  web_phone?: string;
  /** Assigned to the created Case as SalesForce Topics. */
  labels?: string[];
  custom_fields?: Array<{ key: string; value: string }>;
  app_settings_id?: string;
}

export type GmailOperation =
  | "send_email"
  | "get_messages"
  | "mark_as_read"
  | "delete_message"
  | "reply_to_email"
  | "search_emails";

export interface GmailNodeData extends BaseNodeData {
  to: string; // recipient email address
  cc?: string; // optional CC email addresses
  bcc?: string; // optional BCC email addresses
  body: string; // email body content
  subject: string; // email subject line
  attachments?: string[]; // optional list of attachment file paths or URLs
  tags?: string[];
  custom_fields?: Array<{ id: number; value: string | number }>;
  dataSourceId: string; // ID of the data source to use for this node
  operation?: GmailOperation;
}

export interface SearchCriteria {
  from?: string;
  to?: string;
  subject?: string;
  has_attachment?: boolean;
  is_unread?: boolean;
  label?: string;
  newer_than?: string;
  older_than?: string;
  custom_query?: string;
  max_results?: number;
}
export interface ReadMailsNodeData extends BaseNodeData {
  searchCriteria?: SearchCriteria;
  dataSourceId?: string; // ID of the data source to use for this node
}

// API Tool Node Data
export interface APIToolNodeData extends BaseNodeData {
  endpoint: string;
  method: string;
  headers: Record<string, string>;
  parameters: Record<string, string>;
  requestBody: string;
}

// Web Scraper Node Data
export type WebScraperFormat = "markdown" | "html" | "both";
export type WebScraperScreenshot = "off" | "viewport" | "fullPage";

export interface WebScraperNodeData extends BaseNodeData {
  url: string;
  format: WebScraperFormat;
  headers: Record<string, string>;
  onlyMainContent: boolean;
  screenshot: WebScraperScreenshot;
  waitFor: number;
  scrollToBottom: boolean;
  maxAge: number;
}

// Web Search Node Data
export type WebSearchDepth = "basic" | "advanced";

export interface WebSearchNodeData extends BaseNodeData {
  query: string;
  maxResults: number;
  searchDepth: WebSearchDepth;
  includeDomains: string;
  excludeDomains: string;
  maxContentChars: number;
  maxTotalContentChars: number;
  maxAge: number;
}

// HTML to Image Node Data
export type HtmlToImageCaptureMode = "fullPage" | "viewport";

export interface HtmlToImageNodeData extends BaseNodeData {
  html: string;
  captureMode: HtmlToImageCaptureMode;
  viewportWidth: number;
  viewportHeight: number;
  waitFor: number;
}

// External Agent Node Data
export interface ExternalAgentNodeData extends BaseNodeData {
  endpoint: string;
  method: string;
  headers: Record<string, string>;
  requestBody: string;
  authType: "none" | "bearer" | "api_key" | "basic";
  authToken?: string;
  authHeader?: string;
  authUsername?: string;
  authPassword?: string;
  timeout?: number;
  messageField: string;
  stepsField?: string;
  mappingScript?: string;
}

// LLM Model node data
export interface BaseLLMNodeData extends BaseNodeData {
  providerId: string;
  fallbackChainId?: string;
  memory: boolean;
  piiMasking?: boolean;
  promptCaching?: boolean;
  systemPrompt?: string;
  userPrompt?: string;
  type:
    | "Base"
    | "ReActAgent"
    | "ToolSelector"
    | "Chain-of-Thought"
    | "ReActAgentLC";
  maxIterations?: number;
  /** Agent nodes, ReActAgentLC only: tool called before each answer */
  firstTool?: string;
  memoryTrimmingMode?: "message_count" | "token_budget" | "message_compacting" | "rag_retrieval";
  maxMessages?: number;
  tokenBudget?: number;
  conversationHistoryTokens?: number;
  compactingThreshold?: number;
  compactingKeepRecent?: number;
  compactingModel?: string;
  compactingImportantEntities?: string[];
  ragPassthroughThreshold?: number;
  ragGroupSize?: number;
  ragGroupOverlap?: number;
  ragQueryContextMessages?: number;
  ragTopK?: number;
  ragRecentMessages?: number;
  ragMaxHistoryHours?: number;
  ragVectorConfig?: Record<string, unknown>;
}
// Agent Node Data
export interface AgentNodeData extends BaseLLMNodeData {
  type: "ReActAgent" | "ToolSelector" | "Chain-of-Thought" | "ReActAgentLC";
}
/** Collaboration mode controlling how control returns to the parent */
export type SubAgentMode = "single_turn" | "task" | "chat";

// Sub-Agent Node Data (a specialist child a parent agent delegates to)
export interface SubAgentNodeData extends BaseLLMNodeData {
  type: "ReActAgent" | "ToolSelector" | "ReActAgentLC";
  mode: SubAgentMode;
  /** Shown to the parent agent so it knows when to delegate */
  description: string;
  /** Seconds the parent waits for one delegated turn (5–300) */
  timeoutSeconds?: number;
}
// Voice Agent Node Data (native speech-to-speech via Gemini Live API)
export interface VoiceAgentNodeData extends BaseNodeData {
  voiceProviderId?: string;
  model?: string;
  voice?: string;
  language?: string;
  systemPrompt?: string;
  userPrompt?: string;
  maxToolCalls?: number;
  memory: boolean;
  piiMasking?: boolean;
  memoryTrimmingMode?: "message_count" | "rag_retrieval";
  maxMessages?: number;
  // Live tuning (optional; unset = Gemini Live defaults)
  temperature?: number;
  maxOutputTokens?: number;
  vadSilenceMs?: number;
  vadStartSensitivity?: "START_SENSITIVITY_HIGH" | "START_SENSITIVITY_LOW";
  vadEndSensitivity?: "END_SENSITIVITY_HIGH" | "END_SENSITIVITY_LOW";
  proactiveAudio?: boolean;
  contextCompression?: boolean;
}
export interface LLMModelNodeData extends BaseLLMNodeData {
  type: "Base" | "Chain-of-Thought";
}
// Knowledge Base Node Data
export interface KnowledgeBaseNodeData extends BaseNodeData {
  selectedBases: string[];
  query: string;
  limit?: number;
  force?: boolean;
}

// Create Workflow Schedule node data
export interface CreateWorkflowScheduleNodeData extends BaseNodeData {
  agentId: string;
  scheduleName?: string;
  cronSchedule: string;
  isActive?: boolean;
  threadIdMode?: "per_run" | "fixed";
  fixedThreadId?: string;
  message?: string;
  inputData?: string;
}

// SQL Node Data
export type SQLMode = "sqlQuery" | "humanQuery";

export interface SQLNodeData extends BaseNodeData {
  dataSourceId: string;
  mode?: SQLMode;
  sqlQuery?: string;
  providerId?: string;
  systemPrompt?: string;
  humanQuery?: string;
  parameters?: Record<string, string>;
}

// OpenAPI Node Data
export interface OpenApiNodeData extends BaseNodeData {
  providerId: string;
  query: string;
  originalFileName: string;
  serverFilePath?: string;
  serverFileUrl?: string;
}

// Python Code Node Data
export interface PythonCodeNodeData extends BaseNodeData {
  code: string;
}

// Tool Builder Node Data
export type ToolBuilderNodeData = ToolBaseNodeData;

export interface DataMapperNodeData extends BaseNodeData {
  pythonScript: string;
}

// Set State Node Data
export interface SetStateNodeData extends BaseNodeData {
  states?: Array<{
    key: string; // The key of the stateful parameter to set
    value: string; // The value to set (can contain {{variables}})
  }>;
}

export interface CalendarEventToolNodeData extends BaseNodeData {
  summary: string; // event summary/title
  start: string; // start datetime of event
  end: string; // end datetime of event
  operation: string; // operation
  dataSourceId: string;
  subjectContains: string;
  timezone: string;
}

// Jira Node Data
export interface JiraNodeData extends BaseNodeData {
  url: string;
  email: string;
  apiToken: string;
  spaceKey: string;
  taskName: string;
  taskDescription: string;
  app_settings_id?: string;
}

// ML Model Inference Node Data
export interface MLModelInferenceNodeData extends BaseNodeData {
  modelId: string; // ID of the selected ML model
  modelName?: string; // Name of the selected model (for display)
  // The version the node is pinned to; unset, it follows the model's Active version.
  modelVersionId?: string;
  modelVersionNumber?: number; // The pinned version's number (for display)
  inferenceInputs: Record<string, string>; // Values supplied for each of the model's features
}

// Train Data Source Node Data
export interface TrainDataSourceNodeData extends BaseNodeData {
  sourceType: "" | "datasource" | "csv"; // Empty until a training source is selected
  dataSourceId?: string; // ID of the database data source
  query?: string; // SQL query to fetch data
  csvFileName?: string; // Name of the uploaded training file
  csvFilePath?: string; // Server path to the uploaded training file
  csvFileId?: string; // ID of the uploaded training file
  csvFileUrl?: string; // URL of the uploaded training file
  sheetName?: string; // Excel uploads: the sheet to read (default: the first)
  analysisResult?: CSVAnalysisResult; // Preview/analysis of the uploaded file
}

// Preprocessing Node Data
export interface PreprocessingNodeData extends BaseNodeData {
  pythonCode: string; // Python code for data preprocessing
  fileUrl?: string; // URL to the file for preprocessing
  analysisResult?: CSVAnalysisResult; // Initial CSV analysis result (for backward compatibility)
  stepAnalysisResults?: Record<string, CSVAnalysisResult>; // Analysis results for each step (keyed by step ID or "initial")
  analyzedFileUrl?: string; // Resolved file the analysis results were made from; a different current file means they're stale
  // The configured steps, stored as data - the dialog's source of truth.
  // pythonCode is generated from it. Missing on nodes saved before this was
  // added; those are read from pythonCode once and gain it on their next save.
  preprocessingConfig?: PreprocessingConfig;
}

// Train Model Node Data
export type SplitMethod = "random" | "time_based";

// Keep in sync with backend/app/modules/workflow/engine/nodes/ml/hyperparameter_optimization.py::VALID_METHODS
export type HyperparameterOptimizationMethod =
  | "none"
  | "random_search"
  | "grid_search"
  | "bayesian_optimization";

export interface OptimizationConfig {
  scoring?: string; // sklearn scoring name; defaults to accuracy/r2 based on task
  cvFolds?: number; // cross-validation folds used during the search (default: 3)
  nIter?: number; // random_search: number of parameter combinations to sample
  nTrials?: number; // bayesian_optimization: number of Optuna trials
  timeoutSeconds?: number; // bayesian_optimization: optional wall-clock cap
  gridPoints?: number; // grid_search: discretization points per numeric parameter
  randomPoints?: number; // random_search: values per numeric parameter to sample from (default: 8)
}

// Outlier handling: lives on the Train Model node (not the pre-split
// Preprocessing node) because bounds must be fit on the training split only —
// fitting them on the full dataset before the split leaks validation-row
// statistics into training.
export type OutlierStrategy = "no_action" | "remove_outliers" | "cap_outliers";
export type OutlierMethod = "iqr" | "zscore";

export interface OutlierHandlingItem {
  columnName: string;
  strategy: OutlierStrategy;
  method?: OutlierMethod;
  iqrMultiplier?: number;
  zScoreThreshold?: number;
}

export interface OutlierHandlingConfig {
  enabled: boolean;
  columns: OutlierHandlingItem[];
}

// Categorical encoding: lives on the Train Model node (not the pre-split
// Preprocessing node) for the same reason as outlier handling above — "one_hot"
// and "label" fit a vocabulary/set of codes from the data, so fitting them on
// the full dataset before the split leaks validation-only categories into
// training. "ordinal" uses a fixed, caller-supplied mapping so it isn't fit
// from data, but stays here too so all encoding configuration lives in one
// place.
export type CategoricalEncodingStrategy =
  | "no_action"
  | "one_hot"
  | "label"
  | "ordinal";

export interface CategoricalEncodingItem {
  columnName: string;
  strategy: CategoricalEncodingStrategy;
  dropFirst?: boolean;
  ordinalMapping?: Record<string, number>;
}

export interface CategoricalEncodingConfig {
  enabled: boolean;
  columns: CategoricalEncodingItem[];
}

// Missing value handling: lives on the Train Model node (not the pre-split
// Preprocessing node) because impute_mean/median/mode fit a fill value from
// the data, so fitting it on the full dataset before the split leaks
// validation-row statistics into training.
export type MissingValueStrategy =
  | "no_action"
  | "drop_column"
  | "drop_rows"
  | "impute_constant"
  | "impute_mean"
  | "impute_median"
  | "impute_mode";

export interface MissingValueHandlingItem {
  columnName: string;
  missingCount: number;
  missingPercentage: number;
  strategy: MissingValueStrategy;
  imputeValue?: string | number;
}

export interface MissingValueHandlingConfig {
  enabled: boolean;
  columns: MissingValueHandlingItem[];
}

// Feature engineering: lives on the Train Model node (not the pre-split
// Preprocessing node) because bin_numeric and polynomial are fit on the data,
// so fitting them on the full dataset before the split leaks validation rows
// into training. custom_expression is a deterministic per-row formula with
// nothing fit from data, but stays here too so inference replays it with the
// rest. "normalize"/"standardize" are retired (Scaling Method already does
// this) - kept in the type only so features saved with them still load; see
// featureEngineeringStrategies.ts.
export type FeatureEngineeringStrategy =
  | "custom_expression"
  | "bin_numeric"
  | "normalize" // retired
  | "standardize" // retired
  | "polynomial"
  // Column transforms of numeric sourceColumns - fit (where anything is fit)
  // on the training split only, replayed at inference.
  | "log_transform" // log(1 + x), values must be >= 0
  | "quantile_transform" // sklearn QuantileTransformer
  | "power_transform" // sklearn PowerTransformer (Yeo-Johnson / Box-Cox)
  | "math_transform" // sin / cos / sqrt / abs / square / cube root of each column
  | "pca" // [StandardScaler +] PCA -> newColumnName_1..k
  // Calendar parts of one date/time column -> newColumnName_<part>
  | "datetime_features";

export type DatetimePart =
  | "year"
  | "month"
  | "day"
  | "day_of_week" // 0 = Monday ... 6 = Sunday
  | "quarter"
  | "hour" // only when the values have a time of day
  | "is_weekend"; // 1 on Saturday and Sunday, else 0

export type MathFunction = "sin" | "cos" | "sqrt" | "abs" | "square" | "cbrt";

export interface FeatureEngineeringItem {
  id: string;
  newColumnName: string;
  strategy: FeatureEngineeringStrategy;
  expression?: string;
  sourceColumns?: string[];
  numBins?: number;
  binColumn?: string;
  // "uniform" = equal-width bins (default), "quantile" = equal-frequency
  binStrategy?: "uniform" | "quantile";
  polynomialDegree?: number;
  polynomialColumns?: string[];
  // Column transforms (log/quantile/power/math/PCA) read sourceColumns, plus:
  quantileOutputDistribution?: "uniform" | "normal";
  nQuantiles?: number;
  powerMethod?: "yeo-johnson" | "box-cox";
  pcaComponents?: number; // whole number of components, or a 0-1 share of variance to keep
  pcaStandardize?: boolean;
  mathFunction?: MathFunction;
  // Date-Time Features: the date/time column and the parts to create (all by default)
  datetimeColumn?: string;
  datetimeParts?: DatetimePart[];
  // Train on the transformed columns instead of the originals (default: on for
  // PCA, off otherwise). Originals are still needed as inputs at prediction.
  replaceSourceColumns?: boolean;
}

export interface FeatureEngineeringConfig {
  enabled: boolean;
  features: FeatureEngineeringItem[];
}

// Target transform: trains on a ratio of the target (targetColumn /
// baselineColumn) instead of its raw value, and reconstructs predictions
// back to real units (predicted_ratio * baselineColumn) before computing
// validation metrics — useful for a target with strong trend/seasonality,
// where a ratio to a rolling baseline is far more learnable than the raw
// value. baselineColumn is read from the source data like targetColumn; it
// doesn't need to be one of featureColumns (and usually shouldn't be, or the
// model can trivially learn to predict ratio ~= 1).
export interface TargetTransform {
  type: "ratio";
  baselineColumn: string;
}

export type DataCheckAction = "stop" | "warn" | "off";
export type DataCheckName = "columns" | "types" | "rows" | "newDates" | "duplicates" | "missing" | "shift";
/** Changes to the checks a pipeline run makes on its training data; what isn't set keeps its default. */
export type DataChecksConfig = Partial<Record<DataCheckName, { action?: DataCheckAction; limit?: number }>> & {
  dateColumn?: string; // The column whose dates should move on (default: the time-based split's)
};

export interface TrainModelNodeData extends BaseNodeData {
  fileUrl?: string; // URL to the CSV file for training
  analysisResult?: CSVAnalysisResult; // CSV analysis result
  modelType: MLModelTypeValue;
  targetColumn: string; // Target variable column name
  featureColumns: string[]; // Feature column names
  modelParameters: Record<string, any>; // Model-specific parameters (fixed; excluded from search)
  validationSplit: number; // Train/validation split ratio
  randomSeed?: number; // Seed for the random split (default: 42)
  splitGapDays?: number; // Time-based split: days before validation left out of training
  splitMethod?: SplitMethod; // How to split train/validation data (default: "random")
  dateColumn?: string; // Date/timestamp column to sort by when splitMethod is "time_based"
  groupColumn?: string; // Time-based split: each row's series (e.g. a location), so "same time last week" matches within it
  hyperparameterOptimization?: HyperparameterOptimizationMethod; // Search method (default: "none")
  optimizationConfig?: OptimizationConfig; // Overrides for the selected search method
  scalingMethod?: "none" | "standard" | "minmax" | "maxabs" | "robust" | "auto"; // Feature scaling for numeric inputs (default: "auto")
  taskType?: "auto" | "classification" | "regression"; // Override for the classification/regression heuristic (default: "auto")
  outlierHandling?: OutlierHandlingItem[]; // Per-column outlier handling; bounds are fit on the training split only (default: [])
  categoricalEncoding?: CategoricalEncodingItem[]; // Per-column categorical encoding; one_hot/label mappings are fit on the training split only (default: [])
  missingValueHandling?: MissingValueHandlingItem[]; // Per-column missing-value handling; impute fill values are fit on the training split only (default: [])
  featureEngineering?: FeatureEngineeringItem[]; // Derived feature definitions; bin edges/scaling stats are fit on the training split only (default: [])
  dataChecks?: DataChecksConfig; // Checks on a pipeline run's data against the last completed run
  targetTransform?: TargetTransform; // Train on targetColumn/baselineColumn instead of the raw target; predictions are reconstructed to real units before scoring (default: undefined)
}

// Per Chat RAG Node Data
export interface ThreadRAGNodeData extends BaseNodeData {
  action: "retrieve" | "add";
  // For retrieve action
  query?: string;
  top_k?: number;
  // For add action
  message?: string;
  // Vector store config (embedding, vector DB, chunking)
  ragVectorConfig?: Record<string, unknown>;
}

// MCP Node Data
export interface MCPTool {
  name: string;
  description: string;
  inputSchema?: NodeSchema;
}

// Connection configuration types
export type MCPConnectionType = "stdio" | "sse" | "http";

export type MCPAuthType = "api_key" | "oauth2" | "none";
export type MCPOAuth2Flow = "client_credentials";

export interface STDIOConnectionConfig {
  command: string; // Required: Command to run
  args?: string[]; // Optional: Command arguments
  env?: Record<string, string>; // Optional: Environment variables
}

export interface HTTPConnectionConfig {
  url: string; // Required: Server URL
  // --- Authentication ---
  auth_type?: MCPAuthType; // "api_key" (default) | "oauth2" | "none"
  // api_key auth
  api_key?: string;
  // oauth2 auth
  oauth2_flow?: MCPOAuth2Flow; // "client_credentials" (default)
  oauth2_client_id?: string;
  oauth2_client_secret?: string;
  /** Full openid-configuration URL — token_endpoint read from this document (preferred) */
  oauth2_issuer_url?: string;
  /** Direct token endpoint (legacy; omit when using issuer URL) */
  oauth2_token_url?: string;
  oauth2_scopes?: string[]; // e.g. ["openid", "mcp"]
  oauth2_audience?: string; // Some IdPs (Auth0, etc.) require audience on token request
  // --- General ---
  headers?: Record<string, string>; // Optional: Custom headers
  timeout?: number; // Optional: Timeout in seconds
}

export type MCPConnectionConfig = STDIOConnectionConfig | HTTPConnectionConfig;

export interface MCPNodeData extends ToolBaseNodeData {
  connectionType: MCPConnectionType; // Required: Type of connection
  connectionConfig: MCPConnectionConfig; // Required: Configuration based on connection type
  availableTools: MCPTool[];
  whitelistedTools: string[]; // Array of tool names to expose
}

// Workflow Builder Tools node data: exposes the builder tool set to an agent.
export interface WorkflowBuilderToolsNodeData extends BaseNodeData {
  /** Tool names to expose; empty means all of them. */
  enabledTools: string[];
}

export interface NodeHelpSection {
  title: string;
  body?: string;
  bullets?: string[];
  steps?: string[];
}

export interface NodeHelpContent {
  intro: string;
  sections?: NodeHelpSection[];
}

// Workflow Executor Node Data
export interface WorkflowExecutorNodeData extends BaseNodeData {
  workflowId?: string; // ID of the selected workflow to execute
  workflowName?: string; // Name of the selected workflow (for display)
  inputParameters: Record<string, string>; // Input parameters for the workflow
}

// Guardrail Provenance Node Data
export interface GuardrailProvenanceNodeData extends BaseNodeData {
  answer_field?: string;
  context_field?: string;
  min_score?: number;
  fail_on_violation?: boolean;
  fallback_answer_enabled?: boolean;
  fallback_answer?: string;
  use_llm_judge?: boolean;
  llm_provider_id?: string;
  provenance_mode?: "embeddings" | "llm";
  embedding_type?: "openai" | "huggingface" | "bedrock";
  embedding_model_name?: string;
  llm_judge_system_prompt_suffix?: string;
}

// Guardrail Node Data
export interface GuardrailNodeData
  extends BaseNodeData,
    Partial<GuardrailCheckSettings> {
  text?: string;
  providerId?: string;
  blocked_message?: string;
}

// Guardrail NLI Node Data
export interface GuardrailNliNodeData extends BaseNodeData {
  answer_field?: string;
  evidence_field?: string;
  min_entail_score?: number;
  fail_on_contradiction?: boolean;
  fallback_answer_enabled?: boolean;
  fallback_answer?: string;
  nli_model_name?: string;
}

// File Reader Node Data
export interface FileReaderNodeData extends BaseNodeData {
  fileSource?: "chatAttachment" | "upload";
  fileName?: string;
  filePath?: string;
  fileUrl?: string;
  fileId?: string;
}

// TTS Node Data
export interface TTSNodeData extends BaseNodeData {
  text: string;
  provider: string;
  audioProviderId?: string;
  voice: string;
  model: string;
  output_format: string;
  speed: number;
}

// STT Node Data
export interface STTNodeData extends BaseNodeData {
  audio_source: string;
  provider: string;
  audioProviderId?: string;
  model: string;
  language?: string;
  response_format: string;
  temperature: number;
}

// Union type for all node data types
export type NodeData =
  | ChatInputNodeData
  | WebhookTriggerNodeData
  | LLMModelNodeData
  | TemplateNodeData
  | ChatOutputNodeData
  | FinalizeConversationNodeData
  | APIToolNodeData
  | AgentNodeData
  | SubAgentNodeData
  | KnowledgeBaseNodeData
  | SQLNodeData
  | PythonCodeNodeData
  | DataMapperNodeData
  | SlackOutputNodeData
  | WhatsappNodeData
  | RouterNodeData
  | SwitchNodeData
  | FilterNodeData
  | LoopNodeData
  | NlpNodeData
  | AggregatorNodeData
  | ToolBuilderNodeData
  | CalendarEventToolNodeData
  | JiraNodeData
  | MLModelInferenceNodeData
  | TrainDataSourceNodeData
  | PreprocessingNodeData
  | TrainModelNodeData
  | ThreadRAGNodeData
  | MCPNodeData
  | WorkflowBuilderToolsNodeData
  | WorkflowExecutorNodeData
  | HumanInTheLoopNodeData
  | SetStateNodeData
  | GuardrailNodeData
  | GuardrailProvenanceNodeData
  | GuardrailNliNodeData
  | FileReaderNodeData
  | ExternalAgentNodeData
  | TTSNodeData
  | STTNodeData
  | VoiceAgentNodeData
  | WebScraperNodeData
  | HtmlToImageNodeData
  | WebSearchNodeData;
// Node type definition
export interface NodeTypeDefinition<T extends NodeData> {
  type: string;
  label: string;
  description: string;
  shortDescription?: string;
  helpContent?: NodeHelpContent;
  configSubtitle?: string;
  category:
    | "io"
    | "ai"
    | "audio"
    | "routing"
    | "integrations"
    | "formatting"
    | "tools"
    | "training" | "utils"
    | "guardrails"
  icon: string;
  defaultData: T;
  /**
   * For nodes whose handles depend on their config (e.g. one output per Switch
   * case): derives the handles from the node data. When set, hydration rebuilds
   * handles from this instead of back-filling `defaultData.handlers`.
   */
  getHandlers?: (data: T) => NodeHandler[];
  component: ComponentType<NodeProps<NodeData>>; // React component for the node
  createNode: (id: string, position: { x: number; y: number }, data: T) => Node;
}

// Function to create a node with the given data
export const createNode = <T extends NodeData>(
  type: string,
  id: string,
  position: { x: number; y: number },
  data: T,
): Node => {
  return {
    id,
    type,
    position,
    data: data,
  };
};
