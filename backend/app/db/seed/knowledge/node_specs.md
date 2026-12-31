# GenAssist Workflow Node Specifications

This document is the authoritative reference for every node type available in GenAssist workflows. Use it to understand what each node does, how to configure it, and how it connects to other nodes.

---

## Connection System

Nodes connect via **handlers** (ports). Each handler has:
- **type**: `source` (output) or `target` (input)
- **position**: left, right, top, bottom
- **compatibility**: `any`, `text`, `tools`, `sub_agents`

**Compatibility rules:**
- `any` ↔ `any`: allowed
- `any` ↔ `text`: allowed
- `text` ↔ `text`: allowed
- `tools` ↔ `tools`: allowed (ONLY tools-to-tools)
- `sub_agents` ↔ `sub_agents`: allowed (ONLY sub_agents-to-sub_agents — used for delegation)
- `any` / `text` → `tools` / `sub_agents`: NOT allowed

**CRITICAL — Single Input Rule:**
Most nodes accept only ONE incoming edge to their `input` handler. You CANNOT connect two nodes to the same node's input (except `aggregatorNode`, which is specifically designed to receive multiple inputs). If a workflow has branches (e.g., after a routerNode), each branch MUST have its own separate `chatOutputNode`. Do NOT merge branches into a single chatOutputNode.

**Edge format:**
```json
{"from": "nodeId1", "to": "nodeId2"}
```
Defaults: `sourceHandle = "output"`, `targetHandle = "input"`. Override for special connections:
- Tool: `sourceHandle: "output_tool"`, `targetHandle: "input_tools"`
- Tool sub-flow: `sourceHandle: "starter_processor"`, `targetHandle: "input"`
- Sub-agent delegation: `sourceHandle: "output_sub_agent"`, `targetHandle: "input_sub_agents"`
- Router true: `sourceHandle: "output_true"`
- Router false: `sourceHandle: "output_false"`
- Switch case: `sourceHandle: "output_<case id>"` (e.g. `"output_case_1"`); Switch no-match: `sourceHandle: "output_default"`
- Filter: the default `sourceHandle: "output"` (its only output; followed only when the condition holds)

---

## Common Workflow Patterns

### Simple Chatbot
```
chatInputNode(1) → agentNode(2) → chatOutputNode(3)
Edges: 1→2, 2→3
```

### Chatbot with Knowledge Base
```
chatInputNode(1) → agentNode(2) → chatOutputNode(3)
toolBuilderNode(4) → knowledgeBaseNode(5)
Edges:
  1→2 (regular)
  2→3 (regular)
  4→2 (sourceHandle: "output_tool", targetHandle: "input_tools")
  4→5 (sourceHandle: "starter_processor", targetHandle: "input")
```

### Chatbot with Multiple Tools
```
chatInputNode(1) → agentNode(2) → chatOutputNode(3)
toolBuilderNode(4) → knowledgeBaseNode(5)
toolBuilderNode(6) → apiToolNode(7)
Edges:
  1→2, 2→3
  4→2 (output_tool → input_tools)
  4→5 (starter_processor → input)
  6→2 (output_tool → input_tools)
  6→7 (starter_processor → input)
```

### Chatbot with a Sub-Agent
A `subAgentNode` is a specialist the agent delegates to; it hangs off the parent and is NOT in the main chain.
```
chatInputNode(1) → agentNode(2) → chatOutputNode(3)
subAgentNode(4) "flight_search" (task mode)
Edges:
  1→2, 2→3
  4→2 (output_sub_agent → input_sub_agents)
```

### Branching Workflow
Each branch MUST have its own chatOutputNode — nodes only accept one input edge (except aggregatorNode).
```
chatInputNode(1) → routerNode(2)
  output_true → agentNode(3) → chatOutputNode(5)
  output_false → agentNode(4) → chatOutputNode(6)
Edges:
  1→2
  2→3 (sourceHandle: "output_true")
  2→4 (sourceHandle: "output_false")
  3→5
  4→6
```

### Topic-Based Routing (guardrail / topic filter)
**IMPORTANT:** routerNode can ONLY do simple string comparisons (equals, contains, etc.). It CANNOT do semantic analysis or topic classification. To route based on topic/intent, you MUST use an LLM or agent first to classify the message, then route on the classification output.

Pattern: chatInput → classifierLLM → router (checks classification) → branches
```
chatInputNode(1) → llmModelNode(2) → routerNode(3)
  output_true → agentNode(4) → chatOutputNode(6)
  output_false → templateNode(5) → chatOutputNode(7)

llmModelNode(2) config:
  systemPrompt: "Classify if the user's message is about [TOPIC]. Respond with exactly 'on_topic' or 'off_topic'."
  userPrompt: "{{source.message}}"

routerNode(3) config:
  first_value: "{{source.message}}"
  compare_condition: "contains"
  second_value: "on_topic"

Edges:
  1→2, 2→3
  3→4 (sourceHandle: "output_true")
  3→5 (sourceHandle: "output_false")
  4→6, 5→7
```

### Gating a Branch (Filter)
Use `filterNode` when a branch should only continue under a condition, with nothing to do otherwise. It has ONE output; when the condition is false the branch simply stops. When it passes, the next node receives the Filter's input unchanged.
```
chatInputNode(1) → llmModelNode(2) → filterNode(3) → agentNode(4) → chatOutputNode(5)

filterNode(3) config:
  field: "{{source.message}}"
  operator: "equal"
  value: "on_topic"
  stopMessage: "Sorry, I can only help with questions about our products."

Edges: 1→2, 2→3, 3→4, 4→5
```
If the Filter can stop the conversation's main path, set `stopMessage`: it becomes the chat reply when the branch stops.

### Multi-Way Routing (Switch)
Use `switchNode` instead of chaining routers when ONE value picks between 3+ branches. Classify first, then switch on the label. Every case edge and the default edge need their own branch.
```
chatInputNode(1) → llmModelNode(2) → switchNode(3)
  output_case_1 → agentNode(4) → chatOutputNode(7)
  output_case_2 → agentNode(5) → chatOutputNode(8)
  output_default → templateNode(6) → chatOutputNode(9)

llmModelNode(2) config:
  systemPrompt: "Classify the user's message. Respond with exactly one word: billing, technical or other."
  userPrompt: "{{session.message}}"

switchNode(3) config:
  switchValue: "{{source.message}}"
  matchMode: "equal"
  caseSensitive: false
  cases: [{"id": "case_1", "label": "Billing", "value": "billing"},
          {"id": "case_2", "label": "Technical", "value": "technical"}]

Edges:
  1→2, 2→3
  3→4 (sourceHandle: "output_case_1")
  3→5 (sourceHandle: "output_case_2")
  3→6 (sourceHandle: "output_default")
  4→7, 5→8, 6→9
```

### Repeating Steps (Loop)
Use `loopNode` to run the same nodes for every item of a list, or to retry a step until its result is good enough. The body starts at `output_loop`; its LAST node connects back to the Loop's `input_loop`. Whatever runs after the loop connects from `output_done`.
```
chatInputNode(1) → apiToolNode(2) → loopNode(3)
  output_loop → llmModelNode(4) ──back to 3 (input_loop)
  output_done → templateNode(5) → chatOutputNode(6)

loopNode(3) config:
  mode: "forEach"
  items: "{{source.tickets}}"
  maxIterations: 100

llmModelNode(4) config:
  userPrompt: "Summarise this ticket: {{source.item}}"

templateNode(5) config:
  template: "Summaries: {{source.results}}"

Edges:
  1→2, 2→3
  3→4 (sourceHandle: "output_loop")
  4→3 (targetHandle: "input_loop")
  3→5 (sourceHandle: "output_done")
  5→6
```
Critique-and-retry uses `mode: "repeatUntil"`: the body is drafter → critic → back, and the stop condition checks the critic's verdict (`stopField: "{{node_outputs.<critic_id>.verdict}}"`, `stopOperator: "equal"`, `stopValue: "pass"`). The drafter reads the previous attempt from `{{source.previous}}`.

### AI Pipeline (no agent)
```
chatInputNode(1) → templateNode(2) → llmModelNode(3) → chatOutputNode(4)
Edges: 1→2, 2→3, 3→4
```

### ML Training Pipeline
```
trainDataSourceNode(1) → preprocessingNode(2) → trainModelNode(3)
Edges: 1→2, 2→3
```

---

## Architecture Rules

These rules are **non-negotiable**. Violating any of them produces a broken workflow. Always verify your workflow against these before outputting JSON.

### Connection Rules
- **Single input rule**: Every node accepts ONLY ONE incoming edge — except `aggregatorNode`. NEVER connect two edges to the same node's input.
- **Branching rule**: When a workflow branches (e.g., after a routerNode), each branch MUST have its own separate `chatOutputNode`. Do NOT merge branches into a single chatOutputNode.
- **Output formatting**: If the user wants formatted output, add a `templateNode` before `chatOutputNode` to structure the response.

### Router Rules
- `routerNode` does **SIMPLE STRING COMPARISON only**. It CANNOT understand topics, intent, meaning, or analyze content.
- NEVER use routerNode to check if a document contains a keyword, if a search returned results, or any semantic condition.
- The `agentNode` handles all semantic decisions — it reads tool results and decides what to do next based on its reasoning and systemPrompt instructions.
- routerNode is ONLY appropriate for simple deterministic routing (e.g., checking a classification label output by an llmModelNode).
- **WRONG**: `knowledgeBaseNode → routerNode` (to check if results contain something) — the agent should decide this.
- **WRONG**: `chatInput → routerNode` (to check if message is about a topic)
- **RIGHT**: `chatInput → llmModelNode` (classifies topic) → `routerNode` (checks classification string)
- If the user's use case involves "if X is found, do Y", put the search as a **TOOL** of the agent and let the agent decide via its reasoning + systemPrompt instructions. Do NOT use a routerNode for this.
- routerNode config has ONLY these fields: `first_value`, `compare_condition`, `second_value`. Do NOT invent fields like `condition`, `trueLabel`, `falseLabel`.
- When one value selects between 3 or more branches, use a single `switchNode` rather than a chain of routerNodes. The same rules apply: it compares strings, so classify first.
- When a branch should only continue if a condition holds (and there is no "else" path), use a `filterNode` instead of a routerNode with an unconnected output. Use its number operators for thresholds (scores, amounts, confidence) and `is_empty` / `is_not_empty` for missing data.

### Loop Rules
- A `loopNode` is the ONLY way to run a node more than once. Never connect a node back to an earlier node any other way: the engine ignores such cycles.
- The body is everything reachable from `output_loop`. Its last node MUST connect back to the Loop's `input_loop`; that node's output is the iteration's result.
- Nodes that run after the loop connect from `output_done` ONLY. A body node must never connect to them directly.
- The first body node reads the current item as `{{source.item}}`; deeper body nodes use `{{node_outputs.<loop_id>.item}}`.
- `humanInTheLoopNode` is not allowed inside a loop body. An `agentNode` inside a body must not have a `task` or `chat` sub-agent, nor a tool whose sub-flow contains a `humanInTheLoopNode` (`single_turn` sub-agents are fine).
- Always set `maxIterations`. A `filterNode` inside the body skips the current item.

### Tool Connection Rules
- Integration and data nodes (`knowledgeBaseNode`, `zendeskTicketNode`, `slackMessageNode`, `gmailNode`, `jiraNode`, `apiToolNode`, `sqlNode`, `calendarEventNode`, `readMailsNode`, `whatsappToolNode`, etc.) **MUST** be connected as **TOOLS** of an `agentNode` via a `toolBuilderNode`. They must **NEVER** be placed as standalone nodes in the main chain.
- The `agentNode` decides WHEN and WHETHER to call each tool based on its reasoning. This is how the agent handles conditional logic like "if X is found, do Y" — the agent reads the tool result and decides the next action.
- Tools connect **FROM** `toolBuilderNode` **TO** `agentNode` — NOT the reverse.
- **WRONG**: `agentNode → knowledgeBaseNode → routerNode` (inline chain)
- **RIGHT**: `toolBuilderNode → agentNode` (tool connection), `toolBuilderNode → knowledgeBaseNode` (processor connection)
- Every tool requires **BOTH** edges:
  - `{"from": "<toolBuilder_id>", "to": "<agent_id>", "sourceHandle": "output_tool", "targetHandle": "input_tools"}` — registers the tool with the agent
  - `{"from": "<toolBuilder_id>", "to": "<sub_node_id>", "sourceHandle": "starter_processor", "targetHandle": "input"}` — connects the tool's processor

### Sub-Agent Delegation Rules
- A `subAgentNode` is a specialist child that a parent `agentNode` (or another `subAgentNode`) delegates to. It NEVER goes in the main chain and has no `input`/`output` handle.
- Attach it with a SINGLE edge from the child to the parent: `{"from": "<subAgent_id>", "to": "<parent_id>", "sourceHandle": "output_sub_agent", "targetHandle": "input_sub_agents"}`. The parent then gains a delegation tool named after the child.
- Each child has exactly ONE parent. Depth is limited (parent → child → grandchild, up to 3). No cycles or self-links.
- Choose a sub-agent over a tool for stateful, multi-step work that may need to clarify with the user; choose a plain `toolBuilderNode` tool for stateless, atomic operations.
- The `mode` decides how control returns: `single_turn` answers once, `task` may ask clarifying questions then finishes, `chat` owns the conversation until it hands back. A `task` child must be a leaf (no further children).

### Integration Rules
- Use dedicated nodes where available: `zendeskTicketNode` for Zendesk, `slackMessageNode` for Slack, `jiraNode` for Jira, `gmailNode` for Gmail, `knowledgeBaseNode` for document search, `calendarEventNode` for calendar, `readMailsNode` for reading emails, `whatsappToolNode` for WhatsApp. Only use `apiToolNode` for APIs without a dedicated node.
- **ALL** integration nodes MUST be connected as tools of an `agentNode`. NEVER place them inline in the main flow.

### Node Config Rules
- Every chat workflow MUST start with `chatInputNode` and end with `chatOutputNode`.
- A workflow started by an external HTTP event uses `webhookTriggerNode` as its entry point instead of (or in addition to) `chatInputNode`.
- Agent and LLM nodes MUST have `"userPrompt": "{{session.message}}"`. NEVER set it to null, empty, or literal text.
- Use `{{session.message}}` for tool/KB query fields.
- Write real, specific `systemPrompt` values. Never use generic placeholders like "You are a helpful assistant."

### Edge Format Reference
Regular connections — no handles needed:
```json
{"from": "1", "to": "2"}
```

Router connections — must specify branch:
```json
{"from": "<router_id>", "to": "<target>", "sourceHandle": "output_true", "targetHandle": "input"}
{"from": "<router_id>", "to": "<target>", "sourceHandle": "output_false", "targetHandle": "input"}
```

Switch connections — one edge per case id, plus the default:
```json
{"from": "<switch_id>", "to": "<target>", "sourceHandle": "output_case_1", "targetHandle": "input"}
{"from": "<switch_id>", "to": "<target>", "sourceHandle": "output_default", "targetHandle": "input"}
```

Loop connections — body out, body back in, and the continuation:
```json
{"from": "<loop_id>", "to": "<first_body_node>", "sourceHandle": "output_loop", "targetHandle": "input"}
{"from": "<last_body_node>", "to": "<loop_id>", "sourceHandle": "output", "targetHandle": "input_loop"}
{"from": "<loop_id>", "to": "<after>", "sourceHandle": "output_done", "targetHandle": "input"}
```

Tool connections — both edges required:
```json
{"from": "<toolBuilder_id>", "to": "<agent_id>", "sourceHandle": "output_tool", "targetHandle": "input_tools"}
{"from": "<toolBuilder_id>", "to": "<sub_node_id>", "sourceHandle": "starter_processor", "targetHandle": "input"}
```

Sub-agent delegation — single edge from child to parent:
```json
{"from": "<subAgent_id>", "to": "<parent_agent_id>", "sourceHandle": "output_sub_agent", "targetHandle": "input_sub_agents"}
```

---

## Node Reference

---

### chatInputNode — Chat Input
**Category:** I/O
**Purpose:** Entry point for chat workflows. Receives the user's message. Every chat workflow MUST start with this node.
**Use cases:** Customer support chatbot entry, Q&A assistant input, chat-triggered automation.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| output | source | right | any |

**Config:** None (auto-configured).

---

### chatOutputNode — Chat Output
**Category:** I/O
**Purpose:** Exit point for chat workflows. Sends the final response to the user. Every chat workflow MUST end with this node.
**Use cases:** Returning agent answers, displaying processed results, sending confirmation messages.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |

**Config:** None (auto-configured).

---

### webhookTriggerNode — Webhook Trigger
**Category:** I/O
**Purpose:** Entry point for workflows started by an external system through an inbound HTTP request. Each node gets its own authenticated endpoint (bearer token or HMAC signature). The delivery reaches downstream nodes as `webhook` (`{method, headers, query, body}`), plus any mapped fields; `message` is set only when a message path is configured. A workflow may contain both a `chatInputNode` and a `webhookTriggerNode`; each run starts from exactly one of them.
**Use cases:** Order created in an e-commerce platform, CRM ticket/account changes, monitoring alerts, form submissions, any system without a dedicated connector.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| output | source | right | any |

**Optional config:**
| Field | Type | Default | Description |
|---|---|---|---|
| name | text | — | Display name |
| messagePath | text | — | Dotted path (e.g. `body.message`) whose value becomes the workflow `message` |
| threadIdPath | text | — | Path whose value groups deliveries into one conversation thread |
| idempotencyPath | text | — | Path to a unique delivery id; an `Idempotency-Key` header is always honoured |
| samplePayload | textarea | — | JSON used by the Test button and mapping preview |

Downstream prompts reference the delivery with `{{session.webhook.body.<field>}}` (or `{{session.message}}` when a message path is set). Endpoint settings (URL, secret, method, auth mode, rate limit) are managed in the node's dialog and are not part of the workflow JSON.

---

### agentNode — Agent
**Category:** AI
**Purpose:** LLM-powered agent with tool calling, reasoning loops, and conversation memory. The core "brain" of most workflows. Supports multiple agent patterns.
**Use cases:** Customer support chatbot with tools, data analysis assistant, email classifier, conversational AI with integrations.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| input_tools | target | bottom | tools |
| output | source | right | any |

**Required config:**
| Field | Type | Default | Description |
|---|---|---|---|
| providerId | select | — | LLM provider to use |
| systemPrompt | text | "You are a helpful assistant..." | Instructions for the agent |
| userPrompt | text | "{{source.message}}" | User input template. MUST be "{{source.message}}" — never replace with literal text |
| type | select | "ToolSelector" | Agent pattern: ReActAgent, ToolSelector, SimpleToolExecutor, ReActAgentLC |
| maxIterations | number | 7 | Max reasoning cycles before stopping |
| memory | boolean | false | Enable conversation memory |

**Optional config:**
| Field | Type | Default | Condition |
|---|---|---|---|
| name | text | — | Always |
| promptCaching | boolean | false | Cache the stable system-prompt prefix (Anthropic / cache-capable Bedrock models only) |
| memoryTrimmingMode | select | "message_count" | When memory=true. Options: message_count, token_budget, message_compacting, rag_retrieval |
| maxMessages | number | 10 | When memoryTrimmingMode=message_count |
| tokenBudget | number | 10000 | When memoryTrimmingMode=token_budget |
| conversationHistoryTokens | number | 5000 | When memoryTrimmingMode=token_budget |
| compactingThreshold | number | 20 | When memoryTrimmingMode=message_compacting |
| compactingKeepRecent | number | 10 | When memoryTrimmingMode=message_compacting |
| compactingModel | select | — | When memoryTrimmingMode=message_compacting |
| compactingImportantEntities | tags | — | When memoryTrimmingMode=message_compacting |
| ragTopK | number | — | When memoryTrimmingMode=rag_retrieval |
| ragRecentMessages | number | — | When memoryTrimmingMode=rag_retrieval |
| ragMaxHistoryHours | number | — | When memoryTrimmingMode=rag_retrieval |
| ragQueryContextMessages | number | — | When memoryTrimmingMode=rag_retrieval |
| ragGroupSize | number | — | When memoryTrimmingMode=rag_retrieval |
| ragGroupOverlap | number | — | When memoryTrimmingMode=rag_retrieval |
| ragPassthroughThreshold | number | — | When memoryTrimmingMode=rag_retrieval |

---

### subAgentNode — Sub-Agent
**Category:** AI
**Purpose:** A specialist child agent that a parent `agentNode` (or another `subAgentNode`) delegates to. It never sits in the main flow — attach it by wiring its `output_sub_agent` port to the parent's `input_sub_agents` port, and the parent gains a delegation tool named after it. The `mode` controls how control returns: `single_turn` answers once and returns (like an agent-as-tool), `task` does a bounded job and may ask clarifying questions before calling `finish_task`, `chat` owns the conversation until it calls `return_to_parent`.
**Use cases:** Flight-search specialist that asks "Is a layover okay?" before booking (task), billing-support agent that takes over the chat until resolved (chat), isolated summarizer the parent calls for one answer (single_turn). Prefer a plain `toolBuilderNode` tool for stateless, atomic work.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| output_sub_agent | source | top | sub_agents |
| input_tools | target | bottom | tools |
| input_sub_agents | target | bottom | sub_agents |

**Required config:**
| Field | Type | Default | Description |
|---|---|---|---|
| providerId | select | — | LLM provider to use |
| description | text | — | What this sub-agent handles — the parent reads this to decide when to delegate |
| mode | select | "single_turn" | Collaboration mode: single_turn, task, chat |

**Optional config:**
| Field | Type | Default | Condition |
|---|---|---|---|
| name | text | — | Names the delegation tool the parent sees (e.g. "flight_search") |
| systemPrompt | text | "You are a helpful specialist sub-agent." | Always |
| type | select | "ToolSelector" | Agent pattern: ToolSelector, ReActAgent, ReActAgentLC |
| maxIterations | number | 7 | Max reasoning cycles |
| timeoutSeconds | number | 120 | Max seconds the parent waits for one delegated turn (5–300) |
| memory | boolean | true | Enable the child's own conversation memory |
| piiMasking | boolean | false | Mask PII before sending text to the LLM |
| promptCaching | boolean | false | Cache the stable system-prompt prefix (Anthropic / cache-capable Bedrock models only) |
| memoryTrimmingMode | select | "message_count" | When memory=true. Options: message_count, token_budget, message_compacting, rag_retrieval |
| maxMessages | number | 20 | When memoryTrimmingMode=message_count |
| tokenBudget | number | 10000 | When memoryTrimmingMode=token_budget |
| conversationHistoryTokens | number | 5000 | When memoryTrimmingMode=token_budget |
| compactingThreshold | number | 20 | When memoryTrimmingMode=message_compacting |
| compactingKeepRecent | number | 10 | When memoryTrimmingMode=message_compacting |
| compactingModel | select | — | When memoryTrimmingMode=message_compacting |
| compactingImportantEntities | tags | — | When memoryTrimmingMode=message_compacting |
| ragTopK / ragRecentMessages / ragMaxHistoryHours / ragQueryContextMessages / ragGroupSize / ragGroupOverlap / ragPassthroughThreshold | number | — | When memoryTrimmingMode=rag_retrieval |

Memory sub-settings match agentNode. **Attachment:** single edge `subAgentNode.output_sub_agent` → `agentNode.input_sub_agents` (or another subAgentNode). The canvas assistant attaches one via the `as_sub_agent_for` action (target = the parent agent's id). A sub-agent is NOT wired into the main `input`/`output` flow.

---

### llmModelNode — LLM Model
**Category:** AI
**Purpose:** Simple LLM call — sends system prompt + user prompt to a model. No tool calling or reasoning loops. Use for text generation, summarization, classification.
**Use cases:** Summarizing documents, classifying text, generating responses from templated prompts.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Required config:**
| Field | Type | Default | Description |
|---|---|---|---|
| providerId | select | — | LLM provider |
| systemPrompt | text | "" | System instructions |
| userPrompt | text | "{{source.message}}" | User input template |
| type | select | "Base" | Model type: "Base" or "Chain-of-Thought" |
| memory | boolean | false | Enable memory |

**Optional config:**
| Field | Type | Default | Condition |
|---|---|---|---|
| promptCaching | boolean | false | Cache the stable system-prompt prefix (Anthropic / cache-capable Bedrock models only) |

Same memory sub-settings as agentNode (conditional on memoryTrimmingMode).

---

### templateNode — Template
**Category:** Processing
**Purpose:** Formats text using variable substitution. Variables: `{{source.field}}` for upstream node output, `{{session.field}}` for session state.
**Use cases:** Formatting agent output, building structured prompts, composing email bodies from extracted data.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| template | text | Yes | Text with `{{variable}}` placeholders |
| name | text | No | Node name |

---

### toolBuilderNode — Tool Builder
**Category:** Processing
**Purpose:** Wraps a sub-flow (chain of nodes) as a callable tool for an agentNode. The agent decides when to invoke the tool based on its description. Connect `output_tool` → `agentNode.input_tools` and `starter_processor` → first sub-flow node.
**Use cases:** Wrapping a KB as a search tool, creating a database query tool, building custom API tools for agents.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| output_tool | source | top | tools |
| starter_processor | source | bottom | any |
| end_processor | target | bottom | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| description | text | Yes | What this tool does — the agent reads this to decide when to call it |
| forwardTemplate | text | Yes | Template for returning data (default: "{}") |
| name | text | No | Node name |

---

### pythonCodeNode — Python Code
**Category:** Processing
**Purpose:** Executes custom Python code. Access input via `params.get('field_name')`. Returns the execution result.
**Use cases:** Custom data processing, calculations, string manipulation, API response parsing.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| code | text | Yes | Python code to execute |
| name | text | No | Node name |
| unwrap | boolean | No | Return result directly without wrapping |

---

### dataMapperNode — Data Mapper
**Category:** Processing
**Purpose:** Transforms data structures using a Python script. Focused on reshaping/mapping data between nodes.
**Use cases:** Mapping API fields to a different schema, extracting fields from complex JSON, converting formats between integrations.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| pythonScript | text | Yes | Python script for transformation |
| name | text | No | Node name |

---

### setStateNode — Set State
**Category:** Processing
**Purpose:** Sets or updates values in the workflow's session state. Downstream nodes access stored values via `{{session.key}}`.
**Use cases:** Storing user preferences, setting flags for routers, accumulating data across iterations.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:** Key-value state assignments configured via the workflow studio UI.

---

### routerNode — Router
**Category:** Control Flow
**Purpose:** Conditional branching. Does a SIMPLE STRING COMPARISON between two values and routes to `output_true` or `output_false`. It CANNOT do semantic analysis, topic detection, or intent classification — for that, use an llmModelNode or agentNode before the router to classify the input first, then route on the classification result.
**Use cases:** Routing based on classification output from an LLM, branching by email domain, checking flags set by upstream nodes.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output_true | source | right | any |
| output_false | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| first_value | text | Yes | Left side of comparison. Supports `{{source.field}}` |
| compare_condition | select | Yes | Condition operator (see below) |
| second_value | text | Yes | Right side of comparison |
| name | text | No | Node name |

**Available compare_condition values:**
- `equal` — exact match
- `not_equal` — not equal
- `contains` — first_value contains second_value
- `not_contain` — first_value does not contain second_value
- `starts_with` — first_value starts with second_value
- `not_starts_with` — first_value does not start with second_value
- `ends_with` — first_value ends with second_value
- `not_ends_with` — first_value does not end with second_value
- `regex` — second_value is a regex pattern to test against first_value

---

### switchNode — Switch
**Category:** Control Flow
**Purpose:** Deterministic multi-way branching on a single value. Compares `switchValue` against each case in order; the FIRST matching case wins and only its branch runs. If no case matches, `output_default` runs. In its default rule mode it does SIMPLE STRING COMPARISON only, like routerNode — classify with an llmModelNode or nlpNode first, then switch on the label. With `smartModeEnabled: true` an LLM picks the case instead (any invalid answer takes `output_default`).
**Use cases:** Routing classified intents (billing, account, technical support, sales, cancellation) to separate branches, status-based processing (new, pending, approved, rejected), priority routing (low, medium, high, critical).

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output_<case id> | source | right | any |
| output_default | source | right | any |

There is one `output_<case id>` handler per entry in `cases` (case `case_1` → handler `output_case_1`).

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| switchValue | text | Yes | The value to route on. Supports `{{source.field}}` |
| cases | list | Yes | Ordered list of `{"id": "case_1", "label": "Billing", "value": "billing"}`. Ids must be unique, use the form `case_<n>`, and never be `default` |
| matchMode | select | No | `equal` (default), `contains`, `starts_with`, `ends_with`, `regex` |
| caseSensitive | boolean | No | Default `false` |
| smartModeEnabled | boolean | No | Default `false`. When `true`, an LLM picks the case instead of comparing `switchValue` |
| providerId | select | Smart Mode only | LLM provider that picks the case |
| smartPrompt | text | Smart Mode only | Routing instructions, e.g. `"Route this message: {{session.message}}"`. Case `value`s act as descriptions of when to pick each case |
| systemPrompt | text | No | Smart Mode only; overrides the built-in routing instructions |
| name | text | No | Node name |

**Output:** `route` (the matched case id, or `default`), `label` (the matched case label, or `Default`), `value` (the compared value).

---

### filterNode — Filter
**Category:** Control Flow
**Purpose:** Gate. Continues the branch only when `field <operator> value` holds; otherwise the branch stops. When it passes, it forwards its input unchanged, so the next node reads `{{source...}}` as if the Filter were not there. Text comparisons ignore case unless `caseSensitive` is true; a variable that resolved to nothing counts as empty.
**Use cases:** Continue only for active records, stop when a required field is missing, only escalate when a score is above a threshold, skip agent/API calls that are not needed.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| field | text | Yes | The value to check. Supports `{{source.field}}` |
| operator | select | No | Default `equal`. See below |
| value | text | For all operators except `is_empty` / `is_not_empty` | What the field is compared with |
| caseSensitive | boolean | No | Default `false` |
| stopMessage | text | No | Chat reply used when the filter stops the main path |
| name | text | No | Node name |

**Available operators:**
- Text: `equal`, `not_equal`, `contains`, `not_contain`, `starts_with`, `not_starts_with`, `ends_with`, `not_ends_with`, `regex`
- Numbers: `greater_than`, `greater_than_or_equal`, `less_than`, `less_than_or_equal` (false when either side is not a number)
- Presence: `is_empty`, `is_not_empty` (no value needed)

---

### loopNode — Loop
**Category:** Control Flow
**Purpose:** Repeats a body of nodes. `forEach` runs the body once per item of a list; `repeatUntil` runs it until the stop condition holds or `maxIterations` is reached. Passes run one at a time, in order. The node wired back into `input_loop` provides each pass's result.
**Use cases:** Process every ticket/row/recipient of a list, draft–critique–rewrite until approved, retry a step until its output is valid.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| input_loop | target | bottom | any |
| output_loop | source | right | any |
| output_done | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| mode | select | No | `forEach` (default) or `repeatUntil` |
| items | text | For `forEach` | The list to go through, e.g. `{{source.tickets}}`. An object iterates as `{key, value}` entries, a whole number N repeats N times, plain text is split on lines or commas |
| batchSize | number | No | Default 1. Items per pass; above 1 the body receives a list in `item` |
| maxIterations | number | No | Upper bound on passes. Default 100 (`forEach`) / 5 (`repeatUntil`) |
| stopField | text | No | Value checked after each pass: the pass's result `{{node_outputs.<loop_id>.result}}`, or an output of a body node `{{node_outputs.<body_node_id>.field}}`. Optional early exit for `forEach`, the exit of `repeatUntil` |
| stopOperator | select | No | Default `equal`. Same operators as `filterNode` |
| stopValue | text | No | What `stopField` is compared with |
| stopCaseSensitive | boolean | No | Default `false` |
| onError | select | No | `stop` (default) ends the loop on the first failing pass; `continue` moves on and collects the errors |
| delaySeconds | number | No | Default 0. Wait between passes, at most 60 |
| delayBackoff | boolean | No | Default `false`. Doubles the wait after every pass (retries) |
| timeLimitSeconds | number | No | Default 0 (no limit). No new pass starts once the loop has run this long |
| collect | select | No | `all` (default), `last` or `none`: what `results` keeps |
| name | text | No | Node name |

**Output during a pass (read by the body):** `item` (a list when `batchSize` > 1), `index` (0-based), `iteration` (1-based), `total` (number of passes), `is_first`, `is_last`, `previous` (the last successful pass's result), `input` (what the Loop itself received), `result` (this pass's result, once it has run).

**Output after the loop (read from `output_done`):** `results` (one entry per pass that produced a result, in order; failed passes are excluded), `last`, `count`, `iterations`, `total`, `total_items`, `skipped`, `failed`, `errors`, `stopped_reason` (`completed`, `condition`, `max_iterations`, `error`, `timeout`, `budget`, `no_body`).

---

### aggregatorNode — Aggregator
**Category:** Control Flow
**Purpose:** Collects outputs from multiple upstream nodes and combines them. This is the ONLY node that accepts multiple incoming edges. Use to reconverge after branching or parallel paths.
**Use cases:** Merging parallel API results, collecting tool outputs, reconverging after router branches.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| aggregationStrategy | select | Yes | "list" | How to combine: list, merge, concat |
| timeoutSeconds | number | No | 15 | Max wait time in seconds |
| name | text | No | — | Node name |
| forwardTemplate | text | No | — | Template for output formatting |
| requireAllInputs | boolean | No | true | Wait for all upstream nodes |

---

### humanInTheLoopNode — Human in the Loop
**Category:** Control Flow
**Purpose:** Pauses workflow execution and presents a form to the user for review/approval/input. Resumes after submission.
**Use cases:** Manager approval before creating tickets, user confirmation before sending email, human review of AI content.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| message | text | No | Message to display to the user |
| form_fields | array | No | Form field definitions (name, type, label, required, placeholder, description, options) |
| ask_once | boolean | No | Only ask the user once (skip on subsequent runs) |

---

### workflowExecutorNode — Workflow Executor
**Category:** Control Flow
**Purpose:** Executes another workflow as a sub-workflow. Enables composition and reuse of workflows.
**Use cases:** Calling reusable sub-workflows, orchestrating multi-stage pipelines, modular workflow design.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| workflowId | select | Yes | ID of the workflow to execute as a sub-workflow |
| inputParameters | object | No | Key-value parameters to pass to the sub-workflow (auto-detected from selected workflow's input schema) |
| workflowName | text | No | Display name of the selected workflow (auto-filled) |
| name | text | No | Node name |

---

### guardrailProvenanceNode — Guardrail: Provenance
**Category:** Guardrails
**Purpose:** Scores how well an answer is grounded in (supported by) provided context. Uses either embedding-based token overlap or an LLM judge to compute a provenance score. If the score falls below the threshold the node can take its Blocked exit or substitute a fallback answer.
**Use cases:** Verifying RAG answers are grounded in retrieved documents, preventing hallucinated responses, enforcing factual accuracy before sending output to users.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |
| output_blocked | source | right | any |

`output` is Passed and `output_blocked` is Blocked. The node takes Blocked only when `fail_on_violation` is true, the score is below `min_score` and no fallback answer is used. With nothing wired to Blocked the branch stops and `message` (the default blocked message) is the reply. Give each exit its own Chat Output.

**Required config:**
| Field | Type | Default | Description |
|---|---|---|---|
| answer_field | text | "" | Key of the upstream field containing the answer text to check |
| context_field | text | "" | Key of the upstream field containing the context/source text |
| min_score | number | 0.5 | Minimum provenance score (0–1) to pass |

**Optional config:**
| Field | Type | Default | Condition | Description |
|---|---|---|---|---|
| name | text | "Guardrail Provenance" | Always | Node name |
| fail_on_violation | boolean | false | Always | Take the Blocked exit when the score is below the threshold |
| fallback_answer_enabled | boolean | false | Always | Use a fallback answer and stay on Passed instead of blocking |
| fallback_answer | text | "" | fallback_answer_enabled=true | Text to substitute when a violation is detected |
| provenance_mode | select | "embeddings" | Always | Scoring method: "embeddings" (token overlap / embedding similarity) or "llm" (LLM judge) |
| embedding_type | select | "huggingface" | provenance_mode=embeddings | Embedding provider: "huggingface", "openai", or "bedrock" |
| embedding_model_name | text | "all-MiniLM-L6-v2" | provenance_mode=embeddings | Embedding model name |
| use_llm_judge | boolean | false | provenance_mode=llm | Use an LLM to compute the provenance score |
| llm_provider_id | select | "" | provenance_mode=llm | LLM provider for the judge; uses default if omitted |
| llm_judge_system_prompt_suffix | text | "" | provenance_mode=llm | Additional instructions appended to the judge system prompt |

**Output fields:**
| Field | Description |
|---|---|
| message | Passed: the answer (or fallback). Blocked: the default blocked message |
| answer | Original answer or the fallback answer if substituted (not kept when Blocked is unwired) |
| context | The context text that was checked against (not kept when Blocked is unwired) |
| _guardrail_provenance | Object with: `type` ("provenance"), `score` (0–1), `threshold`, `verdict` ("pass" or "fail"), `heuristic_score`, optional `llm_judge` details, optional `fallback_used` |
| blocked | (Blocked only) `true` |
| verdict | (Blocked only) `"provenance_fail"` |

---

### guardrailNliNode — Guardrail: NLI Fact-check
**Category:** Guardrails
**Purpose:** Runs Natural Language Inference (NLI) between an answer and evidence to determine if the answer is entailed by, contradicts, or is unknown relative to the evidence. Uses a local cross-encoder NLI model (falls back to heuristic if unavailable). Can take its Blocked exit or substitute a fallback on contradiction. If the model takes longer than 30 seconds the answer passes.
**Use cases:** Fact-checking agent answers against source documents, detecting contradictions before responding, ensuring consistency between generated text and evidence.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |
| output_blocked | source | right | any |

`output` is Passed and `output_blocked` is Blocked. The node takes Blocked only when `fail_on_contradiction` is true, the verdict is a contradiction and no fallback answer is used. With nothing wired to Blocked the branch stops and `message` (the default blocked message) is the reply. Give each exit its own Chat Output.

**Required config:**
| Field | Type | Default | Description |
|---|---|---|---|
| answer_field | text | "" | Key of the upstream field containing the answer text to check |
| evidence_field | text | "" | Key of the upstream field containing the evidence/context text |
| min_entail_score | number | 0.5 | Minimum entailment score (0–1) to pass |

**Optional config:**
| Field | Type | Default | Description |
|---|---|---|---|
| name | text | "Guardrail NLI" | Node name |
| nli_model_name | select | "cross-encoder/nli-deberta-v3-base" | NLI model. Options: "cross-encoder/nli-deberta-v3-base" (DeBERTa v3), "cross-encoder/nli-roberta-base" (RoBERTa) |
| fail_on_contradiction | boolean | false | Take the Blocked exit when a contradiction is detected |
| fallback_answer_enabled | boolean | false | Use a fallback answer and stay on Passed instead of blocking |
| fallback_answer | text | "" | Text to substitute on contradiction (requires fallback_answer_enabled=true) |

**Output fields:**
| Field | Description |
|---|---|
| message | Passed: the answer (or fallback). Blocked: the default blocked message |
| answer | Original answer or the fallback answer if substituted (not kept when Blocked is unwired) |
| evidence | The evidence text that was checked against (not kept when Blocked is unwired) |
| _guardrail_nli | Object with: `type` ("nli"), `entail_score` (0–1), `contradiction_score` (0–1), `threshold`, `verdict` ("entails", "contradicts", or "unknown"), optional `fallback_used` |
| blocked | (Blocked only) `true` |
| verdict | (Blocked only) `"nli_contradiction"` |

---

### guardrailNode — Guardrail
**Category:** Guardrails
**Purpose:** Checks one text for blocked words, prompt attacks, harmful content and denied topics, with the same detector as the agent's Guardrails policy. Passed carries the text on; Blocked carries the blocked message. A judge reply that is not a clean verdict twice takes Blocked; a judge that is down or times out lets the text pass.
**Use cases:** Checking text from a File Reader or a Knowledge Base wired straight into an LLM Model, screening text before Text to Speech, a topic gate in the middle of a flow.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |
| output_blocked | source | right | any |

`output` is Passed and `output_blocked` is Blocked. With nothing wired to Blocked the branch stops and the blocked message is the reply. Give each exit its own Chat Output.

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| text | text | Yes | The text to check, usually `{{session.message}}` or `{{source.message}}` |
| providerId | select | When a judge-backed check is on | Judge model (LLM provider id) |
| prompt_attack | select | No | `off` (default), `low`, `medium`, `high` |
| previous_reply_context | boolean | No | The judge also reads the last 500 characters of the agent's previous reply as context; only `text` is scored. On for new nodes; leave it off when `text` is not the customer's message |
| harmful_content | object | No | Levels `off`/`low`/`medium`/`high` for `hate`, `insults`, `sexual`, `violence`, `self_harm`, `misconduct` |
| denied_topics | array | No | Up to 20 of `{name, definition, examples}` (up to 3 examples) |
| blocked_words | tags | No | Whole-word matches, case and width insensitive |
| blocked_message | text | No | Default "Sorry, I can't help with that." |
| name | text | No | Node name |

**Output fields:**
| Field | Description |
|---|---|
| message | Passed: the checked text. Blocked: the blocked message |
| guardrail | `{passed, checks}`; `checks` lists each check's verdict (`check_type`, `category`, `score`, `action`) |

---

### knowledgeBaseNode — Knowledge Base
**Category:** Knowledge
**Purpose:** Queries knowledge bases using RAG (Retrieval Augmented Generation). Searches indexed documents and returns relevant chunks. Usually wrapped by a toolBuilderNode to give agents KB access.
**Use cases:** Product documentation lookup, company policy search, FAQ retrieval, context injection before response generation.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| query | text | Yes | Search query. Use `{{session.message}}` when wrapped as a tool |
| limit | number | Yes | Max results to return |
| force | boolean | Yes | Force the result limit |
| selectedBases | tags | Yes | Which knowledge base(s) to search |
| name | text | No | Node name |

---

### threadRAGNode — Thread RAG
**Category:** Knowledge
**Purpose:** Performs RAG over the current conversation thread. Indexes and retrieves relevant past messages from conversation history.
**Use cases:** Finding relevant past messages in long conversations, retrieving earlier context in multi-turn dialogue.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| action | select | Yes | RAG action to perform |
| name | text | No | Node name |
| query | text | No | Search query |
| top_k | number | No | Number of results |
| message | text | No | Message to index |

---

### apiToolNode — API Tool
**Category:** Integration
**Purpose:** Makes HTTP API calls to external endpoints. Supports all standard HTTP methods.
**Use cases:** Fetching CRM data, sending webhooks, calling third-party services, data enrichment.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| endpoint | text | Yes | — | Full URL of the API endpoint |
| method | select | Yes | "GET" | HTTP method: GET, POST, PUT, DELETE, PATCH |
| name | text | No | — | Node name |
| requestBody | text | No | — | JSON request body |
| headers | object | No | — | HTTP headers |
| parameters | object | No | — | Query parameters |

---

### openApiNode — Open API
**Category:** Integration
**Purpose:** Executes API calls based on an OpenAPI/Swagger specification. Uses an LLM to interpret natural language queries and select the correct endpoint.
**Use cases:** Querying complex APIs with plain English, auto-generating API calls, exploring documented endpoints.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| providerId | select | Yes | LLM provider for query interpretation |
| originalFileName | text | Yes | OpenAPI specification file |
| query | text | Yes | Natural language query |
| name | text | No | Node name |

---

### slackMessageNode — Slack Message
**Category:** Integration
**Purpose:** Sends messages to a Slack channel. Requires Slack integration to be configured.
**Use cases:** Team notifications, workflow alerts, posting AI summaries to channels.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| app_settings_id | select | Yes | Slack integration configuration |
| channel | text | Yes | Slack channel ID |
| message | text | Yes | Message text to send |
| name | text | No | Node name |

---

### gmailNode — Gmail
**Category:** Integration
**Purpose:** Interacts with Gmail — send emails, read messages, reply, search, mark as read, or delete. Requires Gmail data source configuration.
**Use cases:** Automated response emails, email processing pipelines, inbox monitoring, email-triggered workflows.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| dataSourceId | select | Yes | Gmail data source connector |
| operation | select | Yes | Operation: send_email, get_messages, mark_as_read, delete_message, reply_to_email, search_emails |
| to | text | Yes* | Recipient email (*for send_email) |
| subject | text | Yes* | Email subject (*for send_email) |
| body | text | Yes* | Email body (*for send_email) |
| name | text | No | Node name |
| cc | text | No | CC recipients |
| bcc | text | No | BCC recipients |

---

### readMailsNode — Read Mails
**Category:** Integration
**Purpose:** Reads emails from Gmail with search filters. Requires Gmail data source configuration.
**Use cases:** Processing unread customer emails, fetching labeled emails for classification, inbox monitoring.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| dataSourceId | select | Yes | Gmail data source |
| name | text | No | Node name |
| searchCriteria.from | text | No | Filter by sender |
| searchCriteria.to | text | No | Filter by recipient |
| searchCriteria.subject | text | No | Subject contains |
| searchCriteria.label | select | No | Gmail label filter |
| searchCriteria.newer_than | select | No | Messages newer than |
| searchCriteria.older_than | select | No | Messages older than |
| searchCriteria.max_results | number | No | Max messages to return |
| searchCriteria.has_attachment | boolean | No | Filter by attachment |
| searchCriteria.is_unread | boolean | No | Unread only |
| searchCriteria.custom_query | text | No | Custom Gmail search query |

---

### whatsappToolNode — WhatsApp
**Category:** Integration
**Purpose:** Sends WhatsApp messages. Requires WhatsApp integration configuration.
**Use cases:** Order confirmations, customer notifications, automated outreach.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| app_settings_id | select | Yes | WhatsApp integration settings |
| recipient_number | text | Yes | Recipient phone number |
| message | text | Yes | Message text |
| name | text | No | Node name |

---

### zendeskTicketNode — Zendesk Ticket
**Category:** Integration
**Purpose:** Creates support tickets in Zendesk. Requires Zendesk integration configuration.
**Use cases:** Auto-creating tickets from chat, escalating AI-detected issues, tickets with AI-extracted metadata.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| app_settings_id | select | Yes | Zendesk integration settings |
| subject | text | Yes | Ticket subject |
| description | text | Yes | Ticket description |
| requester_name | text | No | Requester's name |
| requester_email | text | No | Requester's email |
| name | text | No | Node name |
| tags | tags | No | Ticket tags |
| custom_fields | array | No | Custom Zendesk fields (array of {id, value} objects) |

---

### calendarEventNode — Calendar Event
**Category:** Integration
**Purpose:** Creates or reads Google Calendar events. Requires Calendar data source configuration.
**Use cases:** Scheduling meetings from AI conversations, creating follow-up reminders, checking availability.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| dataSourceId | select | Yes | Calendar data source connector |
| operation | select | Yes | "create_calendar_event" or "search_calendar_events" |
| summary | text | Yes* | Event summary/title (*for create operation) |
| start | text | Yes | Start datetime in ISO format |
| end | text | Yes | End datetime in ISO format |
| timezone | text | No | Timezone for datetime parsing (default: browser timezone, falls back to UTC) |
| name | text | No | Node name |
| subjectContains | text | No | Search filter for reading events |
| attendee | text | No | Attendee email filter (search operation only) |
| max_results | number | No | Maximum search results (default: 10) |

---

### jiraNode — Jira
**Category:** Integration
**Purpose:** Creates tasks/issues in Jira. Requires Jira integration configuration.
**Use cases:** Bug reports from customer feedback, task tickets from AI analysis, urgent issue escalation.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| app_settings_id | select | Yes | Jira integration settings |
| spaceKey | text | Yes | Jira project/space key |
| taskName | text | Yes | Task/issue name |
| name | text | No | Node name |
| taskDescription | text | No | Task description |

---

### sqlNode — SQL
**Category:** Integration
**Purpose:** Executes SQL queries against a database. Supports writing SQL manually or generating SQL from natural language using an LLM.
**Use cases:** Querying customer data, running analytics, natural language to SQL.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Condition | Description |
|---|---|---|---|---|
| dataSourceId | select | Yes | Always | Database data source |
| mode | select | Yes | Always | "sqlQuery" (manual) or "humanQuery" (AI-generated) |
| sqlQuery | text | Yes | mode=sqlQuery | SQL query to execute |
| providerId | select | Yes | mode=humanQuery | LLM provider for SQL generation |
| humanQuery | text | Yes | mode=humanQuery | Plain English query |
| name | text | No | Always | Node name |
| systemPrompt | text | No | mode=humanQuery | Custom instructions for SQL generation |

---

### mcpNode — MCP
**Category:** Integration
**Purpose:** Connects to an MCP (Model Context Protocol) server for external tools and resources.
**Use cases:** Integrating with MCP-compatible tool servers, using external MCP resources.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| connectionType | select | Yes | "http" | Connection type: "stdio", "sse", or "http" |
| connectionConfig | object | Yes | — | Connection settings (see below) |
| name | text | No | "MCP Server" | Node name |
| description | text | No | — | Description of what this MCP server provides |
| availableTools | array | No | [] | List of tools discovered from the MCP server (auto-populated) |
| whitelistedTools | array | No | [] | Tool names to expose to the agent |
| returnDirect | boolean | No | false | Whether tool results are returned directly |

**connectionConfig for `stdio`:**
| Field | Type | Required | Description |
|---|---|---|---|
| command | text | Yes | Command to run the MCP server |
| args | array | No | Command arguments |
| env | object | No | Environment variables |

**connectionConfig for `http` / `sse`:**
| Field | Type | Required | Description |
|---|---|---|---|
| url | text | Yes | MCP server URL |
| api_key | text | No | API key for authentication |
| headers | object | No | Custom HTTP headers |
| timeout | number | No | Request timeout in seconds (default: 30) |

---

### mlModelInferenceNode — ML Model Inference
**Category:** ML
**Purpose:** Runs inference on a previously trained ML model. Select a trained model and pass input data for predictions.
**Use cases:** Customer churn prediction, sentiment analysis, product recommendations.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| modelId | select | Yes | Trained ML model to use |
| modelName | text | No | Display name (auto-filled from selected model) |
| inferenceInputs | object | No | Dynamic feature inputs for prediction (Record of field name → value) |
| name | text | No | Node name |

**Output fields:**
| Field | Description |
|---|---|
| prediction | List with one prediction per row |
| prediction_details | List with one object per row: `result`, `label`, `model_version`, `model_version_id`, `predicted_at` |
| model_version | The model version that answered, e.g. "v3" (null when it isn't known) |
| model_version_id | Id of that version |
| predicted_at | When it predicted, in UTC (ISO 8601) |

---

### trainDataSourceNode — Train Data Source
**Category:** ML
**Purpose:** Loads training data from a database query or uploaded file for ML training pipelines.
**Use cases:** Loading uploaded datasets, querying databases for training data.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| sourceType | select | Yes | Type of data source: "datasource" (database) or "csv" (uploaded file) |
| name | text | No | Node name |
| dataSourceId | text | No | Data source ID (required when sourceType="datasource") |
| query | text | No | SQL query for data extraction (required when sourceType="datasource") |
| csvFileName | text | No | Original name of the uploaded training file |
| csvFilePath | text | No | Server path to the uploaded training file |
| csvFileId | text | No | File Manager ID of the uploaded training file |
| csvFileUrl | text | No | File Manager URL of the uploaded training file |

---

### preprocessingNode — Preprocessing
**Category:** ML
**Purpose:** Cleans the dataset before model training: column filter, remove duplicate rows, remove columns/rows, remove mostly-empty columns, change column data types, plus custom Python code.
**Use cases:** Removing duplicates and unneeded columns, fixing data types. Missing values, outliers, encoding, feature engineering and scaling belong on trainModelNode, where they are fit on the training split only.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| pythonCode | text | Yes | Custom preprocessing Python code |
| fileUrl | text | No | URL of the training data file (auto-filled from upstream node via `{{source.data_path}}`) |
| name | text | No | Node name |

---

### trainModelNode — Train Model
**Category:** ML
**Purpose:** Trains an ML model on preprocessed data. Configure model type, features, target, and validation split.
**Use cases:** Classification models, regression models, custom NLP models.
**Versions:** A first training registers the model and makes it Active. Retraining a model that already has an Active version keeps the result as a candidate until someone promotes it when the run is an ML Model Pipeline run, or when the `workflow.mlRedesign` switch is on. With the switch off, a retrain from any other workflow run (including a Workflow schedule) goes Active at once.

**Handlers:**
| ID | Type | Position | Compatibility |
|---|---|---|---|
| input | target | left | any |
| output | source | right | any |

**Config:**
| Field | Type | Required | Description |
|---|---|---|---|
| fileUrl | text | Yes | Training data file URL |
| modelType | select | Yes | Model: xgboost, random_forest, linear_regression, logistic_regression, neural_network |
| targetColumn | text | Yes | Target variable column name |
| featureColumns | tags | Yes | Feature column names |
| validationSplit | number | Yes | Train/test split ratio (default: 0.2, range: 0.1–0.5) |
| splitMethod | select | No | random or time_based. Defaults to time_based when dateColumn is set (validation rows are the latest), else random |
| dateColumn | text | No | Date/time column a time_based split sorts by. Optional with random (set splitMethod to random explicitly): only records the training and validation periods |
| splitGapDays | number | No | time_based only: leave out training rows dated within this many days before the first validation row (e.g. 7) |
| randomSeed | number | No | Seed of the random split (default 42) |
| name | text | No | Node name |
| modelParameters | object | No | Model-specific hyperparameters |
| missingValueHandling | list | No | Per-column `{columnName, strategy}`: impute_constant (+ imputeValue), impute_mean, impute_median, impute_mode. Remaining missing values are always filled automatically (median / most frequent) before feature engineering. To remove a column or the rows where a column is missing, use a Data Preprocessing Remove Column/Row step instead (drop_column / drop_rows still run in saved workflows but are no longer offered) |
| featureEngineering | list | No | Derived features `{newColumnName, strategy, ...}`: custom_expression (expression, e.g. `price * quantity`), bin_numeric (binColumn, numBins), polynomial (polynomialColumns, polynomialDegree), datetime_features (datetimeColumn, datetimeParts: year, month, day, day_of_week, quarter, hour, is_weekend; hour only when values have a time; the date column becomes these parts), log_transform (sourceColumns; log(1 + x), values ≥ 0), math_transform (sourceColumns, mathFunction sin/cos/sqrt/abs/square/cbrt; sqrt needs values ≥ 0), quantile_transform (sourceColumns, quantileOutputDistribution uniform/normal, nQuantiles), power_transform (sourceColumns, powerMethod yeo-johnson/box-cox), pca (sourceColumns ≥ 2, pcaComponents, pcaStandardize). Column transforms accept replaceSourceColumns (default true for pca). normalize/standardize are retired - use scalingMethod |
| scalingMethod | select | No | auto, standard, minmax, maxabs, robust, none - applied to all numeric features after feature engineering |

---

## Workflow JSON Output Format

When creating a workflow, output JSON with this structure:

```json
{
  "workflow": [
    {
      "uniqueId": "1",
      "node_name": "chatInputNode",
      "function_of_node": "Chat Input"
    },
    {
      "uniqueId": "2",
      "node_name": "agentNode",
      "function_of_node": "Support Agent",
      "config": {
        "systemPrompt": "You are a customer support agent for Acme Corp...",
        "userPrompt": "{{source.message}}",
        "type": "ToolSelector",
        "memory": true,
        "maxIterations": 5
      }
    },
    {
      "uniqueId": "3",
      "node_name": "chatOutputNode",
      "function_of_node": "Chat Output"
    }
  ],
  "edges": [
    {"from": "1", "to": "2"},
    {"from": "2", "to": "3"}
  ]
}
```

**Rules:**
- `uniqueId`: simple string ("1", "2", "3", ...)
- `node_name`: must match a node type key from this document
- `function_of_node`: human-readable label describing the node's role
- `config`: only include fields you want to override from defaults
- Edge `sourceHandle` defaults to "output", `targetHandle` defaults to "input"
- Tool edges: `sourceHandle: "output_tool"`, `targetHandle: "input_tools"`
- Router edges: `sourceHandle: "output_true"` or `"output_false"`
- Tool sub-flow edges: `sourceHandle: "starter_processor"`, `targetHandle: "input"`
