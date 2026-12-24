"""
Node catalog for the Workflow Builder.

Structural facts (node types, default data, handles) come from
``node_catalog.json``, which is generated from the canvas node registry by
``frontend/tests/views/AIAgents/Workflows/registry/builderNodeCatalog.test.ts``. Field metadata
(labels, select options, required flags) is merged in from the backend dialog
schemas. Only the usage notes below are hand-written.

Everything the builder agent is told about a node, and everything the validator
checks, is derived from here, so the agent, the validator and the canvas cannot
drift apart.
"""

import json
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.schemas.dynamic_form_schemas.nodes import NODE_DIALOG_SCHEMAS

_CATALOG_PATH = Path(__file__).with_name("node_catalog.json")

ENTRY_NODE_TYPES = {"chatInputNode", "webhookTriggerNode"}
OUTPUT_NODE_TYPES = {"chatOutputNode"}
AGENT_NODE_TYPES = {"agentNode", "subAgentNode", "voiceAgentNode"}
# Nodes that attach to an agent instead of sitting in the main flow.
ATTACHMENT_SOURCE_HANDLES = {"output_tool", "output_sub_agent"}
ATTACHMENT_TARGET_HANDLES = {"input_tools", "input_sub_agents"}
SUBFLOW_SOURCE_HANDLE = "starter_processor"

# Never offered to the builder agent.
HIDDEN_NODE_TYPES = {"workflowBuilderToolsNode"}

# Keys the canvas stores on a node that are not configuration.
NON_CONFIG_KEYS = {"handlers", "label", "updateNodeData"}

# Config keys that are valid but appear in neither the canvas defaults nor the
# backend dialog schema (set by dialogs conditionally).
EXTRA_CONFIG_KEYS: Dict[str, set] = {
    "*": {"name", "deactivated"},
    "agentNode": {
        "providerId", "fallbackChainId", "maxMessages", "memoryTrimmingMode",
        "tokenBudget", "conversationHistoryTokens", "compactingThreshold",
        "compactingKeepRecent", "compactingModel", "compactingImportantEntities",
    },
    "subAgentNode": {
        "providerId", "fallbackChainId", "tokenBudget", "conversationHistoryTokens",
        "compactingThreshold", "compactingKeepRecent", "compactingModel",
        "compactingImportantEntities", "inputSchema",
    },
    "llmModelNode": {
        "providerId", "fallbackChainId", "maxMessages", "memoryTrimmingMode",
        "tokenBudget", "conversationHistoryTokens",
    },
    "toolBuilderNode": {"inputSchema", "returnDirect"},
    "pythonCodeNode": {"unwrap"},
    "dataMapperNode": {"mappings"},
    "zendeskTicketNode": {"app_settings_id", "custom_fields"},
    "slackMessageNode": {"app_settings_id"},
    "whatsappToolNode": {"app_settings_id"},
    "salesforceCaseNode": {"app_settings_id"},
    "jiraNode": {"app_settings_id"},
    "readMailsNode": {"dataSourceId"},
    "voiceAgentNode": {"providerId"},
}

# Fields the end user has to pick in the canvas (credentials, connections,
# resources). The builder leaves them empty; they are reported as setup steps
# rather than build errors.
SETUP_KEYS = {
    "providerId", "app_settings_id", "dataSourceId", "selectedBases", "modelId",
    "audioProviderId", "llm_provider_id", "apiToken", "authToken", "authPassword",
    "agentId",
}

SECRET_KEY_PATTERN = re.compile(r"(token|secret|password|api_?key)", re.IGNORECASE)

# Setup fields the builder can fill itself by looking the resource up.
LOOKUP_KEYS = {
    "selectedBases": "knowledge_bases",
    "app_settings_id": "integrations",
    "dataSourceId": "data_sources",
}

# Fields whose canvas default is example text. A node still holding it was never configured.
PLACEHOLDER_FIELDS: Dict[str, List[str]] = {
    "pythonCodeNode": ["code"],
    "dataMapperNode": ["pythonScript"],
    "templateNode": ["template"],
}

# Text fields that must not be empty for the node to do anything useful.
REQUIRED_CONFIG: Dict[str, List[str]] = {
    "agentNode": ["systemPrompt", "userPrompt"],
    "subAgentNode": ["systemPrompt", "description"],
    "llmModelNode": ["systemPrompt", "userPrompt"],
    "templateNode": ["template"],
    "routerNode": ["first_value", "second_value"],
    "filterNode": ["field"],
    "pythonCodeNode": ["code"],
    "knowledgeBaseNode": ["query"],
    "toolBuilderNode": ["description"],
    "slackMessageNode": ["message"],
    "webSearchNode": ["query"],
    "webScraperNode": ["url"],
    "apiToolNode": ["endpoint"],
}

# Human in the loop form fields: the types the canvas form editor offers (HumanInTheLoopDialog;
# "textarea" is held back there until every deployed chat widget renders it). The canvas and
# the chat widget read a select option's `value` and `label` only, so an option without them
# shows as an empty row and an empty choice.
FORM_FIELD_TYPES = ("text", "number", "select", "boolean", "date")

# Hand-written usage notes: what the node is for and the wiring rules the
# schema alone does not convey.
NODE_NOTES: Dict[str, str] = {
    "chatInputNode": "Entry point of a chat workflow. Exactly one per workflow. Its inputSchema defines the session variables ({{session.message}} is always present).",
    "webhookTriggerNode": "Entry point for workflows started by an external HTTP request instead of a chat message.",
    "chatOutputNode": "Sends the reply to the user. Every branch of a chat workflow must end in its own Chat Output; branches are never merged into one output without an aggregatorNode.",
    "agentNode": "LLM agent that reasons, keeps memory and calls tools. Use type \"ReActAgentLC\". userPrompt is normally {{session.message}} (the user's message). Tools attach with add_tool; delegates attach as subAgentNode. providerId is filled in automatically. Its output is {\"message\": <the reply>, \"steps\": [...], \"tools_used\": [...]}: the next node reads the reply as {{source.message}} (in Python, params.get(\"source.message\")); there is no source.result or source.data. Memory is on by default; the builder turns it off for an agent whose reply goes to a code, switch, router or filter step, because a classifier must not be swayed by earlier messages.",
    "subAgentNode": "A focused agent a parent agentNode delegates to. It is not part of the main flow: connect it to the parent agent only (handles are inferred). description tells the parent when to delegate.",
    "llmModelNode": "A single LLM call without tools. Use it for classification, rewriting, translation, summarising. Its reply is plain text: the next node reads it as {{source}} (not {{source.message}}).",
    "templateNode": "Renders fixed text with variables. Use it for replies that must be worded exactly (refusals, confirmations, error messages) and for formatting a previous node's output. Every variable needs its full path, e.g. {{source.result.total}}, never a bare {{total}}. Its output is plain text: the next node reads it as {{source}}.",
    "routerNode": "Two-way branch (output_true / output_false) on a plain string comparison of first_value against second_value (both required). It cannot understand intent: put an llmModelNode classifier or a pythonCodeNode check before it and compare that node's output. The node after a router receives the routing decision, not the earlier data: read earlier results with {{node_outputs.<id>...}} or {{session.message}}.",
    "switchNode": (
        "Multi-way branch. `cases` is a list of {label, value}; each case gets its own output handle (output_case_1, output_case_2, ...) plus output_default. Compares switchValue against each case value using matchMode. Prefer it over chains of routerNodes. Connect output_default to a fallback step: otherwise a value no case matches gets no proper result. "
        "In the main flow, the node after a switch receives the routing decision, not the earlier data: read earlier results with {{node_outputs.<id>...}} or {{session.message}}. "
        "Inside a tool, the steps after the switch still read the agent's parameters as {{source.<name>}} (do not name a parameter value, label or route: the switch's own output has those keys). A switch can be a tool's first step, to send each call to the right knowledge base or action: get_pattern(\"routed_tool\")."
    ),
    "filterNode": "A gate with one output: the flow continues only while `field` <operator> `value` holds, otherwise the run ends and stopMessage is returned to the user. `field` is a single text value (usually a classifier's or check's output), not a list. It does not filter items out of a list; use pythonCodeNode for that.",
    "aggregatorNode": "Merges several branches back into one. The only node whose input accepts more than one incoming connection. To rejoin branches of a router or switch (only one of them runs) set requireAllInputs to false and aggregationStrategy to \"merge\"; with requireAllInputs true it waits for every branch. Usually simpler: give each branch its own chatOutputNode.",
    "toolBuilderNode": (
        "A tool an agent can call. Do not add it directly: use add_tool, which creates it together with its first step (the node it runs) and both connections. "
        "A tool can run several steps: connect more nodes after its first step (add_node with connect_from on that step), for example a switch whose branches each search a different knowledge base. They run when the agent calls the tool, and the tool returns the output of the last step that ran. "
        "In every step of a tool the agent's parameters are {{source.<name>}}; {{session.<key>}} and the outputs of steps that ran before the agent ({{node_outputs.<id>...}}, e.g. a form's answer) work too, but not of steps after the agent. "
        "One tool that branches is better than several near-identical tools the agent has to choose between."
    ),
    "knowledgeBaseNode": "Retrieves passages from the tenant's knowledge bases. Almost always used as an agent tool (add_tool). Set selectedBases to the ids of the knowledge bases to search: find them with list_resources(kind=\"knowledge_bases\"), only one whose name or description fits what the person asked for (an FAQ bot needs a knowledge base of those FAQs; one about something else never fits). If none fits, leave it unset (it is listed under Setup); if several fit, ask which one.",
    "setStateNode": "Writes session variables that persist across turns. `states` is a list of {key, value}; read them later as {{session.key}}. Declare the key in the Chat Input inputSchema with stateful: true.",
    "pythonCodeNode": "Runs Python for exact logic an LLM should not be trusted with: validation, calculations, parsing, counting, formatting. The code must define `def executable_function(params):` and return a value. Inputs are read with params.get(\"<path>\"): the same dotted paths as variables, written as literal strings in the code (they are resolved before the code runs, so never build a path from other strings). Which path exists depends on the step before this one: after an agentNode or the chatInputNode the text is params.get(\"source.message\") (an agent's output is {\"message\": <reply>, \"steps\": [...], \"tools_used\": [...]}; it has no source.result or source.data); after an llmModelNode or templateNode the text is params.get(\"source\"); after another pythonCodeNode params.get(\"source.result\"); after an apiToolNode params.get(\"source.data\"). params.get(\"session.message\") and params.get(\"node_outputs.n3.message\") work anywhere. An agent's or model's reply is text even when it was asked for JSON: parse it with json.loads inside try/except and fall back to a safe default such as {\"category\": \"general\"}. The return value is available downstream as {{source.result}} (and its keys as {{source.result.<key>}} when it returns a dict). Always replace the whole placeholder code.",
    "dataMapperNode": "Reshapes the previous node's output with a Python script. Prefer pythonCodeNode for new logic.",
    "humanInTheLoopNode": (
        "Pauses the run and shows a form (form_fields) in the chat, to the person chatting with the workflow (in a customer chat, the customer), then continues with the submitted values. It cannot collect anyone else's approval. "
        "form_fields is a list of {name, label, type, required}: name is the key the answer is read under ({{source.<name>}} in the next step), label what the person sees, type one of "
        + ", ".join(f'"{t}"' for t in FORM_FIELD_TYPES)
        + ". A \"select\" also needs options: a list of {value, label}, every value and label filled in (\"Tirana\" alone is taken as both). "
        "Use a select only when you know the choices: the person gave them, or they are obvious (yes/no, low/medium/high). When they depend on the business (its locations, products, plans) and the person has not given them, call ask_user for them before adding the form; never leave an option empty and never invent the business's choices."
    ),
    "apiToolNode": "Calls an HTTP endpoint (method, endpoint, headers, parameters as query string, requestBody). Variables work in every field, e.g. endpoint \"https://api.example.com/users/{{source.result.user_id}}/orders\". Its output is {status, data, headers}: read the body as {{source.data}} (in Python: params.get(\"source.data\")). Use it only when no dedicated integration node exists.",
    "mcpNode": "Exposes the tools of an MCP server to an agent. Connect it to the agent directly (handles are inferred); the user configures the server in the canvas.",
    "guardrailNode": "Checks one text for prompt attacks, harmful content, denied topics and blocked words; use it when the person asks for safety, jailbreak, abuse or banned-topic checks (not a classifier plus a filter). `text` is what is checked: {{session.message}} for the user's message, {{source.message}} for an agent's reply. prompt_attack and each harmful_content category (hate, insults, sexual, violence, self_harm, misconduct) is \"off\", \"low\", \"medium\" or \"high\"; denied_topics is a list of {name, definition, examples}; blocked_words is a list of words. Card numbers, IBANs and SSNs never need a check: the platform masks them as [REDACTED] in every message before any step runs. Two exits: output (Passed) continues with {\"message\": <the text>}; output_blocked (Blocked) receives {\"message\": blocked_message}. With nothing connected to output_blocked a blocked run ends and blocked_message is the reply, so connect it only to handle a block differently. The judged checks use providerId (filled in automatically); blocked_words needs none.",
    "guardrailNliNode": "Fact-checks an answer (answer_field) against evidence (evidence_field) and blocks a contradiction. Two exits: output (Passed) continues with {\"message\": <the answer>}; output_blocked (Blocked) receives the blocked message. With nothing connected to output_blocked a blocked run ends with a fixed refusal as the reply. Keep it: it is a guardrail, not a step to replace with another node.",
    "guardrailProvenanceNode": "Checks that an answer (answer_field) is grounded in the given context (context_field) and blocks an ungrounded one. Two exits: output (Passed) continues with {\"message\": <the answer>}; output_blocked (Blocked) receives the blocked message. With nothing connected to output_blocked a blocked run ends with a fixed refusal as the reply. Keep it: it is a guardrail, not a step to replace with another node.",
    "finalizeConversationNode":"Ends the conversation (marks it finalized). Place it before the Chat Output of a closing branch.",
    "trainDataSourceNode": (
        "Loads the training data: sourceType \"csv\" for a file the person uploads (Excel, Parquet and JSON "
        "too), \"datasource\" for a database query (dataSourceId and query). The person uploads the file on "
        "the canvas: leave csvFileName, csvFilePath and csvFileId unset (a name alone is not a file) and list "
        "the upload under Setup. Its output is {{source.data_path}} (the loaded table, for the next step's "
        "fileUrl) and metadata.columns once a file is loaded."
    ),
    "preprocessingNode": (
        "Cleans or reshapes training data between a trainDataSourceNode and a trainModelNode (use it, not "
        "pythonCodeNode, for training data). Keep fileUrl {{source.data_path}}: the step loads that file itself "
        "and hands the table to the code. pythonCode defines `def executable_function(params):`, starts with "
        "df = params[\"df\"] (a pandas DataFrame of every row) and returns the cleaned DataFrame. params holds "
        "only df: no source.* or node_outputs paths, no data_path, and never read or write files. Example that "
        "removes duplicate and incomplete rows:\n"
        "def executable_function(params):\n"
        "    import numpy as np\n"
        "    df = params[\"df\"]\n"
        "    df = df.replace(r\"^\\s*$\", np.nan, regex=True)\n"
        "    return df.drop_duplicates().dropna()\n"
        "Its output is the saved cleaned file, so the next step keeps fileUrl {{source.data_path}}."
    ),
    "trainModelNode": (
        "Trains and registers a machine learning model on the table the step before it passes on (fileUrl stays "
        "{{source.data_path}}). targetColumn is the column to predict, exactly as the person named it. "
        "featureColumns is the list of columns the model learns from, written exactly as they appear in the file; "
        "the target is never one of them (it is removed if listed). When the person names the features, or the "
        "file's columns are known to you, list them, every column except the target and identifiers (customer_id, "
        "id, order_uuid: one value per row, no signal; they are left out) when they asked for \"the other "
        "columns\". When the columns are not known yet (the file is uploaded later), leave featureColumns "
        "empty and never guess names: it is reported under Setup, so tell the person to pick the feature columns "
        "in this step (every column except the target, if that is what they asked for). The step's name is the "
        "name the model is registered under, and model names are unique in the workspace: a name another "
        "workflow's model has makes the run refuse to train. Name it after what it predicts and for whom (e.g. "
        "\"Customer churn model\"), not after the step (\"Train churn classifier\"); the test tells you when "
        "the name is taken and suggests a free one. "
        "Its output has no message: the validation scores are {{source.metrics}} (classification: accuracy, "
        "precision, recall, f1_score; regression: mse, rmse, mae, r2_score), measured on "
        "{{source.validation_samples}} held-out rows; also {{source.model_name}}, {{source.model_version}} and "
        "{{source.training_samples}}. To show the scores, the next step reads those, e.g. an llmModelNode whose "
        "userPrompt is \"Validation scores of {{source.model_name}} on {{source.validation_samples}} held-out "
        "rows: {{source.metrics}}\" and whose systemPrompt says to present them in plain words."
    ),
    "workflowExecutorNode": "Runs another existing workflow as a step.",
    "webSearchNode": "Searches the web and returns results with content. Good as an agent tool.",
    "webScraperNode": "Fetches one web page as clean text/markdown. Good as an agent tool.",
}


def _dialog_fields(node_type: str) -> Dict[str, Any]:
    return {field.name: field for field in NODE_DIALOG_SCHEMAS.get(node_type) or []}


@lru_cache(maxsize=1)
def _load() -> Dict[str, Dict[str, Any]]:
    entries = json.loads(_CATALOG_PATH.read_text())
    return {entry["type"]: entry for entry in entries}


def all_node_types(include_hidden: bool = False) -> List[str]:
    return [t for t in _load() if include_hidden or t not in HIDDEN_NODE_TYPES]


def is_known(node_type: str) -> bool:
    return node_type in _load()


def entry(node_type: str) -> Optional[Dict[str, Any]]:
    return _load().get(node_type)


def label(node_type: str) -> str:
    found = entry(node_type)
    return found["label"] if found else node_type


def default_data(node_type: str) -> Dict[str, Any]:
    """A fresh copy of the data the canvas gives a new node of this type."""
    found = entry(node_type)
    if not found:
        raise KeyError(node_type)
    return deepcopy(found["defaultData"])


def _switch_handlers(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Mirrors buildSwitchHandlers in the canvas (nodeTypes/router/switchCases.ts).
    handlers: List[Dict[str, Any]] = [
        {"id": "input", "type": "target", "compatibility": "any", "position": "left"}
    ]
    for index, case in enumerate(data.get("cases") or []):
        if not isinstance(case, dict) or not case.get("id"):
            continue
        handlers.append({
            "id": f"output_{case['id']}",
            "type": "source",
            "compatibility": "any",
            "position": "right",
            "label": case.get("label") or f"Case {index + 1}",
        })
    handlers.append({
        "id": "output_default",
        "type": "source",
        "compatibility": "any",
        "position": "right",
        "label": "Default",
    })
    return handlers


_DYNAMIC_HANDLERS = {"switchNode": _switch_handlers}


def handlers_for(node_type: str, data: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """The handles a node of this type has, given its config."""
    found = entry(node_type)
    if not found:
        return []
    derive = _DYNAMIC_HANDLERS.get(node_type)
    if derive:
        return derive(data if data is not None else found["defaultData"])
    return deepcopy(found["defaultData"].get("handlers") or [])


def handle_ids(node_type: str, data: Optional[Dict[str, Any]], kind: str) -> List[str]:
    return [h["id"] for h in handlers_for(node_type, data) if h.get("type") == kind]


def handle_compatibility(
    node_type: str, data: Optional[Dict[str, Any]], handle_id: str
) -> Optional[str]:
    for handler in handlers_for(node_type, data):
        if handler["id"] == handle_id:
            return handler.get("compatibility")
    return None


def allowed_config_keys(node_type: str) -> set:
    found = entry(node_type)
    if not found:
        return set()
    keys = set(found["defaultData"]) | set(_dialog_fields(node_type))
    keys |= EXTRA_CONFIG_KEYS["*"] | EXTRA_CONFIG_KEYS.get(node_type, set())
    return keys - NON_CONFIG_KEYS


def is_secret_key(key: str) -> bool:
    return bool(SECRET_KEY_PATTERN.search(key))


# Keys whose value is a credential wherever they appear in node data, nested ones
# included: header names (Authorization, Cookie, X-Api-Key) as well as field names.
CREDENTIAL_KEY_PATTERN = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)
# Counts that happen to say "token" are settings, not credentials.
TOKEN_COUNT_PATTERN = re.compile(r"(max|min)[_-]?tokens?|tokens?[_-]?(limit|count)", re.IGNORECASE)


def is_credential_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    return bool(CREDENTIAL_KEY_PATTERN.search(key)) and not TOKEN_COUNT_PATTERN.search(key)


def redact_secrets(value: Any) -> Any:
    """
    ``value`` with every credential removed, at any depth: dict entries whose key
    names a credential, and ``{"key"/"name": <credential header>, "value": ...}``
    pairs in header lists. Removed rather than masked, so a spec rebuilt from the
    result leaves those fields empty for the person to fill in.
    """
    if isinstance(value, dict):
        named = value.get("key", value.get("name"))
        if "value" in value and is_credential_key(named):
            return {k: v for k, v in value.items() if k != "value"}
        return {
            k: redact_secrets(v) for k, v in value.items()
            if not (is_credential_key(k) and v not in (None, "", [], {}))
        }
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    return value


# The service a node's connection (app_settings_id) is for, as the person knows it.
CONNECTION_SERVICES = {
    "slackMessageNode": "Slack",
    "zendeskTicketNode": "Zendesk",
    "whatsappToolNode": "WhatsApp",
    "salesforceCaseNode": "Salesforce",
    "jiraNode": "Jira",
}


def required_setup_keys(node_type: str) -> set:
    """
    Setup fields the node's form requires. Some (a Slack step's connection) are not in the
    canvas defaults, so an unset one would otherwise go unreported.
    """
    return {
        key for key, meta in _dialog_fields(node_type).items()
        if key in SETUP_KEYS and getattr(meta, "required", False)
    }


def setup_hint(node_type: str, field: str, step_name: str) -> str:
    """What the person does in the canvas to fill a setup field, in plain words."""
    where = f"in '{step_name}'"
    if field == "app_settings_id":
        service = CONNECTION_SERVICES.get(node_type)
        return (
            f"Connect {service} (Integrations) and select the connection {where}" if service
            else f"Select the connection {where}"
        )
    if field == "dataSourceId":
        return f"Connect the data source (Data Sources) and select it {where}"
    if field == "selectedBases":
        return f"Choose the knowledge base {where}"
    if field == "modelId":
        return f"Choose the trained model {where}"
    if field in ("providerId", "llm_provider_id"):
        return f"Choose the AI provider {where}"
    if field == "audioProviderId":
        return f"Choose the audio provider {where}"
    if field == "agentId":
        return f"Choose the agent {where}"
    meta = _dialog_fields(node_type).get(field)
    label = getattr(meta, "label", None) or field
    if is_credential_key(field):
        return f"Enter the {label} {where}"
    return f"Select '{label}' {where}"


def config_fields(node_type: str) -> List[Dict[str, Any]]:
    """Config fields of a node: canvas defaults merged with dialog metadata."""
    found = entry(node_type)
    if not found:
        return []
    dialog = _dialog_fields(node_type)
    defaults = found["defaultData"]
    required = set(REQUIRED_CONFIG.get(node_type, []))

    fields: List[Dict[str, Any]] = []
    for key in sorted(allowed_config_keys(node_type) - {"deactivated"}):
        meta = dialog.get(key)
        field: Dict[str, Any] = {"name": key}
        if key in defaults:
            field["default"] = defaults[key]
        elif meta is not None and meta.default is not None:
            field["default"] = meta.default
        if meta is not None:
            if meta.options:
                field["options"] = [o.get("value") for o in meta.options if o.get("value") is not None]
            if meta.description:
                field["description"] = meta.description
            elif meta.label:
                field["description"] = meta.label
        if key in required:
            field["required"] = True
        if key in SETUP_KEYS:
            field["setup"] = True
        fields.append(field)
    return fields


def _short(value: Any, limit: int = 80) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else json.dumps(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_handles(node_type: str, data: Optional[Dict[str, Any]] = None) -> str:
    inputs = handle_ids(node_type, data, "target")
    outputs = handle_ids(node_type, data, "source")
    return f"in: {', '.join(inputs) or '-'} | out: {', '.join(outputs) or '-'}"


def node_schema_text(node_type: str) -> str:
    """Everything the builder needs to configure one node type, as compact text."""
    found = entry(node_type)
    if not found or node_type in HIDDEN_NODE_TYPES:
        return unknown_type_message(node_type)

    lines = [f"{node_type} — {found['label']}", found["description"]]
    note = NODE_NOTES.get(node_type)
    if note:
        lines.append(f"Usage: {note}")
    lines.append(f"Handles ({describe_handles(node_type)})")
    if node_type in _DYNAMIC_HANDLERS:
        lines.append("Handles depend on config; they are recomputed when the node is updated.")
    lines.append("Config:")
    for field in config_fields(node_type):
        if field["name"] == "name":
            continue
        parts = [f"- {field['name']}"]
        if field.get("required"):
            parts.append("(required)")
        if field.get("setup"):
            lookup = LOOKUP_KEYS.get(field["name"])
            if lookup:
                parts.append(f"(an id from list_resources(kind=\"{lookup}\"); leave unset if none fits)")
            elif field["name"] == "providerId":
                parts.append("(filled in automatically; leave unset)")
            else:
                parts.append("(chosen by the user in the canvas; leave unset)")
        if "default" in field and not field.get("setup"):
            parts.append(f"default {_short(field['default'])}")
        if field.get("options"):
            parts.append(f"one of {field['options']}")
        if field.get("description"):
            parts.append(f"— {field['description']}")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def unknown_type_message(node_type: str) -> str:
    matches = search_nodes(node_type, limit=5)
    suggestion = ", ".join(m["type"] for m in matches) or "use search_nodes"
    return f"Unknown node type '{node_type}'. Closest: {suggestion}."


_WORD = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> List[str]:
    # Split camelCase too, so "knowledgeBaseNode" matches "knowledge base".
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return _WORD.findall(spaced.lower())


def search_nodes(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Rank node types against a free-text query."""
    query_tokens = [t for t in _tokens(query or "") if t != "node"]
    if not query_tokens:
        return []

    scored = []
    for node_type, found in _load().items():
        if node_type in HIDDEN_NODE_TYPES:
            continue
        name_tokens = set(_tokens(node_type)) | set(_tokens(found["label"]))
        body_tokens = set(_tokens(found["description"])) | set(_tokens(NODE_NOTES.get(node_type, "")))
        body_tokens |= set(_tokens(found.get("category", "")))
        score = 0.0
        for token in query_tokens:
            if token in name_tokens:
                score += 3
            elif any(t.startswith(token) or token.startswith(t) for t in name_tokens if len(t) > 2):
                score += 2
            elif token in body_tokens:
                score += 1
        if score > 0:
            scored.append((score, node_type, found))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        {
            "type": node_type,
            "label": found["label"],
            "description": NODE_NOTES.get(node_type) or found["description"],
            "handles": describe_handles(node_type),
        }
        for _, node_type, found in scored[:limit]
    ]


def compact_index(names_only: bool = False) -> str:
    """
    Node types grouped by category. With ``names_only`` it is one line per
    category, for a system prompt that is paid for on every model call; the
    longer form (one described line per type) is for a search that found nothing.
    """
    by_category: Dict[str, List[str]] = {}
    for node_type, found in _load().items():
        if node_type in HIDDEN_NODE_TYPES:
            continue
        summary = found["description"].split(". ")[0].rstrip(".")
        by_category.setdefault(found.get("category", "other"), []).append(
            node_type if names_only else f"- {node_type}: {summary}"
        )
    lines: List[str] = []
    for category in sorted(by_category):
        if names_only:
            lines.append(f"{category}: {', '.join(sorted(by_category[category]))}")
        else:
            lines.append(f"[{category}]")
            lines.extend(sorted(by_category[category]))
    return "\n".join(lines)
