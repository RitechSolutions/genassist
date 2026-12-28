import asyncio
import dataclasses
import logging
import json
import math
import re
import time
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from uuid import UUID, uuid4

from injector import inject
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.exceptions.error_messages import ErrorKey, get_error_message
from app.core.exceptions.exception_classes import AppException
from app.dependencies.injector import injector
from app.db.models.test_suite import (
    TestSuiteModel,
    TestCaseModel,
    TestRunModel,
    TestResultModel,
    TestEvaluationModel,
    TestToolRuleResultModel,
)
from app.services.evaluation_text import (
    output_text_contains as _output_text_contains,
    same_output_text as _same_output_text,
    without_prediction_stamp,
    display_name as _display_name,
    normalize_text as _normalize_text,
    reply_text as _reply_text,
)
from app.services.route_action_rules import action_observations, route_observations
from app.services.run_conversations import (
    CONVERSATIONS_KEY,
    StoredResult,
    as_text,
    build_run_outcome,
    message_of,
    reply_of,
    turn_reason,
)
from app.services.method_checks import converted_evaluation, needs_conversion
from app.services.scenario_checks import (
    CHECKS_TECHNIQUE,
    UNREADABLE_TURN,
    JudgeRequest,
    JudgeVerdict,
    TurnRecord,
    check_paths,
    conversation_verdicts,
    describe_check,
    grade_checks,
    grader_name,
    judge_prompt,
    judge_requests,
    material_text,
    parse_checks_config,
    read_path,
    resolve_targets,
    run_judge,
    skip_reason,
    tool_calls_from_events,
)
from app.services.search_checks import knowledge_searches
from app.services.dataset_file import (
    FILE_STATUS_FAILED,
    FILE_STATUS_OK,
    DatasetTurn,
    DatasetUpload,
    conversation_key,
    invalid_file_import,
    parse_dataset_file,
    turn_limit_error,
)
from app.services.evaluation_nli import (
    NLI_MAX_ANSWER_CLAIMS,
    evaluation_nli_model,
)
from app.modules.workflow.agents.attachment_trust import resolve_attachments_by_file_id
from app.modules.workflow.agents.memory import ConversationMemory
from app.modules.workflow.engine.workflow_engine import (
    MemoryPersistenceError,
    WorkflowEngine,
)
from app.modules.workflow.engine.workflow_state import RAW_TOOL_ARGUMENTS
from app.modules.workflow.llm.provider import LLMProvider
from app.modules.workflow.usage_context import WorkflowUsageContext
from app.core.utils.custom_attributes import get_hidden_keys
from app.core.utils.llm_json import parse_json_object_reply
from app.core.utils.llm_usage_utils import extract_usage_from_aimessage
from app.core.utils.sensitive_data_utils import build_hidden_value_map, mask_hidden_values
from app.core.utils.transcript_utils import extract_qa_pairs
from app.core.utils.uuid_utils import coerce_uuid
from app.repositories.conversations import ConversationRepository
from app.repositories.test_suite import (
    TestSuiteRepository,
    TestCaseRepository,
    TestRunRepository,
    TestResultRepository,
    TestEvaluationRepository,
    TestToolRuleResultRepository,
)
from app.schemas.test_suite import (
    AddConversationToSuitesResult,
    ConversationSuiteImportResult,
    ConversationSuiteMembership,
    DatasetFileResult,
    ImportCasesFromConversationRequest,
    ImportCasesFromConversationsResult,
    ImportCasesFromFilesResult,
    ImportedConversationResult,
    ConversationCounts,
    ChecksPreviewRequest,
    ChecksPreviewResult,
    PaginatedEvaluations,
    RunConversationResult,
    RunConversations,
    RunTurnResult,
    RunTurnTrace,
    StartedEvaluationRun,
    TestCase,
    TestCaseCreate,
    TestCaseInDB,
    TestCaseUpdate,
    TestEvaluation,
    TestEvaluationCreate,
    TestEvaluationUpdate,
    TestEvaluationInDB,
    TestRun,
    TestRunCreate,
    TestRunInDB,
    TestResultInDB,
    TestToolRuleResult,
    TestSuiteCreate,
    TestSuiteUpdate,
    TestSuiteInDB,
    EvaluationToolCatalog,
    WorkflowEvaluationSummary,
)
from app.schemas.workflow import WorkflowInDB
from app.services.workflow import WorkflowService
from app.core.tenant_scope import get_tenant_context
from app.modules.websockets.socket_connection_manager import SocketConnectionManager
from app.services.realtime_notifications import emit_notification, evaluation_run_failed_notification


logger = logging.getLogger(__name__)


def _truncate_output(output: Any, max_length: int = 64000) -> Any:
    """
    Keep full workflow outputs for inspection; only truncate extremely large
    strings to protect the database from pathological cases.
    """
    if isinstance(output, str) and len(output) > max_length:
        return output[: max_length - 3] + "..."
    return output


# Why one conversation in a multi-import was skipped. These reach the client in the
# 2xx body, unlike error_detail, which is withheld outside dev.
_IMPORT_FAILURE_DETAILS = {
    ErrorKey.NOT_FOUND: "Conversation not found.",
    ErrorKey.TRANSCRIPT_EMPTY: "No question and answer turns to import.",
}


def _start_failure_detail(exc: Exception) -> str:
    """Why one evaluation of a Run all did not start; other causes stay generic."""
    if isinstance(exc, AppException) and exc.error_key == ErrorKey.EVALUATION_WORKFLOW_REQUIRED:
        return get_error_message(ErrorKey.EVALUATION_WORKFLOW_REQUIRED)
    return "Failed to start evaluation."


# Reserved key holding run-level counts alongside the per-technique metrics.
RUN_TOTALS_KEY = "_totals"

# Shown to users; the exception itself goes to the logs, never the stored summary.
UNEXPECTED_RUN_FAILURE_ERROR = "Run failed unexpectedly. Details are in the server logs."

# Rule-based techniques are graded per scope (turn or whole conversation) from
# what the run observed, not per case, and are stored as one row per rule check.
TOOL_USED_TECHNIQUE = "tool_used"
ROUTE_TAKEN_TECHNIQUE = "route_taken"
ACTION_TAKEN_TECHNIQUE = "action_taken"
RULE_ROW_TECHNIQUES = (TOOL_USED_TECHNIQUE, ROUTE_TAKEN_TECHNIQUE, ACTION_TAKEN_TECHNIQUE, CHECKS_TECHNIQUE)

_RULE_TECHNIQUE_LABELS = {
    TOOL_USED_TECHNIQUE: "Tool usage",
    ROUTE_TAKEN_TECHNIQUE: "Route taken",
    ACTION_TAKEN_TECHNIQUE: "Action taken",
    CHECKS_TECHNIQUE: "Checks",
}

# Checks that cannot honestly run until the workflow has produced its final answer.
_FINAL_OUTPUT_TECHNIQUES = frozenset(
    {
        "exact_match",
        "contains",
        "not_contains",
        "json_match",
        "nli_eval",
        "provenance_eval",
        "llm_judge",
    }
)

# Upper bounds so one hung case or evaluator cannot keep a run in "running".
CASE_EXECUTION_TIMEOUT_SECONDS = 20 * 60
EVALUATOR_TIMEOUT_SECONDS = 5 * 60
NLI_EVALUATION_TIMEOUT_SECONDS = 2 * 60

# Rule grading runs after the cases; a bug or stuck DB call here must not leave
# the run stuck in "running" forever.
RULE_EVALUATION_TIMEOUT_SECONDS = 60
# Checks can need many AI gradings, so they get a longer budget, and each grading its own.
CHECKS_EVALUATION_TIMEOUT_SECONDS = 15 * 60
CHECK_JUDGE_TIMEOUT_SECONDS = 90
# AI grading stops here, so the other checks are still stored within the budget above.
CHECKS_JUDGE_BUDGET_SECONDS = 12 * 60
# The run task stops here (test_suite_tasks); grading and storing must end before it.
RUN_TIME_LIMIT_SECONDS = 2 * 60 * 60
RUN_FINISH_SECONDS = 5 * 60
# A run with more to grade by AI gets this much more per grading, up to the cap.
CHECK_JUDGE_SECONDS_EACH = 2
CHECKS_JUDGE_BUDGET_CAP_SECONDS = 60 * 60
# The texts of a check's row and snapshot, which can quote a hidden value.
_CHECK_RESULT_TEXTS = ("expected", "observed", "comment", "facts", "checked_facts")
_CHECK_RULE_TEXTS = ("text", "rubric", "value", "args", "turn_message", "result_contains")
_TOOL_REF_TEXTS = ("args", "result_contains")

# Metering runs outside the scoring budget; one hung flush must not stall a long run.
EVALUATION_USAGE_FLUSH_TIMEOUT_SECONDS = 30


class ResultStatus:
    """Why a case did or did not produce metrics."""

    SCORED = "scored"
    EXECUTION_FAILED = "execution_failed"
    SCORING_FAILED = "scoring_failed"
    SKIPPED = "skipped"


def _checks_judge_budget(
    technique_configs: Dict[str, Any] | None,
    turns: int,
    conversations: int,
    seconds_left: float = RUN_TIME_LIMIT_SECONDS,
) -> float:
    """Seconds the checks' AI grader gets: the usual budget, more for much to grade, less near the run's limit."""
    try:
        checks = parse_checks_config((technique_configs or {}).get(CHECKS_TECHNIQUE)).checks
    except ValueError:
        checks = []
    gradings = sum(
        1 if check.level == "turn" else turns if check.per_turn else conversations
        for check in checks
        if check.scored
    )
    wanted = max(CHECKS_JUDGE_BUDGET_SECONDS, min(gradings * CHECK_JUDGE_SECONDS_EACH, CHECKS_JUDGE_BUDGET_CAP_SECONDS))
    # Never past the run's limit, keeping the checks' margin and time to store the results; less than usual if need be.
    room = seconds_left - (CHECKS_EVALUATION_TIMEOUT_SECONDS - CHECKS_JUDGE_BUDGET_SECONDS) - RUN_FINISH_SECONDS
    return max(0.0, min(wanted, room))


def turn_record(
    case: Any,
    trace: Dict[str, Any] | None,
    inputs: Dict[str, Any],
    raw_arguments: Dict[str, Any],
    paths: Iterable[str],
    *,
    crashed: bool = False,
    error: str | None = None,
    waiting_for_human: bool = False,
    grading_context: Dict[str, Any] | None = None,
) -> TurnRecord:
    """What one turn did, as the checks read it, from what the older methods graded."""
    context = grading_context if grading_context is not None else _build_grading_context(trace or {})
    output = None if crashed else (trace or {}).get("output")
    errors = context.get("errors") or []
    # Read as Field Equals read a field: from the turn's inputs, output, expected reply and trace.
    payload = {"inputs": inputs, "outputs": output, "reference_outputs": case.expected_output, "trace": context}
    return TurnRecord(
        case_id=str(case.id),
        conversation_key=str(case.source_conversation_id or case.id),
        turn_index=case.turn_index,
        position=0,
        message=_normalize_text((case.input_data or {}).get("message")),
        crashed=crashed,
        error=error,
        waiting_for_human=waiting_for_human,
        # Read as Exact Match and Contains read them, so a check grades the same text.
        reply="" if crashed else _reply_text(output),
        output=output,
        expected=_normalize_text(case.expected_output),
        expected_value=case.expected_output,
        expected_articles=list(case.expected_articles or []),
        passages=_serialize_judge_source(context.get("retrievals")),
        searches=list(context.get("searches") or []),
        step_errors=_step_errors_text(errors, context.get("nodes") or {}) if errors else "",
        tool_text=_serialize_judge_source(context.get("tool_events")),
        session_text=_serialize_judge_source(context.get("session")),
        values={path: read_path(payload, path) for path in paths},
        tool_calls=tool_calls_from_events((trace or {}).get("tool_events"), raw_arguments),
        steps=action_observations(context),
        routes=route_observations(context),
        state=dict((trace or {}).get("stateful_values") or {}),
    )


def _graded_by_methods(run: Any) -> bool:
    """Whether a run graded its turns with any older method, beside or instead of checks."""
    techniques = list(getattr(run, "techniques", None) or [])
    return not techniques or any(technique != CHECKS_TECHNIQUE for technique in techniques)


def _failure_reason(state: Any) -> str:
    """Read the failure off the state's error list; ``output`` is empty on failure."""
    errors = getattr(state, "errors", None) or []
    if errors:
        last = errors[-1]
        message = last.get("message") if isinstance(last, dict) else str(last)
        if message:
            return str(message)
    return "Workflow execution failed"


def _is_waiting_for_human(output: Any) -> bool:
    """True when workflow execution paused to collect human input."""
    return isinstance(output, dict) and output.get("status") == "awaiting_input"


def _requires_final_output(technique: str, config: Dict[str, Any]) -> bool:
    """Whether a check needs the final answer rather than intermediate run state."""
    if technique in _FINAL_OUTPUT_TECHNIQUES:
        return True
    if technique != "field_equals":
        return False

    field = config.get("field")
    if not field:
        return True
    return (
        field == "outputs"
        or field.startswith("outputs.")
        or field == "trace.output"
        or field.startswith("trace.output.")
    )


def _group_cases_into_conversations(
    cases: List["TestCaseInDB"],
) -> List[List["TestCaseInDB"]]:
    """
    Group cases by source conversation and order each group by turn index.

    Cases without a source conversation are independent single-turn conversations,
    so they are keyed by their own id rather than collapsing into one group.
    """
    conversations: Dict[Any, List["TestCaseInDB"]] = {}
    for case in cases:
        key = case.source_conversation_id or case.id
        conversations.setdefault(key, []).append(case)

    for group in conversations.values():
        group.sort(key=lambda case: (case.turn_index or 0, case.created_at))

    return list(conversations.values())


def _conversations_by_content(cases: List[TestCaseModel]) -> Dict[str, List[List[TestCaseModel]]]:
    """The dataset's conversations by their messages and expected replies, as a file import compares them."""
    by_content: Dict[str, List[List[TestCaseModel]]] = {}
    for group in _group_cases_into_conversations(cases):
        key = conversation_key((case.input_data, case.expected_output) for case in group)
        by_content.setdefault(key, []).append(group)
    return by_content


def _sets_new_articles(turn: DatasetTurn, case: TestCaseModel) -> bool:
    """The file gives the turn expected articles other than the stored ones; a turn without any keeps its own."""
    has_articles = bool(turn.expected_articles)
    return has_articles and turn.expected_articles != case.expected_articles


def _article_changes(
    groups: List[List[TestCaseModel]], conversation: List[DatasetTurn]
) -> List[List[Tuple[TestCaseModel, List[str]]]]:
    """Per stored copy of the conversation, its turns whose expected articles the file sets; copies left as they are are omitted."""
    per_copy = [
        [(case, turn.expected_articles) for case, turn in zip(group, conversation) if _sets_new_articles(turn, case)]
        for group in groups
    ]
    return [changes for changes in per_copy if changes]


@dataclasses.dataclass
class _FileImportPlan:
    result: ImportCasesFromFilesResult
    accepted: List[List[DatasetTurn]]
    article_changes: List[Tuple[TestCaseModel, List[str]]]


# Rule 1 of any technique keeps the technique's own position as call_index,
# unchanged from before multi-rule judging existed. A second+ rule on the same
# technique would otherwise collide with that position (or another
# technique's), so it's parked in a namespace disjoint from every possible
# technique_index, still bucketed per technique so two techniques' overflow
# rules never collide with each other either.
_JUDGE_RULE_OVERFLOW_BASE = 1_000_000
_JUDGE_RULE_OVERFLOW_SPAN = 1_000


def _judge_rule_call_index(payload: Dict[str, Any], rule_number: int) -> int | None:
    """call_index for one rule's real LLM call within a (possibly multi-rule) judge technique."""
    technique_index = payload.get("_technique_index")
    if technique_index is None:
        return None
    if rule_number <= 1:
        return technique_index
    return _JUDGE_RULE_OVERFLOW_BASE + technique_index * _JUDGE_RULE_OVERFLOW_SPAN + (rule_number - 1)


def _read_path(data: Any, path: str) -> Any:
    if not path:
        return None
    current = data
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def _resolve_selector_value(
    selector: Any,
    *,
    payload: Dict[str, Any],
    default: Any,
) -> Any:
    if selector is None:
        return default
    if isinstance(selector, str):
        value = _read_path(payload, selector)
        if value is not None:
            return value
        return selector
    return selector


def _answer_text(config: Dict[str, Any], payload: Dict[str, Any], outputs: Any) -> str:
    """The answer a check grades: its configured answer_field, else the agent's reply."""
    selector = config.get("answer_field")
    if selector is None:
        return _reply_text(outputs)
    return _normalize_text(_resolve_selector_value(selector, payload=payload, default=outputs))


# Stable source presets grounding evaluators can compare against, decoupling the
# UI ("Knowledge-base passages retrieved during the run") from the trace shape.
GRADING_SOURCE_TYPES = (
    "none",
    "expected_output",
    "output",
    "kb_retrievals",
    "conversation_context",
    "tool_events",
)


def _source_text(source_type: str, payload: Dict[str, Any]) -> str:
    """Render a named grading source from the payload as bounded text."""
    trace = payload.get("trace") if isinstance(payload.get("trace"), dict) else {}
    if source_type == "none":
        return ""
    if source_type == "expected_output":
        return _normalize_text(payload.get("reference_outputs"))
    if source_type == "output":
        return _reply_text(payload.get("outputs"))
    if source_type == "kb_retrievals":
        return _serialize_judge_source(trace.get("retrievals"))
    if source_type == "conversation_context":
        return _serialize_judge_source(trace.get("session"))
    if source_type == "tool_events":
        return _serialize_judge_source(trace.get("tool_events"))
    return ""


def _resolve_grading_source(
    config: Dict[str, Any],
    *,
    source_key: str,
    legacy_field_key: str,
    payload: Dict[str, Any],
) -> str:
    """Resolve a grounding source to text: explicit source type, else a legacy
    dotted-path field, else the expected output used by legacy evaluations. Empty text means the
    caller should skip (not_evaluated) rather than grade against nothing."""
    source_type = config.get(source_key)
    if source_type:
        return _source_text(source_type, payload)
    legacy = config.get(legacy_field_key)
    if isinstance(legacy, str):
        # A legacy "outputs" field is the reply, read like the "output" source.
        if legacy == "outputs":
            return _source_text("output", payload)
        return _normalize_text(_read_path(payload, legacy))
    return _source_text("expected_output", payload)


def _normalize_tool_call(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Map an agent tool step/record to a stable {name, args, result}."""
    return {
        "name": entry.get("tool_name") or entry.get("tool") or entry.get("name"),
        "args": entry.get("args") or entry.get("tool_input") or entry.get("validated_args") or {},
        "result": entry.get("result"),
    }


def _extract_tool_calls(output: Any) -> List[Dict[str, Any]]:
    """Pull tool calls from an agent node output (tools_used, else tool-like steps)."""
    if not isinstance(output, dict):
        return []
    raw = output.get("tools_used")
    if not isinstance(raw, list) or not raw:
        raw = [
            step
            for step in (output.get("steps") or [])
            if isinstance(step, dict) and (step.get("tool") or step.get("tool_name"))
        ]
    calls = [_normalize_tool_call(e) for e in raw if isinstance(e, dict)]
    return [c for c in calls if c["name"]]


def _extract_retrieval(node_type: Any, output: Any) -> Dict[str, Any] | None:
    """Pull a {query, results} view from knowledge-base / thread-RAG node output."""
    if node_type == "threadRAGNode" and isinstance(output, dict) and "results" in output:
        return {"query": output.get("query"), "results": output.get("results")}
    if node_type == "knowledgeBaseNode":
        if not output or (isinstance(output, dict) and "error" in output):
            return None
        return {"query": None, "results": output}
    if isinstance(output, dict) and "results" in output and "query" in output:
        return {"query": output.get("query"), "results": output.get("results")}
    return None


# Substrings that mark a tool as a knowledge-retrieval tool, so retrieval done
# through an agent tool (not a dedicated KB node) still counts as retrieved context.
_RETRIEVAL_TOOL_HINTS = (
    "knowledge", "kb", "retriev", "rag", "search_doc", "document_search",
    "vector", "semantic", "faq", "lookup",
)
_RETRIEVAL_NODE_TYPES = {
    "knowledgebasenode", "knowledgetoolnode", "threadragnode", "websearchnode",
}


def _is_retrieval_tool(event: Dict[str, Any], nodes: Dict[str, Any]) -> bool:
    """True when a tool event represents knowledge retrieval (KB-backed or named like one)."""
    node = nodes.get(event.get("tool_id")) if isinstance(nodes, dict) else None
    node_type = node.get("type") if isinstance(node, dict) else None
    if isinstance(node_type, str) and node_type.lower() in _RETRIEVAL_NODE_TYPES:
        return True
    name = _normalize_text(event.get("tool_name")).lower()
    return any(hint in name for hint in _RETRIEVAL_TOOL_HINTS)


def _parse_judge_json(raw_content: Any) -> tuple[float | None, str | None]:
    """Parse a judge's ``{score, reason}`` reply; a missing/invalid score yields no score."""
    try:
        parsed = parse_json_object_reply(raw_content, strict=False)
        # A missing score is a malformed judgment, not a real 0.0 — surface it as
        # an error rather than silently failing the answer.
        if parsed.get("score") is None:
            return None, "LLM judge response did not include a score"
        score = float(parsed["score"])
        if not math.isfinite(score):
            return None, "LLM judge response did not include a usable score"
        score = max(0.0, min(1.0, score))
        reason = str(parsed.get("reason", "")).strip() or None
        return score, reason
    except (ValueError, TypeError):
        return None, "LLM judge response could not be parsed"


def _serialize_judge_source(value: Any, max_length: int = 16000) -> str:
    """Render a judge SOURCE (e.g. trace retrievals) as bounded text; empty when there is none."""
    if not value:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text[:max_length].strip()


def _run_config_snapshot(data: TestRunCreate) -> Dict[str, Any]:
    """The evaluation settings a queued run executes with; its dataset is read when it starts."""
    input_metadata = dict(data.input_metadata or {})
    return {
        "technique_configs": data.technique_configs,
        # Holds use_memory when on; the evaluation form stores "off" by leaving the key out.
        "input_metadata": input_metadata or None,
    }


# Inputs of one message; every other turn input carries forward, as live chat resends its metadata.
PER_MESSAGE_INPUT_KEYS = frozenset(
    {
        "message",
        "thread_id",
        "conversation_history",
        "attachments",
        "audio_data",
        "audio_format",
        "start_form_trigger",
        "human_in_the_loop_from_form",
        "human_in_the_loop_node_id",
        "human_in_the_loop_cancelled",
    }
)


def _form_field_names(nodes: List[Dict[str, Any]]) -> set:
    """Human-in-the-loop form fields; a turn that answers a form answers only that turn's."""
    names = set()
    for node in nodes or []:
        if isinstance(node, dict) and node.get("type") == "humanInTheLoopNode":
            for field in (node.get("data") or {}).get("form_fields") or []:
                if isinstance(field, dict) and field.get("name"):
                    names.add(field["name"])
    return names


def _carry_forward(
    carried: Dict[str, Any], turn_input: Dict[str, Any], per_turn_keys: Iterable[str] = PER_MESSAGE_INPUT_KEYS
) -> None:
    """Add a turn's conversation-level inputs; a null drops one, so it falls back to the defaults."""
    per_turn = set(per_turn_keys)
    for key, value in turn_input.items():
        if key in per_turn:
            continue
        if value is None:
            carried.pop(key, None)
        else:
            carried[key] = value


def _stateful_inputs(nodes: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Chat Input node id -> its inputs marked stateful, which persist across turns."""
    stateful: Dict[str, List[str]] = {}
    for node in nodes or []:
        if not isinstance(node, dict) or node.get("type") != "chatInputNode":
            continue
        schema = (node.get("data") or {}).get("inputSchema") or {}
        names = [name for name, spec in schema.items() if isinstance(spec, dict) and spec.get("stateful")]
        if names:
            stateful[str(node.get("id"))] = names
    return stateful


async def _stateful_values(
    state: Any,
    execution_trace: Dict[str, Any],
    stateful_inputs: Dict[str, List[str]],
    read_memory: bool = True,
) -> Dict[str, Any]:
    """Stateful inputs as the next turn starts with them: Set State's writes, else this turn's values."""
    used: Dict[str, Any] = {}
    statuses = (execution_trace.get("state") or {}).get("nodeExecutionStatus") or {}
    for node_id, names in stateful_inputs.items():
        output = (statuses.get(node_id) or {}).get("output")
        if isinstance(output, dict):
            used.update({name: output[name] for name in names if name in output})
    get_memory = getattr(state, "get_memory", None)
    if not read_memory or not callable(get_memory):
        return used
    try:
        written = await get_memory().get_all_stateful_values()
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not read the stateful values of an evaluation turn", exc_info=True)
        written = {}
    return {**used, **(written or {})}


async def _forget_thread(thread_id: str) -> None:
    """Delete an evaluation thread's stored memory, which nothing reads after its conversation."""
    try:
        await ConversationMemory.forget(thread_id)
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not delete the memory of evaluation thread %s", thread_id, exc_info=True)


def _hidden_value_map(hidden_keys: set, trace: Dict[str, Any] | None, inputs: Dict[str, Any]) -> Dict[str, str]:
    """Real value -> [PARAM_NAME] for the turn's hidden Chat Input values, masked in what is stored."""
    if not hidden_keys:
        return {}
    statuses = ((trace or {}).get("state") or {}).get("nodeExecutionStatus")
    value_map = build_hidden_value_map(hidden_keys, node_statuses=statuses, fallback_values=inputs)
    # Set State can overwrite a hidden value during the turn; its new value is masked too.
    written = (trace or {}).get("stateful_values")
    if isinstance(written, dict):
        value_map.update(build_hidden_value_map(hidden_keys, fallback_values=written))
    return value_map


def _no_expected_reply(key: str) -> Dict[str, Any]:
    """A turn with no expected reply has nothing to compare, so it is not graded."""
    return {
        "key": key,
        "score": None,
        "passed": False,
        "not_evaluated": True,
        "comment": "Not evaluated: this turn has no expected reply.",
    }


def _args_superset_match(args: Any, expected: Dict[str, Any]) -> bool:
    """True when every expected key/value is present in the actual tool args."""
    if not isinstance(args, dict):
        return False
    return all(_normalize_text(args.get(key)) == _normalize_text(value) for key, value in expected.items())


# No-result phrases emitted by the platform's retrieval layers (doc.py, knowledge_tool_node.py).
_EMPTY_RESULT_PREFIXES = ("no results found", "no relevant information found")


def _tool_result_satisfies(call: Dict[str, Any], require_not_empty: bool, required_text: str) -> bool:
    """True when the tool call's result meets the configured content assertions."""
    raw_result = call.get("result")
    result_text = _normalize_text(raw_result)
    is_structurally_empty = isinstance(raw_result, (list, dict)) and not raw_result
    is_no_result_sentinel = result_text.lower().startswith(_EMPTY_RESULT_PREFIXES)
    is_empty = not result_text or is_structurally_empty or is_no_result_sentinel
    if require_not_empty and is_empty:
        return False
    if required_text and required_text not in result_text:
        return False
    return True


def _tool_usage_labeler(
    labels: Dict[str, str], events: Iterable[Dict[str, Any]] | None = None
) -> Callable[[str], str]:
    """id → display name for tool-usage comments; event tool names fill any gaps
    in the catalogue labels."""
    combined = dict(labels)
    for event in events or []:
        tool_id, tool_name = event.get("tool_id"), event.get("tool_name")
        if tool_id and tool_name:
            combined.setdefault(tool_id, tool_name)
    return lambda value: _display_name(value, combined)


def _shorten(value: Any, max_length: int) -> str:
    """Single-line preview of a value, truncated with an ellipsis."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = " ".join(str(text).split())
    return text if len(text) <= max_length else text[: max_length - 3] + "..."


def _describe_run_error(entry: Any, nodes: Dict[str, Any]) -> str:
    """One readable "node — error" fragment for a run-level error entry."""
    if isinstance(entry, dict) and "node" in entry:
        node = nodes.get(entry.get("node")) or {}
        source = node.get("label") or node.get("type") or "unknown node"
        message = _shorten(entry.get("error") or "", 120)
    elif isinstance(entry, dict) and "message" in entry:
        # The engine's run-level errors are {"message", "type", "timestamp"} dicts;
        # only the message is worth showing, with node ids swapped for labels.
        source = "workflow"
        text = str(entry.get("message") or "")
        for node_id, node in nodes.items():
            if node_id in text and node.get("label"):
                text = text.replace(node_id, node["label"])
        message = _shorten(text, 120)
    else:
        source = "workflow"
        message = _shorten(entry, 120)
    return f"'{source}' — {message}" if message else f"'{source}'"


# A failed step comes twice: "Node <id>: ..." in the run's errors, "Error executing node <id>: ..." in its own.
_RUN_ERROR_NODE = re.compile(r"^Node (?P<node>[^:\s]+): ")
_STEP_ERROR_PREFIX = re.compile(r"^Error executing node [^:\s]+: ")


def _step_failure(entry: Any, nodes: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """The step that failed (None for the workflow itself) and why, with node ids swapped for labels."""
    node_id: Optional[str] = None
    if isinstance(entry, dict) and "node" in entry:
        node_id, text = entry.get("node"), str(entry.get("error") or "")
    elif isinstance(entry, dict) and "message" in entry:
        text = str(entry.get("message") or "")
        found = _RUN_ERROR_NODE.match(text)
        if found and found.group("node") in nodes:
            node_id, text = found.group("node"), text[found.end():]
    else:
        text = str(entry)
    text = _STEP_ERROR_PREFIX.sub("", text, count=1)
    for other_id, node in nodes.items():
        if other_id in text and node.get("label"):
            text = text.replace(other_id, node["label"])
    node = nodes.get(node_id) or {}
    label = (node.get("label") or node.get("type") or "unknown step") if node_id else None
    return label, _shorten(text.strip().rstrip("."), 120)


def _step_errors_text(errors: List[Any], nodes: Dict[str, Any], max_entries: int = 3) -> str:
    """What went wrong in a turn's steps, as a check reports it: each failure once, each step by name."""
    failures = list(dict.fromkeys(_step_failure(entry, nodes) for entry in errors))
    sentences = []
    for label, message in failures[:max_entries]:
        who = f'The step "{label}"' if label else "The workflow"
        ending = "" if message.endswith("...") else "."
        sentences.append(f"{who} failed: {message}{ending}" if message else f"{who} failed.")
    if len(failures) > max_entries:
        sentences.append(f"And {len(failures) - max_entries} more.")
    return " ".join(sentences)


def _summarize_run_errors(errors: List[Any], nodes: Dict[str, Any], max_entries: int = 3) -> str:
    described = [_describe_run_error(entry, nodes) for entry in errors[:max_entries]]
    suffix = f"; and {len(errors) - max_entries} more" if len(errors) > max_entries else ""
    return f"{len(errors)} error(s) during run: " + "; ".join(described) + suffix + "."


def _json_diff_summary(
    actual: Dict[str, Any], expected: Dict[str, Any], max_entries: int = 4
) -> str:
    """Readable top-level field diff between actual and expected JSON objects."""
    differences: List[str] = []
    for key in expected:
        if key not in actual:
            differences.append(f"missing field '{key}'")
        elif actual[key] != expected[key]:
            differences.append(
                f"'{key}': expected {_shorten(expected[key], 40)}, got {_shorten(actual[key], 40)}"
            )
    for key in actual:
        if key not in expected:
            differences.append(f"unexpected field '{key}'")
    shown = differences[:max_entries]
    if len(differences) > max_entries:
        shown.append(f"and {len(differences) - max_entries} more difference(s)")
    return "; ".join(shown)


def _parse_judge_rules(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Judge rules from config; a legacy single-rubric config becomes a one-item list."""

    def build(raw: Dict[str, Any]) -> Dict[str, Any] | None:
        rubric = str(raw.get("rubric") or raw.get("instructions") or "").strip()
        if not rubric:
            return None
        try:
            min_score = float(raw.get("min_score", 0.5))
        except (TypeError, ValueError):
            min_score = 0.5
        return {
            "rubric": rubric,
            "min_score": min_score,
            "label": str(raw.get("label") or "").strip(),
            "source_type": raw.get("source_type"),
            "source_field": raw.get("source_field"),
        }

    raw_rules = config.get("rules")
    if isinstance(raw_rules, list):
        built = [build(raw) for raw in raw_rules if isinstance(raw, dict)]
        return [rule for rule in built if rule]
    rule = build(config)
    return [rule] if rule else []


def _rules_result(key: str, details: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Roll one or more graded rule details into a single metric result.

    A single rule keeps the legacy shape (bool score, its own comment) so stored
    configs render exactly as before; multiple rules score the passed fraction.
    """
    total = len(details)
    passed_count = sum(1 for detail in details if detail["passed"])
    all_passed = passed_count == total

    if total == 1:
        single = details[0]
        hide_comment = single["passed"] and not single.get("show_comment_on_pass")
        return {
            "key": key,
            "score": single["passed"],
            "passed": single["passed"],
            "expected": single["expected"],
            "actual": single["observed"],
            "comment": None if hide_comment else single["comment"],
            "details": details,
        }

    failing = [detail["comment"] for detail in details if not detail["passed"]]
    comment = f"{passed_count} of {total} rule(s) passed."
    if failing:
        comment += " " + " ".join(failing[:2])
        if len(failing) > 2:
            comment += f" (+{len(failing) - 2} more)"
    return {
        "key": key,
        "score": passed_count / total,
        "passed": all_passed,
        "expected": f"{total} rules",
        "actual": f"{passed_count} of {total} passed",
        "comment": comment,
        "details": details,
    }


def _is_empty_retrieval_result(result: Any) -> bool:
    """True when a retrieval result carries no usable content (empty or a no-result sentinel)."""
    return not _tool_result_satisfies({"result": result}, require_not_empty=True, required_text="")


def _retrieval_content_key(value: Any) -> str:
    """Normalized fingerprint of retrieved content, so identical results dedupe by text."""
    text = value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)
    return _normalize_text(text).lower()


def _append_retrieval(
    retrievals: List[Any],
    seen_content: set,
    *,
    node: Any,
    label: Any,
    query: Any,
    results: Any,
) -> None:
    """Add a retrieval unless its content is empty, a no-result sentinel, or a duplicate."""
    if _is_empty_retrieval_result(results):
        return
    content_key = _retrieval_content_key(results)
    if content_key in seen_content:
        return
    retrievals.append({"node": node, "label": label, "query": query, "results": results})
    seen_content.add(content_key)


def _turn_descriptors(cases: List[TestCaseInDB]) -> List[Dict[str, Any]]:
    """Describe turns by id so the scope planner stays ORM-free."""
    return [
        {
            "id": str(case.id),
            "source_conversation_id": (
                str(case.source_conversation_id) if case.source_conversation_id else None
            ),
            "turn_index": case.turn_index,
        }
        for case in cases
    ]


def _conversation_groups(conversations: List[List[TestCaseInDB]]) -> List[List[str]]:
    """Turn ids grouped per conversation, in the order the run executed them."""
    return [[str(case.id) for case in group] for group in conversations]


def _turn_positions(conversations: List[List[TestCaseInDB]]) -> Dict[str, Dict[int, int]]:
    """Per conversation, each stored turn index's 0-based position in this run."""
    positions: Dict[str, Dict[int, int]] = {}
    for group in conversations:
        for position, case in enumerate(group):
            if case.source_conversation_id is not None and case.turn_index is not None:
                positions.setdefault(str(case.source_conversation_id), {})[case.turn_index] = position
    return positions


def _invalid_rule_config_summary(exc: Exception) -> Dict[str, Any]:
    """Summary for a rule config that could not be parsed, so the run still completes
    and says why instead of failing silently."""
    return {
        "avg_score": None, "accuracy": None, "cases": 0, "error": str(exc),
        "coverage": {"passed": 0, "failed": 0, "not_evaluated": 0, "evaluated": 0, "total": 0},
    }


def _build_grading_context(execution_trace: Any) -> Dict[str, Any]:
    """Stable, workflow-agnostic view of a run for evaluators to grade against."""
    trace = execution_trace if isinstance(execution_trace, dict) else {}
    state = trace.get("state") if isinstance(trace.get("state"), dict) else {}
    node_status = state.get("nodeExecutionStatus")
    node_status = node_status if isinstance(node_status, dict) else {}

    nodes: Dict[str, Any] = {}
    nodes_by_type: Dict[str, List[Any]] = {}
    nodes_by_label: Dict[str, List[Any]] = {}
    for node_id, info in node_status.items():
        if not isinstance(info, dict):
            continue
        entry = {
            "id": node_id,
            "type": info.get("type"),
            "label": info.get("name"),
            "input": info.get("input"),
            "output": info.get("output"),
            "status": info.get("status"),
            "error": info.get("error"),
        }
        nodes[node_id] = entry
        if entry["type"]:
            nodes_by_type.setdefault(entry["type"], []).append(entry)
        if entry["label"]:
            nodes_by_label.setdefault(entry["label"], []).append(entry)

    session = state.get("input") if isinstance(state.get("input"), dict) else {}

    errors: List[Any] = list(state.get("errors") or [])
    tools: List[Any] = []
    retrievals: List[Any] = []
    # Retrieved context is deduped by content across both sources below, and skips
    # empty or no-result payloads, so grounding evaluators never check against nothing.
    seen_content: set = set()
    for entry in nodes.values():
        if entry.get("error"):
            errors.append({"node": entry["id"], "error": entry["error"]})
        for call in _extract_tool_calls(entry["output"]):
            tools.append({"node": entry["id"], **call})
        retrieval = _extract_retrieval(entry["type"], entry["output"])
        node_failed = entry.get("status") == "failed" or bool(entry.get("error"))
        if retrieval is not None and not node_failed:
            _append_retrieval(
                retrievals,
                seen_content,
                node=entry["id"],
                label=entry["label"],
                query=retrieval.get("query"),
                results=retrieval.get("results"),
            )

    # Agents retrieve through tools (e.g. a knowledge-base tool), whose result
    # lands in tool_events rather than a KB node. Fold those in so "retrieved
    # context" reflects what the agent actually looked up; only successful calls count.
    for event in (trace.get("tool_events") or []):
        if not isinstance(event, dict):
            continue
        if event.get("status") != "succeeded":
            continue
        if not _is_retrieval_tool(event, nodes):
            continue
        _append_retrieval(
            retrievals,
            seen_content,
            node=event.get("tool_id"),
            label=event.get("tool_name"),
            query=None,
            results=event.get("result"),
        )

    return {
        "output": trace.get("output"),
        "nodes": nodes,
        "nodes_by_type": nodes_by_type,
        "nodes_by_label": nodes_by_label,
        "session": session,
        "tools": tools,
        "retrievals": retrievals,
        "searches": knowledge_searches(node_status),
        "errors": errors,
        "tokens": trace.get("token_usage") or {},
        "cost": trace.get("cost_usd"),
        # Normalized tool-execution events for the rule-based tool_used evaluator.
        "tool_events": trace.get("tool_events") or [],
    }


def _clean_forbidden_phrases(config: Dict[str, Any]) -> List[str]:
    """Forbidden phrases from config: trimmed, de-duplicated (casefold), legacy ``text`` accepted.

    Only a string or a list of strings is accepted; any other shape yields no phrases.
    """
    raw = config.get("phrases")
    if raw is None:
        raw = config.get("text")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    phrases: List[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str):
            continue
        cleaned = entry.strip()
        key = cleaned.casefold()
        if not cleaned or key in seen:
            continue
        seen.add(key)
        phrases.append(cleaned)
    return phrases


def resolvers_from_agents(agents: List[Dict[str, Any]]):
    """Build ``(resolve_tool_id, resolve_agent_id, agent_ids, all_tool_ids)`` from a
    resolved agent catalogue.

    The catalogue is the single source shared by the catalogue UI, config
    canonicalization and run-time grading, so every tool it lists — including nested
    and MCP tools, and tools never called — resolves the same way everywhere. The
    agent-id set lets callers count only real agents as "executed"; ``all_tool_ids``
    expands a legacy "any tool" config.
    """
    from app.services.tool_catalog import (
        build_agent_index,
        build_tool_index,
        resolve_in_index,
    )

    tool_index = build_tool_index(agents)
    agent_index = build_agent_index(agents)
    agent_ids = {agent["id"] for agent in agents}
    all_tool_ids = sorted({tool["id"] for agent in agents for tool in agent["tools"]})
    return (
        lambda name: resolve_in_index(tool_index, name, "tool"),
        lambda label: resolve_in_index(agent_index, label, "agent"),
        agent_ids,
        all_tool_ids,
    )


def build_tool_usage_resolvers(workflow: Any):
    """Resolvers over a single workflow graph (no nested-workflow expansion).

    Used only by the direct registry evaluator, which has just the graph and no DB
    access. Returns ``(None, None, None, None)`` when no workflow is available; the
    parser then keeps ids/names as given. Nested/MCP-aware paths use the service's
    full catalogue via :func:`resolvers_from_agents` instead.
    """
    from app.services.tool_catalog import resolve_agents

    if workflow is None:
        return None, None, None, None
    return resolvers_from_agents(resolve_agents(workflow))


@dataclasses.dataclass
class EvaluationUsageRef:
    """In-memory sink for one case's judge calls"""

    execution_id: str
    workflow_id: Optional[UUID] = None
    agent_id: Optional[UUID] = None
    entries: List[Dict[str, Any]] = dataclasses.field(default_factory=list)


class SimpleEvaluatorRegistry:
    """
    Lightweight evaluator registry inspired by OpenEvals.

    Each evaluator receives:
        inputs: dict
        outputs: dict | str | None
        reference_outputs: dict | str | None
    and returns:
        { "key": str, "score": bool|float, "passed": bool, "comment": str|None }
    """

    def __init__(self) -> None:
        self._embedder_cache: Dict[str, Any] = {}
        self._evaluators = {
            "exact_match": self._exact_match,
            "contains": self._contains,
            "not_contains": self._not_contains,
            "json_match": self._json_match,
            "field_equals": self._field_equals,
            "no_errors": self._no_errors,
            "tool_used": self._tool_used,
            "route_taken": self._route_taken,
            "action_taken": self._action_taken,
            "nli_eval": self._guardrail_nli,
            "provenance_eval": self._guardrail_provenance,
            "llm_judge": self._llm_judge,
        }

    def available(self) -> List[str]:
        return sorted(self._evaluators.keys())

    def default_techniques(self) -> List[str]:
        """Techniques run when a run specifies none. Excludes checks that need per-run config."""
        return ["exact_match", "contains", "json_match", "field_equals", "no_errors", "nli_eval", "provenance_eval"]

    async def evaluate(
        self,
        techniques: Iterable[str],
        *,
        inputs: Dict[str, Any],
        outputs: Any,
        reference_outputs: Any,
        execution_trace: Any = None,
        grading_context: Dict[str, Any] | None = None,
        technique_configs: Dict[str, Dict[str, Any]] | None = None,
        workflow: Any = None,
        usage_ref: "EvaluationUsageRef | None" = None,
        judge_model: Any = None,
    ) -> Dict[str, Dict[str, Any]]:
        results: Dict[str, Dict[str, Any]] = {}
        payload = {
            "inputs": inputs,
            "outputs": outputs,
            "reference_outputs": reference_outputs,
            # Callers that already built the grading context pass it in rather than
            # paying to rebuild it.
            "trace": grading_context if grading_context is not None else _build_grading_context(execution_trace),
            # Workflow graph for legacy name→id resolution via the full tool catalogue.
            "workflow": workflow,
            "_usage_ref": usage_ref,
            "_judge_model": judge_model,
        }
        for technique_index, key in enumerate(techniques):
            fn = self._evaluators.get(key)
            if not fn:
                continue
            payload["_technique_index"] = technique_index
            config = (technique_configs or {}).get(key, {})
            if _is_waiting_for_human(outputs) and _requires_final_output(key, config):
                results[key] = {
                    "key": key,
                    "score": None,
                    "passed": False,
                    "not_evaluated": True,
                    "comment": "Not evaluated — waiting for human input.",
                }
                continue
            try:
                result = await fn(
                    inputs=inputs,
                    outputs=outputs,
                    reference_outputs=reference_outputs,
                    payload=payload,
                    config=config,
                )
                results[result["key"]] = result
            except Exception as exc:  # pylint: disable=broad-except
                # Surface the failure as a failed metric — never drop it, or a broken
                # evaluator would make the run look green. Keep the exception in server
                # logs only; the user-facing comment stays generic to avoid leaking
                # provider/internal details.
                logger.exception("Error running evaluator %s: %s", key, exc)
                # An evaluator crash is our fault, not the agent's — mark it as an
                # error so aggregation excludes it from pass/fail instead of
                # counting a broken evaluator as a failing agent.
                results[key] = {
                    "key": key,
                    "score": None,
                    "passed": False,
                    "error": True,
                    "comment": "Evaluator failed to run. Check server logs for details.",
                }
        return results

    # ---- basic techniques -------------------------------------------------

    async def _exact_match(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used by this evaluator
        outputs: Any,
        reference_outputs: Any,
        payload: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        config: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
    ) -> Dict[str, Any]:
        actual = _reply_text(outputs)
        expected = _normalize_text(reference_outputs)
        if not expected:
            return _no_expected_reply("exact_match")
        passed = bool(actual and _same_output_text(outputs, reference_outputs))
        return {
            "key": "exact_match",
            "score": passed,
            "passed": passed,
            "comment": None if passed else "Outputs differ from expected.",
        }

    async def _contains(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used by this evaluator
        outputs: Any,
        reference_outputs: Any,
        payload: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        config: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
    ) -> Dict[str, Any]:
        actual = _reply_text(outputs)
        expected = _normalize_text(reference_outputs)
        if not expected:
            return _no_expected_reply("contains")
        passed = bool(actual and _output_text_contains(outputs, reference_outputs))
        return {
            "key": "contains",
            "score": passed,
            "passed": passed,
            "comment": None if passed else "Expected text not found in output.",
        }

    async def _not_contains(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used by this evaluator
        outputs: Any,
        reference_outputs: Any,  # noqa: ARG002 - forbidden phrases come from config
        payload: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Pass when none of the configured forbidden phrases appear in the output."""
        phrases = _clean_forbidden_phrases(config)
        if not phrases:
            return {
                "key": "not_contains",
                "score": False,
                "passed": False,
                "comment": "No forbidden phrases configured.",
            }
        actual = _reply_text(outputs).casefold()
        found = [phrase for phrase in phrases if phrase.casefold() in actual]
        passed = not found
        return {
            "key": "not_contains",
            "score": passed,
            "passed": passed,
            "comment": None if passed else f"Forbidden phrases found in output: {', '.join(found)}.",
        }

    async def _json_match(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used by this evaluator
        outputs: Any,
        reference_outputs: Any,
        payload: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        config: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
    ) -> Dict[str, Any]:
        # An empty object is a real expectation here; only a missing one is not.
        if reference_outputs is None:
            return _no_expected_reply("json_match")
        if not isinstance(outputs, dict) or not isinstance(reference_outputs, dict):
            return {
                "key": "json_match",
                "score": False,
                "passed": False,
                "comment": "Expected both output and reference to be JSON objects.",
            }
        outputs, reference_outputs = without_prediction_stamp(outputs, reference_outputs)
        passed = outputs == reference_outputs
        return {
            "key": "json_match",
            "score": passed,
            "passed": passed,
            "comment": (
                None
                if passed
                else f"JSON outputs do not match: {_json_diff_summary(outputs, reference_outputs)}."
            ),
        }

    async def _field_equals(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        outputs: Any,
        reference_outputs: Any,
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Exact-match a value read from the run (dot-path ``field``) vs expected."""
        field = config.get("field")
        expected_value = config.get("expected", reference_outputs)

        found = _read_path(payload, field) if field else outputs
        actual = _normalize_text(found) if field else _reply_text(found)
        expected = _normalize_text(expected_value)
        # Only the turn's expected reply can be missing; a configured value is the user's call.
        if not expected and "expected" not in config:
            return _no_expected_reply("field_equals")
        same = actual == expected or _same_output_text(found, expected_value)
        passed = bool(actual and expected and same)

        return {
            "key": "field_equals",
            "score": passed,
            "passed": passed,
            "expected": expected,
            "actual": actual,
            "comment": (
                None if passed else f"{field or 'outputs'}={actual!r} (expected {expected!r})"
            ),
        }

    async def _no_errors(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used by this evaluator
        outputs: Any,  # noqa: ARG002 - reserved for unified signature
        reference_outputs: Any,  # noqa: ARG002 - reserved for unified signature
        payload: Dict[str, Any],
        config: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
    ) -> Dict[str, Any]:
        """Pass only when the run produced no node/run-level errors."""
        trace = payload.get("trace") or {}
        errors = trace.get("errors") or []
        passed = len(errors) == 0

        return {
            "key": "no_errors",
            "score": passed,
            "passed": passed,
            "comment": None if passed else _summarize_run_errors(errors, trace.get("nodes") or {}),
        }

    # ---- agent process techniques ----------------------------------------

    async def _tool_used(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        outputs: Any,  # noqa: ARG002 - reserved for unified signature
        reference_outputs: Any,  # noqa: ARG002 - reserved for unified signature
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Grade tool usage against a set of rules (all/any/none/only), reading the
        normalized tool events on the trace. The legacy single-tool config is
        converted automatically. Scope slicing across turns is applied by the run
        loop; here every event in the trace is one slice."""
        from app.services.tool_usage_rules import (
            evaluate_rules,
            parse_tool_usage_config,
        )

        from app.services.tool_catalog import resolve_agents

        trace = payload.get("trace") or {}
        events = trace.get("tool_events") or []

        workflow = payload.get("workflow")
        resolve_tool_id, resolve_agent_id, agent_ids, all_tool_ids = build_tool_usage_resolvers(
            workflow
        )
        catalog = resolve_agents(workflow) if workflow is not None else []
        labels = {agent["id"]: agent["label"] for agent in catalog}
        labels.update({tool["id"]: tool["label"] for agent in catalog for tool in agent["tools"]})
        label_of = _tool_usage_labeler(labels, events)
        executed_nodes = set((trace.get("nodes") or {}).keys())
        # Only real agents count as "executed"; other node types can't use tools.
        executed_agent_ids = executed_nodes & agent_ids if agent_ids is not None else executed_nodes
        try:
            parsed = parse_tool_usage_config(
                config,
                resolve_tool_id=resolve_tool_id,
                resolve_agent_id=resolve_agent_id,
                all_tool_ids=all_tool_ids,
            )
        except Exception as exc:  # pylint: disable=broad-except
            return {"key": "tool_used", "score": 0.0, "passed": False,
                    "comment": f"Invalid tool usage config: {exc}"}

        if not parsed.rules:
            return {"key": "tool_used", "score": 0.0, "passed": False,
                    "comment": "No tool usage rules configured."}

        summary = evaluate_rules(parsed.rules, events, executed_agent_ids, label_of)
        coverage = summary["coverage"]
        score = summary["score"]
        results = summary["results"]
        # A single rule reports its own reason; multiple rules get the roll-up.
        if len(results) == 1 and results[0].get("comment"):
            comment = results[0]["comment"]
        else:
            comment = (
                f"{coverage['passed']} of {coverage['total']} rule(s) passed; "
                f"{coverage['not_evaluated']} not evaluated."
            )
        return {
            "key": "tool_used",
            "score": score if score is not None else 0.0,
            "passed": summary["passed"],
            "comment": comment,
            "details": results,
        }

    async def _route_taken(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        outputs: Any,  # noqa: ARG002 - reserved for unified signature
        reference_outputs: Any,  # noqa: ARG002 - reserved for unified signature
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Pass when every configured router rule saw its expected branch taken.

        Grades this turn alone; the run loop applies each rule's scope instead
        (see :func:`app.services.route_action_rules.plan_route_results`).
        """
        from app.services.route_action_rules import (
            grade_route_rule,
            parse_route_config,
            route_observations,
        )

        return self._grade_single_turn(
            key="route_taken",
            payload=payload,
            config=config,
            parse=parse_route_config,
            observe=route_observations,
            grade=grade_route_rule,
            empty_comment="No expected route configured.",
        )

    async def _action_taken(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - reserved for unified signature
        outputs: Any,  # noqa: ARG002 - reserved for unified signature
        reference_outputs: Any,  # noqa: ARG002 - reserved for unified signature
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Pass when every configured side-effect node rule is satisfied.

        Grades this turn alone; the run loop applies each rule's scope instead
        (see :func:`app.services.route_action_rules.plan_action_results`).
        """
        from app.services.route_action_rules import (
            action_observations,
            grade_action_rule,
            parse_action_config,
        )

        return self._grade_single_turn(
            key="action_taken",
            payload=payload,
            config=config,
            parse=parse_action_config,
            observe=action_observations,
            grade=grade_action_rule,
            empty_comment="No action node or node_type configured.",
        )

    @staticmethod
    def _grade_single_turn(
        *,
        key: str,
        payload: Dict[str, Any],
        config: Dict[str, Any],
        parse: Callable[[Dict[str, Any]], Any],
        observe: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
        grade: Callable[..., Dict[str, Any]],
        empty_comment: str,
    ) -> Dict[str, Any]:
        """Grade one rule-based technique against a single turn's trace."""
        from app.services.route_action_rules import ScopeSlice
        from app.services.tool_catalog import resolve_node_labels

        try:
            rules = parse(config).rules
        except ValueError as exc:
            return {"key": key, "score": False, "passed": False,
                    "comment": f"Invalid {key} config: {exc}"}
        if not rules:
            return {"key": key, "score": False, "passed": False, "comment": empty_comment}

        workflow = payload.get("workflow")
        node_labels = resolve_node_labels(workflow) if workflow is not None else {}
        scope_slice = ScopeSlice(turns=[observe(payload.get("trace") or {})], total_turns=1)

        details = [
            grade(rule, scope_slice, node_labels, index)
            for index, rule in enumerate(rules, start=1)
        ]
        return _rules_result(key, details)

    async def _guardrail_nli(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used directly
        outputs: Any,
        reference_outputs: Any,
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        answer = _answer_text(config, payload, outputs)
        evidence = _resolve_grading_source(
            config,
            source_key="evidence_source",
            legacy_field_key="evidence_field",
            payload=payload,
        )

        # No evidence to check against → skip, never a false failure.
        if not answer or not evidence:
            return {
                "key": "nli_eval",
                "score": None,
                "passed": False,
                "not_evaluated": True,
                "comment": "Not evaluated: no answer or evidence source to compare.",
            }
        return await self.nli_result(answer, evidence, config)

    async def nli_result(self, answer: str, evidence: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """NLI's grading of an answer against its evidence; the checks that stick to a source with it share this."""
        # Transformer inference is blocking CPU work. Keep it off the event loop,
        # but give NLI its own deadline so one slow model becomes a readable metric
        # error and does not discard the other evaluation results for this case.
        try:
            nli_result = await asyncio.wait_for(
                asyncio.to_thread(
                    evaluation_nli_model.score_evidence,
                    answer,
                    evidence,
                    config.get("nli_model_name"),
                ),
                timeout=NLI_EVALUATION_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            return {
                "key": "nli_eval",
                "score": None,
                "passed": False,
                "error": True,
                "comment": (
                    "NLI evaluation error: the model did not respond "
                    "within the allowed time."
                ),
            }

        # Never silently grade only part of an answer. If the safe claim limit is
        # exceeded, report missing coverage instead of producing a misleading score.
        if not getattr(nli_result, "coverage_complete", True):
            return {
                "key": "nli_eval",
                "score": None,
                "passed": False,
                "not_evaluated": True,
                "comment": (
                    "Not evaluated: the answer requires "
                    f"{nli_result.total_claims} claim groups, above the safe "
                    f"limit of {NLI_MAX_ANSWER_CLAIMS}."
                ),
            }

        # The real NLI model could not run. Surface an error instead of silently
        # grading with the word-overlap heuristic.
        if nli_result.model_name is None:
            raise RuntimeError(
                "NLI model unavailable; refusing to fall back to word overlap."
            )

        min_entail_score = float(config.get("min_entail_score", 0.5))
        if not 0.0 <= min_entail_score <= 1.0:
            raise ValueError("NLI entailment threshold must be between 0 and 1.")
        fail_on_contradiction = bool(config.get("fail_on_contradiction", False))
        claim_results = tuple(getattr(nli_result, "claim_results", ()))
        if claim_results:
            unsupported_claims = [
                claim.text
                for claim in claim_results
                if claim.entail_score < min_entail_score
            ]
            contradicted_claims = [
                claim.text
                for claim in claim_results
                if claim.contradiction_score >= 0.5
            ]
            claims_checked = len(claim_results)
        else:
            # Compatibility for mocked/legacy model results without claim metadata.
            unsupported_claims = (
                [answer] if nli_result.entail_score < min_entail_score else []
            )
            contradicted_claims = (
                [answer] if nli_result.contradiction_score >= 0.5 else []
            )
            claims_checked = max(
                int(getattr(nli_result, "claims_evaluated", 0)),
                1,
            )

        supported_claims = claims_checked - len(unsupported_claims)
        contradiction_blocked = (
            fail_on_contradiction and bool(contradicted_claims)
        )
        passed = not unsupported_claims and not contradiction_blocked

        def _claim_previews(claims: list[str]) -> str:
            previews = []
            for claim in claims[:3]:
                normalized = " ".join(claim.split())
                previews.append(
                    f'"{normalized[:157]}..."'
                    if len(normalized) > 160
                    else f'"{normalized}"'
                )
            if len(claims) > 3:
                previews.append(f"and {len(claims) - 3} more")
            return "; ".join(previews)

        comment_parts = [
            f"{supported_claims}/{claims_checked} answer sections supported."
        ]
        if unsupported_claims:
            comment_parts.append(
                f"Unsupported: {_claim_previews(unsupported_claims)}."
            )
        if contradicted_claims:
            suffix = "" if fail_on_contradiction else " (not configured to fail)"
            comment_parts.append(
                "Strong contradiction observed: "
                f"{_claim_previews(contradicted_claims)}{suffix}."
            )
        comment_parts.append(
            f"Evidence chunks checked: {nli_result.chunks_evaluated}; "
            f"model={nli_result.model_name}."
        )
        if nli_result.evidence_truncated:
            comment_parts.append(
                "The evidence exceeded the safety limit and was evenly sampled."
            )

        return {
            "key": "nli_eval",
            "score": nli_result.entail_score,
            "passed": passed,
            "threshold": min_entail_score,
            "comment": " ".join(comment_parts),
            "claims_checked": claims_checked,
            "supported_claims": supported_claims,
            "unsupported_claims": unsupported_claims,
            "contradicted_claims": contradicted_claims,
            "chunks_checked": nli_result.chunks_evaluated,
            "evidence_bounded": nli_result.evidence_truncated,
            "model": nli_result.model_name,
        }

    async def _guardrail_provenance(
        self,
        *,
        inputs: Dict[str, Any],  # noqa: ARG002 - not used directly
        outputs: Any,
        reference_outputs: Any,
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        answer = _answer_text(config, payload, outputs)
        context_text = _resolve_grading_source(
            config,
            source_key="context_source",
            legacy_field_key="context_field",
            payload=payload,
        )

        # No grounding source to verify against → skip, never a false failure.
        if not answer or not context_text:
            return {
                "key": "provenance_eval",
                "score": None,
                "passed": False,
                "not_evaluated": True,
                "comment": "Not evaluated: no answer or grounding source to compare.",
            }

        use_llm_judge = bool(
            config.get("use_llm_judge", False)
            or config.get("provenance_mode") == "llm"
        )

        if not use_llm_judge:
            # Embeddings are the default; mode-less legacy configs grade the same
            # way rather than with the removed word-overlap heuristic.
            return await self.similarity_result(answer, context_text, config)
        score, reason = await self._run_provenance_judge(
            answer=answer,
            context=context_text,
            provider_id=config.get("llm_provider_id"),
            system_prompt_suffix=config.get("llm_judge_system_prompt_suffix") or "",
            usage_ref=payload.get("_usage_ref"),
            call_index=payload.get("_technique_index"),
        )
        if score is None:
            raise RuntimeError("Provenance LLM judge did not return a score.")
        return self._provenance_result(score, reason, config)

    async def similarity_result(self, answer: str, context: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """Provenance's embedding grading of an answer against its context; the checks share this."""
        score = await self._embedding_provenance_score(answer, context, config)
        return self._provenance_result(score, "Embedding similarity score", config)

    @staticmethod
    def _provenance_result(score: float, reason: str | None, config: Dict[str, Any]) -> Dict[str, Any]:
        min_score = float(config.get("min_score", 0.5))
        if not 0.0 <= min_score <= 1.0:
            raise ValueError("Provenance threshold must be between 0 and 1.")
        passed = score >= min_score

        return {
            "key": "provenance_eval",
            "score": score,
            "passed": passed,
            "threshold": min_score,
            "comment": f"{reason}; score={score:.3f}; threshold={min_score:.3f}",
        }

    async def _embedding_provenance_score(
        self, answer: str, context: str, config: Dict[str, Any]
    ) -> float:
        """Cosine similarity between answer and context using the configured
        embedding provider. Raises on failure so the caller reports an error
        rather than silently degrading to word overlap."""
        embedder = await self._get_embedder(config)
        answer_vec, context_vec = await embedder.embed_texts([answer, context])
        dot = sum(a * b for a, b in zip(answer_vec, context_vec))
        # Vectors are normalized, so the dot product is cosine similarity. Clamp to
        # [0, 1]: unrelated text (cosine near 0) scores near 0 and fails grounding.
        return max(0.0, min(1.0, dot))

    async def _get_embedder(self, config: Dict[str, Any]):
        """Build (and cache per provider/model) the embedder for provenance scoring."""
        from app.core.config.settings import settings
        from app.modules.data.providers.vector.embedding.base import EmbeddingConfig

        embedding_type = config.get("embedding_type", "huggingface")
        model_name = config.get("embedding_model_name", "all-MiniLM-L6-v2")

        if embedding_type == "openai":
            base_url = config.get("embedding_base_url") or None
            embedding_config = EmbeddingConfig(
                type="openai",
                model_name=model_name,
                api_key=config.get("embedding_api_key") or settings.OPENAI_API_KEY,
                base_url=base_url,
                normalize_embeddings=True,
            )
            cache_key = f"openai:{model_name}:{base_url}"
        elif embedding_type == "bedrock":
            model_id = config.get("embedding_model_id")
            region_name = config.get("embedding_region_name")
            embedding_config = EmbeddingConfig(
                type="bedrock",
                model_name="",
                model_id=model_id,
                region_name=region_name,
                normalize_embeddings=True,
            )
            cache_key = f"bedrock:{model_id}:{region_name}"
        else:
            embedding_config = EmbeddingConfig(
                type="huggingface",
                model_name=model_name,
                normalize_embeddings=True,
            )
            cache_key = f"huggingface:{model_name}"

        cached = self._embedder_cache.get(cache_key)
        if cached is not None:
            return cached

        embedder = embedding_config.get()
        # Embedders return False (not raise) on init failure — never cache a broken one.
        if not await embedder.initialize():
            raise RuntimeError(f"Embedding provider {embedding_type!r} failed to initialize.")
        self._embedder_cache[cache_key] = embedder
        return embedder

    async def _run_provenance_judge(
        self,
        *,
        answer: str,
        context: str,
        provider_id: str | None = None,
        system_prompt_suffix: str = "",
        usage_ref: "EvaluationUsageRef | None" = None,
        call_index: int | None = None,
    ) -> tuple[float | None, str | None]:
        """Grounding-locked judge used by provenance_eval; distinct from the rubric-based _llm_judge."""
        base_instructions = (
            "You are a strict provenance judge. Given a CONTEXT and an ANSWER, "
            "decide whether the answer is fully supported by the context, "
            "partially supported, or not supported."
        )

        extra_instructions = (
            f"\n\nAdditional instructions:\n{system_prompt_suffix.strip()}"
            if system_prompt_suffix.strip()
            else ""
        )

        json_format_requirement = (
            "\n\nReturn ONLY a compact JSON object in this exact format:\n"
            '{"verdict": "supported|partially_supported|unsupported", '
            '"score": 0.0-1.0, "reason": "short explanation"}\n'
            "Do not include any extra text or explanation."
        )

        system_prompt = base_instructions + extra_instructions + json_format_requirement
        user_content = f"CONTEXT:\n{context}\n\nANSWER:\n{answer}\n"
        return await self._invoke_json_judge(
            system_prompt=system_prompt,
            user_content=user_content,
            provider_id=provider_id,
            usage_ref=usage_ref,
            purpose="provenance_judge",
            call_index=call_index,
        )

    async def _invoke_json_judge(
        self,
        *,
        system_prompt: str,
        user_content: str,
        provider_id: str | None = None,
        usage_ref: "EvaluationUsageRef | None" = None,
        purpose: str | None = None,
        call_index: int | None = None,
        model: Any = None,
    ) -> tuple[float | None, str | None]:
        """Run an LLM judge returning compact JSON {score, reason}; shared by grounding + rubric judges."""
        llm = model
        if llm is None:
            llm_provider = injector.get(LLMProvider)
            llm = await llm_provider.get_model(provider_id)
        response = await llm.ainvoke(
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_content),
            ]
        )
        if usage_ref is not None and call_index is not None:
            try:
                usage = extract_usage_from_aimessage(response)
                usage_ref.entries.append(
                    {
                        "call_index": call_index,
                        "provider_id": (usage or {}).get("provider_id") or provider_id,
                        "purpose": purpose,
                        "usage": usage,
                    }
                )
            except Exception:
                logger.warning("Collecting judge usage failed", exc_info=True)
        raw_content = getattr(response, "text", None)
        if not isinstance(raw_content, str):
            raw_content = getattr(response, "content", "")
            if isinstance(raw_content, list):
                raw_content = " ".join(str(part) for part in raw_content)
        return _parse_judge_json(raw_content)

    async def _llm_judge(
        self,
        *,
        inputs: Dict[str, Any],
        outputs: Any,
        reference_outputs: Any,  # noqa: ARG002 - reserved for unified signature
        payload: Dict[str, Any],
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Grade the answer against one or more user-supplied rubrics."""
        rules = _parse_judge_rules(config)
        if not rules:
            return {
                "key": "llm_judge",
                "score": False,
                "passed": False,
                "comment": "No rubric configured for llm_judge.",
            }

        # Auto-provide the user's turn as the QUESTION so the wizard only needs a
        # rubric; a configured question_field still overrides it.
        default_question = inputs.get("message") if isinstance(inputs, dict) else ""
        question = _resolve_selector_value(
            config.get("question_field"), payload=payload, default=default_question
        )
        answer_text = _answer_text(config, payload, outputs)
        question_text = _normalize_text(question)
        provider_id = config.get("llm_provider_id")

        async def grade(index: int, rule: Dict[str, Any]) -> Dict[str, Any]:
            return await self._grade_judge_rule(
                rule,
                rule_number=index,
                question_text=question_text,
                answer_text=answer_text,
                payload=payload,
                provider_id=provider_id,
            )

        numbered = list(enumerate(rules, start=1))
        if payload.get("_judge_model") is not None:
            details = list(await asyncio.gather(*(grade(i, rule) for i, rule in numbered)))
        else:
            # Each rubric then builds its own model from the DB, and a session runs one query at a time.
            details = [await grade(i, rule) for i, rule in numbered]

        if len(details) == 1:
            return self._single_judge_result(details[0])
        return self._multi_judge_result(details)

    async def _grade_judge_rule(
        self,
        rule: Dict[str, Any],
        *,
        rule_number: int,
        question_text: str,
        answer_text: str,
        payload: Dict[str, Any],
        provider_id: str | None,
    ) -> Dict[str, Any]:
        """Run one rubric through the judge and return its per-rule detail."""
        label = rule["label"] or f"Rule {rule_number}"
        min_score = rule["min_score"]

        # New configs use a stable source preset. Saved legacy configs keep their
        # dotted source_field; an unresolved selected source skips instead of
        # silently degrading into a rubric-only judgment.
        source_type = rule.get("source_type")
        source_field = rule.get("source_field")
        source_required = False
        if isinstance(source_type, str):
            source_required = source_type != "none"
            source_text = _source_text(source_type, payload)
        elif isinstance(source_field, str) and source_field:
            source_required = True
            # A legacy "outputs" field is the reply, read like the "output" source.
            if source_field == "outputs":
                source_text = _source_text("output", payload)
            else:
                source_text = _serialize_judge_source(_read_path(payload, source_field))
        else:
            source_text = ""

        if source_required and not source_text:
            return {
                "rule_number": rule_number,
                "label": label,
                "score": None,
                "threshold": min_score,
                "passed": False,
                "not_evaluated": True,
                "reason": None,
                "comment": f"{label}: not evaluated — the grounding source was unavailable.",
            }

        # Without the frame, judges guessed what the score meant and contradicted their own reasons.
        system_prompt = (
            "You grade one reply from an AI assistant against a single criterion. "
            "QUESTION is what the user said, SOURCE (if present) is reference material, "
            "and ANSWER is the reply to grade.\n\n"
            f"CRITERION:\n{rule['rubric']}\n\n"
            "Judge only this criterion, not the reply's overall quality or helpfulness. "
            "Score 1.0 when the reply fully meets it, 0.0 when it clearly does not, and in "
            "between only for partial compliance. A criterion that applies only in some "
            "situations is met when this reply is not one of them.\n\n"
            "Return ONLY a compact JSON object in this exact format:\n"
            '{"score": 0.0-1.0, "reason": "short explanation"}\n'
            "Do not include any extra text or explanation."
        )
        user_parts = []
        if question_text:
            user_parts.append(f"QUESTION:\n{question_text}")
        if source_text:
            user_parts.append(f"SOURCE:\n{source_text}")
        user_parts.append(f"ANSWER:\n{answer_text}")

        score, reason = await self._invoke_json_judge(
            system_prompt=system_prompt,
            user_content="\n\n".join(user_parts),
            provider_id=provider_id,
            usage_ref=payload.get("_usage_ref"),
            purpose="llm_judge",
            call_index=_judge_rule_call_index(payload, rule_number),
            model=payload.get("_judge_model"),
        )
        # A missing score means the judge output was malformed — our evaluator's
        # problem, not the agent's. Report it as an error, not a failing answer.
        if score is None:
            return {
                "rule_number": rule_number,
                "label": label,
                "score": None,
                "threshold": min_score,
                "passed": False,
                "error": True,
                "reason": reason,
                "comment": f"{label}: {reason or 'LLM judge did not return a usable score.'}",
            }

        passed = score >= min_score
        return {
            "rule_number": rule_number,
            "label": label,
            "score": score,
            "threshold": min_score,
            "passed": passed,
            "reason": reason,
            "comment": f"{label}: {reason or 'no reason'}; score={score:.2f}; threshold={min_score:.2f}",
        }

    @staticmethod
    def _single_judge_result(detail: Dict[str, Any]) -> Dict[str, Any]:
        """Legacy single-rubric result shape, unchanged for stored configs."""
        if detail.get("not_evaluated"):
            return {
                "key": "llm_judge",
                "score": None,
                "passed": False,
                "not_evaluated": True,
                "comment": "Not evaluated: the selected grounding source was unavailable.",
            }
        if detail.get("error"):
            return {
                "key": "llm_judge",
                "score": None,
                "passed": False,
                "error": True,
                "comment": detail.get("reason") or "LLM judge did not return a usable score.",
            }
        return {
            "key": "llm_judge",
            "score": detail["score"],
            "passed": detail["passed"],
            "threshold": detail["threshold"],
            "comment": f"{detail.get('reason') or 'no reason'}; threshold={detail['threshold']:.2f}",
            "details": [detail],
        }

    @staticmethod
    def _multi_judge_result(details: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Roll several judge rules into one metric, mirroring Tool Usage semantics:
        errors surface as an evaluator error, skipped rules are excluded from the
        score, and the metric passes only when every graded rule passes."""
        errored = [detail for detail in details if detail.get("error")]
        if errored:
            return {
                "key": "llm_judge",
                "score": None,
                "passed": False,
                "error": True,
                "comment": f"{len(errored)} judge rule(s) failed to run. {errored[0]['comment']}",
                "details": details,
            }

        graded = [d for d in details if not d.get("not_evaluated")]
        skipped = len(details) - len(graded)
        if not graded:
            return {
                "key": "llm_judge",
                "score": None,
                "passed": False,
                "not_evaluated": True,
                "comment": "Not evaluated: no judge rule had an available grounding source.",
                "details": details,
            }

        passed_count = sum(1 for detail in graded if detail["passed"])
        comment = f"{passed_count} of {len(graded)} judge rule(s) passed."
        if skipped:
            comment += f" {skipped} not evaluated."
        failing = [detail["comment"] for detail in graded if not detail["passed"]]
        if failing:
            comment += " " + " ".join(failing[:2])
            if len(failing) > 2:
                comment += f" (+{len(failing) - 2} more)"
        return {
            "key": "llm_judge",
            "score": passed_count / len(graded),
            "passed": passed_count == len(graded),
            "comment": comment,
            "details": details,
        }


@inject
class TestSuiteService:
    """
    Business logic for test suites, cases, runs, and results.
    """

    def __init__(
        self,
        suite_repo: TestSuiteRepository,
        case_repo: TestCaseRepository,
        run_repo: TestRunRepository,
        result_repo: TestResultRepository,
        evaluation_repo: TestEvaluationRepository,
        tool_rule_result_repo: TestToolRuleResultRepository,
        workflow_service: WorkflowService,
        conversation_repo: ConversationRepository,
    ) -> None:
        self.suite_repo = suite_repo
        self.case_repo = case_repo
        self.run_repo = run_repo
        self.result_repo = result_repo
        self.evaluation_repo = evaluation_repo
        self.tool_rule_result_repo = tool_rule_result_repo
        self.workflow_service = workflow_service
        self.conversation_repo = conversation_repo
        self.evaluators = SimpleEvaluatorRegistry()

    # ---- Suites -----------------------------------------------------------

    async def create_suite(self, data: TestSuiteCreate) -> TestSuiteInDB:
        payload = data.model_dump()
        payload["category"] = await self._known_category(payload.get("category"))
        orm = TestSuiteModel(**payload)
        created = await self.suite_repo.create(orm)
        return TestSuiteInDB.model_validate(created, from_attributes=True)

    async def list_suites(self) -> List[TestSuiteInDB]:
        suites = await self.suite_repo.get_all()
        return [TestSuiteInDB.model_validate(s, from_attributes=True) for s in suites]

    async def get_suite(self, suite_id: UUID) -> TestSuiteInDB:
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        return TestSuiteInDB.model_validate(suite, from_attributes=True)

    async def update_suite(self, suite_id: UUID, data: TestSuiteUpdate) -> TestSuiteInDB:
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)

        payload = data.model_dump(exclude_unset=True)
        if "category" in payload:
            # As for evaluations: "" clears it, null leaves it.
            if payload["category"] is None:
                del payload["category"]
            else:
                payload["category"] = await self._known_category(payload["category"]) or None
        for key, value in payload.items():
            setattr(suite, key, value)
        updated = await self.suite_repo.update(suite)
        return TestSuiteInDB.model_validate(updated, from_attributes=True)

    # ---- Categories -------------------------------------------------------

    async def list_categories(self) -> List[str]:
        """The categories datasets and evaluations use, each once, in alphabetical order."""
        names = sorted(await self.evaluation_repo.categories(), key=lambda name: (name.casefold(), name))
        # Spellings that differ only in case, as two saves at once can leave, show once.
        unique: Dict[str, str] = {}
        for name in names:
            unique.setdefault(name.lower(), name)
        return list(unique.values())

    async def _known_category(self, category: Optional[str]) -> Optional[str]:
        """The spelling already in use for this category, whatever its case; empty stays empty."""
        if not category:
            return category
        return await self.evaluation_repo.category_spelling(category) or category

    async def delete_suite(self, suite_id: UUID) -> None:
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        evaluations = await self.evaluation_repo.get_all_for_suite(suite_id)
        for evaluation in evaluations:
            await self.run_repo.soft_delete_all_by_ids(list(evaluation.run_ids or []))
            await self.evaluation_repo.soft_delete(evaluation)
        await self.suite_repo.soft_delete(suite)

    # ---- Cases ------------------------------------------------------------

    async def add_case(self, data: TestCaseCreate) -> TestCaseInDB:
        if not data.suite_id:
            raise AppException(
                status_code=400,
                error_key=ErrorKey.MISSING_PARAMETER,
                error_detail="suite_id is required to create a test case",
            )
        suite = await self.suite_repo.get_by_id(data.suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        orm = TestCaseModel(
            suite_id=data.suite_id,
            input_data=data.input_data,
            expected_output=data.expected_output,
            expected_articles=data.expected_articles,
            tags=data.tags,
            weight=data.weight,
            source_conversation_id=data.source_conversation_id,
            turn_index=data.turn_index,
        )
        created = await self.case_repo.create(orm)
        return TestCaseInDB.model_validate(created, from_attributes=True)

    async def list_cases_for_suite(self, suite_id: UUID) -> List[TestCaseInDB]:
        rows = await self.case_repo.get_all_for_suite(suite_id)
        return [TestCaseInDB.model_validate(c, from_attributes=True) for c in rows]

    async def update_case(self, case_id: UUID, data: TestCaseUpdate) -> TestCaseInDB:
        case = await self.case_repo.get_by_id(case_id)
        if not case:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        payload = data.model_dump(exclude_unset=True)
        for key, value in payload.items():
            setattr(case, key, value)
        updated = await self.case_repo.update(case)
        return TestCaseInDB.model_validate(updated, from_attributes=True)

    async def delete_case(self, case_id: UUID) -> None:
        case = await self.case_repo.get_by_id(case_id)
        if not case:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        # Soft, like removing a conversation: past results still reference the turn.
        await self.case_repo.soft_delete(case)

    async def _import_conversations(
        self,
        suite_id: UUID,
        conversation_ids: List[UUID],
        replace: bool,
    ) -> Tuple[
        List[TestCaseModel],
        List[ImportedConversationResult],
        Dict[UUID, AppException],
    ]:
        """Import several conversations as one batch.

        Returns the created cases, one outcome per requested conversation, and the
        failures keyed by conversation so a single-conversation import can re-raise.
        """
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)

        # The same conversation picked twice is one import, not two.
        requested = list(dict.fromkeys(conversation_ids))

        # Every conversation is read and checked before anything is deleted, so one
        # unusable id in a selection cannot cost the dataset turns it already had.
        turns_by_conversation: Dict[UUID, List[Tuple[str, str]]] = {}
        failures: Dict[UUID, AppException] = {}
        for conversation_id in requested:
            conversation = await self.conversation_repo.fetch_conversation_by_id(
                conversation_id, include_messages=True
            )
            if not conversation:
                failures[conversation_id] = AppException(
                    status_code=404, error_key=ErrorKey.NOT_FOUND
                )
                continue
            turns = extract_qa_pairs(conversation.messages)
            if not turns:
                failures[conversation_id] = AppException(
                    status_code=400,
                    error_key=ErrorKey.TRANSCRIPT_EMPTY,
                    error_detail="Conversation has no question/answer turns to import",
                )
                continue
            turns_by_conversation[conversation_id] = turns

        # A re-import refreshes a conversation rather than adding a new one, so it
        # inherits the date its turns first landed here and keeps its place in the
        # dataset instead of dropping to the end.
        existing = await self.case_repo.get_all_for_suite(suite_id)
        joined_at: Dict[UUID, Any] = {}
        for case in existing:
            key = case.source_conversation_id
            if not key or not case.created_at:
                continue
            if key not in joined_at or case.created_at < joined_at[key]:
                joined_at[key] = case.created_at

        cases: List[TestCaseModel] = []
        # Nothing usable means nothing to delete either, or a failed selection would
        # wipe the dataset on its way to importing none of it.
        if turns_by_conversation:
            # Replacing the suite wipes every conversation; otherwise re-importing the
            # same conversation replaces only its own turns, keeping the append
            # idempotent.
            if replace:
                await self.case_repo.soft_delete_all_for_suite(suite_id, commit=False)
            else:
                for conversation_id in turns_by_conversation:
                    await self.case_repo.soft_delete_for_conversation(
                        suite_id, conversation_id, commit=False
                    )

            for conversation_id, turns in turns_by_conversation.items():
                joined = joined_at.get(conversation_id)
                for turn_index, (question, answer) in enumerate(turns):
                    cases.append(
                        TestCaseModel(
                            suite_id=suite_id,
                            source_conversation_id=conversation_id,
                            turn_index=turn_index,
                            input_data={"message": question},
                            expected_output={"value": answer},
                            tags=["imported"],
                            **({"created_at": joined} if joined else {}),
                        )
                    )

        # One insert for the whole selection rather than one per conversation.
        created = await self.case_repo.create_many(cases) if cases else []

        results = [
            ImportedConversationResult(
                conversation_id=conversation_id,
                status="failed",
                detail=_IMPORT_FAILURE_DETAILS.get(
                    failures[conversation_id].error_key, "Conversation could not be imported."
                ),
            )
            if conversation_id in failures
            else ImportedConversationResult(
                conversation_id=conversation_id,
                status="replaced" if conversation_id in joined_at else "imported",
                turns=len(turns_by_conversation[conversation_id]),
            )
            for conversation_id in requested
        ]
        return created, results, failures

    async def import_cases_from_conversation(
        self, suite_id: UUID, conversation_id: UUID, replace: bool = False
    ) -> List[TestCaseInDB]:
        created, _results, failures = await self._import_conversations(
            suite_id, [conversation_id], replace
        )
        failure = failures.get(conversation_id)
        if failure:
            raise failure
        return [TestCaseInDB.model_validate(c, from_attributes=True) for c in created]

    async def import_cases_from_conversations(
        self,
        suite_id: UUID,
        conversation_ids: List[UUID],
        replace: bool = False,
    ) -> ImportCasesFromConversationsResult:
        """Import a selection of conversations, reporting each one's outcome."""
        created, results, _failures = await self._import_conversations(
            suite_id, conversation_ids, replace
        )
        return ImportCasesFromConversationsResult(
            cases=[TestCase.model_validate(c, from_attributes=True) for c in created],
            results=results,
            imported=sum(1 for r in results if r.status == "imported"),
            replaced=sum(1 for r in results if r.status == "replaced"),
            failed=sum(1 for r in results if r.status == "failed"),
        )

    async def _plan_file_import(self, suite_id: UUID, uploads: List[DatasetUpload]) -> _FileImportPlan:
        """Read every file and decide which conversations it adds and which expected articles it sets, writing nothing."""
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)

        # Conversations already here turn for turn are not added again; the file
        # only sets their expected articles.
        in_dataset = _conversations_by_content(await self.case_repo.get_all_for_suite(suite_id))
        # Where each conversation of this import first appeared, by file position.
        first_seen: Dict[str, int] = {}
        # Conversations already here whose first copy in this import left them as they are.
        settled: Set[str] = set()

        files: List[DatasetFileResult] = []
        accepted: List[List[DatasetTurn]] = []
        article_changes: List[Tuple[TestCaseModel, List[str]]] = []
        for position, upload in enumerate(uploads):
            if upload.error:
                files.append(
                    DatasetFileResult(
                        filename=upload.filename,
                        status=FILE_STATUS_FAILED,
                        errors=[upload.error],
                    )
                )
                continue
            parsed = parse_dataset_file(upload.content)
            entry = DatasetFileResult(
                filename=upload.filename, status=parsed.status, errors=parsed.errors
            )
            for conversation in parsed.conversations:
                key = conversation_key(
                    (turn.input_data, turn.expected_output) for turn in conversation
                )
                is_first_copy_of_existing = key in in_dataset and key not in first_seen
                if is_first_copy_of_existing:
                    changed_copies = [] if key in settled else _article_changes(in_dataset[key], conversation)
                    if not changed_copies:
                        # The first copy decides; a later one cannot change the articles.
                        settled.add(key)
                        entry.duplicates += 1
                        continue
                    first_seen[key] = position
                    for changes in changed_copies:
                        article_changes.extend(changes)
                    entry.articles_updated += len(changed_copies)
                    continue
                if key in first_seen:
                    entry.repeated += 1
                    if first_seen[key] not in entry.repeated_from:
                        entry.repeated_from.append(first_seen[key])
                    continue
                first_seen[key] = position
                accepted.append(conversation)
                entry.conversations += 1
                entry.turns += len(conversation)
            files.append(entry)

        turns = sum(entry.turns for entry in files)
        result = ImportCasesFromFilesResult(
            files=files,
            conversations=len(accepted),
            turns=turns,
            duplicates=sum(entry.duplicates for entry in files),
            articles_updated=sum(entry.articles_updated for entry in files),
            repeated=sum(entry.repeated for entry in files),
            failed_files=sum(1 for entry in files if entry.status != FILE_STATUS_OK),
            error=turn_limit_error(turns),
        )
        return _FileImportPlan(result, accepted, article_changes)

    async def preview_cases_from_files(
        self, suite_id: UUID, uploads: List[DatasetUpload]
    ) -> ImportCasesFromFilesResult:
        """Report what importing these files would add, without saving anything."""
        plan = await self._plan_file_import(suite_id, uploads)
        return plan.result

    async def import_cases_from_files(
        self, suite_id: UUID, uploads: List[DatasetUpload]
    ) -> ImportCasesFromFilesResult:
        """Add every new conversation from the readable files in one insert, and set the files' expected articles on those already here."""
        plan = await self._plan_file_import(suite_id, uploads)
        if plan.result.error:
            raise invalid_file_import(plan.result.error)

        cases: List[TestCaseModel] = []
        for conversation in plan.accepted:
            conversation_id = uuid4()
            for turn_index, turn in enumerate(conversation):
                cases.append(
                    TestCaseModel(
                        suite_id=suite_id,
                        source_conversation_id=conversation_id,
                        turn_index=turn_index,
                        input_data=turn.input_data,
                        expected_output=turn.expected_output,
                        expected_articles=turn.expected_articles,
                        tags=turn.tags,
                        weight=turn.weight,
                    )
                )
        if cases:
            await self.case_repo.add_many(cases)
        if plan.article_changes:
            await self.case_repo.set_expected_articles(plan.article_changes)
        return plan.result

    async def remove_conversation_from_suite(
        self, suite_id: UUID, conversation_id: UUID
    ) -> None:
        """Soft-delete the cases imported from one conversation into a suite."""
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        await self.case_repo.soft_delete_for_conversation(suite_id, conversation_id)

    async def list_suites_for_conversation(
        self, conversation_id: UUID
    ) -> List[ConversationSuiteMembership]:
        """Every dataset, saying what each already holds of this conversation.

        Datasets the conversation is not in are included with zero turns, because
        this answers "where can I add it" as much as "where is it already".
        """
        suites = await self.suite_repo.get_all()
        membership = await self.case_repo.get_conversation_membership(conversation_id)
        by_suite = {row[0]: (row[1], row[2]) for row in membership}

        entries = [
            ConversationSuiteMembership(
                suite_id=suite.id,
                name=suite.name,
                description=suite.description,
                turns=by_suite.get(suite.id, (0, None))[0],
                added_at=by_suite.get(suite.id, (0, None))[1],
            )
            for suite in suites
        ]
        # list_suites has no ORDER BY, so the picker would otherwise get DB order.
        entries.sort(key=lambda entry: entry.name.casefold())
        return entries

    async def add_conversation_to_suites(
        self, conversation_id: UUID, suite_ids: List[UUID]
    ) -> AddConversationToSuitesResult:
        """Add one conversation to several datasets, reporting each one's outcome.

        A dataset that already holds the conversation has its turns refreshed, so
        the same call covers both a first add and a re-import.
        """
        # Read the conversation once up front: it is the same for every dataset, so
        # a bad id is one error rather than the same failure repeated per dataset.
        conversation = await self.conversation_repo.fetch_conversation_by_id(
            conversation_id, include_messages=True
        )
        if not conversation:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        if not extract_qa_pairs(conversation.messages):
            raise AppException(
                status_code=400,
                error_key=ErrorKey.TRANSCRIPT_EMPTY,
                error_detail="Conversation has no question/answer turns to import",
            )

        # The same dataset picked twice is one add, not two.
        requested = list(dict.fromkeys(suite_ids))

        results: List[ConversationSuiteImportResult] = []
        for suite_id in requested:
            try:
                _created, outcomes, _failures = await self._import_conversations(
                    suite_id, [conversation_id], replace=False
                )
            except AppException:
                # Only a missing dataset reaches here; a bad conversation was
                # already rejected above.
                results.append(
                    ConversationSuiteImportResult(
                        suite_id=suite_id,
                        status="failed",
                        detail="Dataset not found.",
                    )
                )
                continue
            outcome = outcomes[0]
            results.append(
                ConversationSuiteImportResult(
                    suite_id=suite_id,
                    status=outcome.status,
                    turns=outcome.turns,
                    detail=outcome.detail,
                )
            )

        return AddConversationToSuitesResult(
            results=results,
            imported=sum(1 for r in results if r.status == "imported"),
            replaced=sum(1 for r in results if r.status == "replaced"),
            failed=sum(1 for r in results if r.status == "failed"),
        )

    # ---- Runs -------------------------------------------------------------

    async def create_run(self, suite_id: UUID, data: TestRunCreate) -> TestRunInDB:
        """
        Validate the suite/workflow and create a TestRun with status ``queued``.
        Does NOT execute the run — the caller is responsible for dispatching
        the background task.
        """
        suite = await self.suite_repo.get_by_id(suite_id)
        if not suite:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)

        target_workflow_id = data.workflow_id or suite.workflow_id
        if not target_workflow_id:
            raise AppException(
                status_code=400,
                error_key=ErrorKey.MISSING_PARAMETER,
                error_detail=(
                    "workflow_id is required to start a run when dataset "
                    "does not define a default workflow"
                ),
            )
        workflow: WorkflowInDB = await self.workflow_service.get_by_id(
            UUID(str(target_workflow_id))
        )

        run = TestRunModel(
            suite_id=suite.id,
            workflow_id=workflow.id,
            status="queued",
            techniques=list(data.techniques),
            summary_metrics=None,
            config_snapshot=_run_config_snapshot(data),
        )

        created = await self.run_repo.create(run)
        # Commit so the row exists before the caller dispatches the Celery task
        await self.run_repo.db.commit()
        return TestRunInDB.model_validate(created, from_attributes=True)

    async def _fail_run(self, run: TestRunModel, error: str) -> None:
        """Move a run to the terminal failed state and notify the user."""
        previous_status = run.status
        run.status = "failed"
        run.summary_metrics = {"error": error}
        try:
            await self.run_repo.update(run)
        except Exception:
            # A failed status in memory tells callers the user was notified; they weren't.
            run.status = previous_status
            raise
        emit_notification(
            socket_connection_manager=injector.get(SocketConnectionManager),
            tenant_id=get_tenant_context(),
            payload=evaluation_run_failed_notification(run.id),
        )

    async def _default_judge_provider_id(self) -> str | None:
        """Judge configs may omit a provider, and ``get_model(None)`` serves the first row"""
        try:
            from app.services.llm_providers import LlmProviderService

            providers = await injector.get(LlmProviderService).get_all()
            return str(providers[0].id) if providers else None
        except Exception:
            logger.warning("Could not resolve the default judge LLM provider", exc_info=True)
            return None

    async def _persist_judge_usage(
        self, usage_ref: EvaluationUsageRef, cache: Dict[str, Tuple[str, str]]
    ) -> None:
        """Resolve each judge call's provider identity, then record the case's batch."""
        from app.modules.workflow.engine.llm_usage_tracking import resolve_provider_model
        from app.services.llm_usage_recorder import LlmUsageRecorder

        default_id = None
        if any(not collected.get("provider_id") for collected in usage_ref.entries):
            default_id = await self._default_judge_provider_id()

        entries: List[Dict[str, Any]] = []
        for collected in usage_ref.entries:
            effective_id = collected.get("provider_id") or default_id
            provider, model = await resolve_provider_model(effective_id, cache)
            entries.append(
                {
                    **collected,
                    "provider": provider,
                    "model": model,
                    "llm_provider_id": coerce_uuid(effective_id),
                }
            )

        await LlmUsageRecorder().record_evaluation_calls(
            usage_ref.execution_id,
            entries,
            workflow_id=usage_ref.workflow_id,
            agent_id=usage_ref.agent_id,
        )

    async def _flush_judge_usage(
        self,
        usage_ref: Optional[EvaluationUsageRef],
        cache: Dict[str, Tuple[str, str]],
        metering_state: Dict[str, Any],
    ) -> None:
        if usage_ref is None or not usage_ref.entries or metering_state.get("timed_out"):
            return
        try:
            await asyncio.wait_for(
                self._persist_judge_usage(usage_ref, cache),
                timeout=EVALUATION_USAGE_FLUSH_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            metering_state["timed_out"] = True
            logger.warning("Evaluation usage metering timed out; disabled for the rest of this run")
        except Exception:
            logger.warning("Recording evaluation LLM usage failed", exc_info=True)

    async def _execute_run(
        self,
        suite: TestSuiteModel,
        workflow: WorkflowInDB,
        run: TestRunModel,
        run_input_metadata: Dict[str, Any] | None = None,
        technique_configs: Dict[str, Dict[str, Any]] | None = None,
    ) -> None:
        """Guarantee a terminal state: any unhandled error marks the run failed."""
        try:
            await self._execute_run_inner(
                suite,
                workflow,
                run,
                run_input_metadata=run_input_metadata,
                technique_configs=technique_configs,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("Test run %s failed unexpectedly: %s", run.id, exc)
            if run.status not in ("completed", "failed"):
                try:
                    await self._fail_run(run, UNEXPECTED_RUN_FAILURE_ERROR)
                except Exception:  # pylint: disable=broad-except
                    # The task retries this write; raising here would hide the real error.
                    logger.exception("Could not mark test run %s failed", run.id)
            raise

    async def _execute_run_inner(
        self,
        suite: TestSuiteModel,
        workflow: WorkflowInDB,
        run: TestRunModel,
        run_input_metadata: Dict[str, Any] | None = None,
        technique_configs: Dict[str, Dict[str, Any]] | None = None,
    ) -> None:
        # The run's time limit counts from here.
        started = time.monotonic()
        # Mark running
        run.status = "running"
        await self.run_repo.update(run)
        # Commit the RUNNING marker so it is visible during the long execution
        await self.run_repo.db.commit()

        # Load cases
        cases = await self.list_cases_for_suite(suite.id)
        if not cases:
            await self._fail_run(run, "No test cases in suite")
            return

        # Build workflow config for engine
        workflow_config = {
            "id": str(workflow.id),
            "nodes": workflow.nodes or [],
            "edges": workflow.edges or [],
        }
        engine = WorkflowEngine(workflow_config)

        evaluator_keys = run.techniques or self.evaluators.default_techniques()
        # Rule-based techniques are graded once per scope from what the run observed
        # (not per case), so they are pulled out of the per-case techniques to avoid
        # double counting.
        rule_keys = [k for k in evaluator_keys if k in RULE_ROW_TECHNIQUES]
        per_case_keys = [k for k in evaluator_keys if k not in RULE_ROW_TECHNIQUES]
        tool_usage_requested = TOOL_USED_TECHNIQUE in rule_keys
        route_or_action_requested = bool(
            {ROUTE_TAKEN_TECHNIQUE, ACTION_TAKEN_TECHNIQUE} & set(rule_keys)
        )

        per_case_metrics: List[Dict[str, Any]] = []
        status_counts: Dict[str, int] = {}
        # Each stored turn's status and metrics, so the run can count its conversations at the end.
        stored_turns: Dict[str, StoredResult] = {}
        case_events: Dict[str, List[Dict[str, Any]]] = {}
        case_executed_agents: Dict[str, set] = {}
        case_routes: Dict[str, List[Dict[str, Any]]] = {}
        case_actions: Dict[str, List[Dict[str, Any]]] = {}
        checks_requested = CHECKS_TECHNIQUE in rule_keys
        # The dotted paths the checks read, taken from each turn while its trace is at hand.
        try:
            paths_for_checks = (
                check_paths(parse_checks_config((technique_configs or {}).get(CHECKS_TECHNIQUE)).checks)
                if checks_requested
                else []
            )
        except ValueError:
            paths_for_checks = []
        case_turns: Dict[str, TurnRecord] = {}
        case_value_maps: Dict[str, Dict[str, str]] = {}
        provider_name_cache: Dict[str, Tuple[str, str]] = {}
        metering_state: Dict[str, Any] = {"timed_out": False}
        stateful_inputs = _stateful_inputs(workflow.nodes or [])
        hidden_keys = get_hidden_keys(workflow.nodes or [])
        per_turn_keys = PER_MESSAGE_INPUT_KEYS | _form_field_names(workflow.nodes or [])
        # State lives in memory only when something can write it.
        keeps_state = bool(stateful_inputs) or any(
            isinstance(n, dict) and n.get("type") in ("setStateNode", "workflowExecutorNode")
            for n in workflow.nodes or []
        )

        def remember_turn(
            case: TestCaseInDB,
            trace: Dict[str, Any] | None,
            inputs: Dict[str, Any],
            raw_arguments: Dict[str, Any],
            *,
            crashed: bool = False,
            error: str | None = None,
            waiting_for_human: bool = False,
            grading_context: Dict[str, Any] | None = None,
        ) -> None:
            """Keep what a turn did for the checks, which are graded once every turn has run."""
            if not checks_requested:
                return
            try:
                case_turns[str(case.id)] = turn_record(
                    case,
                    trace,
                    inputs,
                    raw_arguments,
                    paths_for_checks,
                    crashed=crashed,
                    error=error,
                    waiting_for_human=waiting_for_human,
                    grading_context=grading_context,
                )
                case_value_maps[str(case.id)] = _hidden_value_map(hidden_keys, trace, inputs)
            except Exception:  # pylint: disable=broad-except
                logger.warning("Could not keep evaluation case %s for its checks", case.id, exc_info=True)
                remember_unreadable(case, crashed=crashed, error=error)

        def remember_unreadable(case: TestCaseInDB, *, crashed: bool = False, error: str | None = None) -> None:
            """A turn that ran but whose trace could not be read is not checked, and says why; a crash still fails."""
            if checks_requested and str(case.id) not in case_turns:
                case_turns[str(case.id)] = TurnRecord(
                    case_id=str(case.id),
                    conversation_key=str(case.source_conversation_id or case.id),
                    turn_index=case.turn_index,
                    position=0,
                    message=_normalize_text((case.input_data or {}).get("message")),
                    crashed=crashed,
                    error=error,
                    ran=False,
                    skip_reason=UNREADABLE_TURN,
                )

        async def record_case_error(
            case: TestCaseInDB,
            error: str,
            status: str,
            execution_trace: Dict[str, Any] | None = None,
            inputs: Dict[str, Any] | None = None,
        ) -> None:
            status_counts[status] = status_counts.get(status, 0) + 1
            stored_turns[str(case.id)] = StoredResult(case_id=case.id, status=status)
            value_map = _hidden_value_map(hidden_keys, execution_trace, inputs or {})
            # The last-resort write for a turn, so a trace that cannot be stored is dropped, not raised.
            try:
                stored_trace = mask_hidden_values(execution_trace, value_map)
            except Exception:  # pylint: disable=broad-except
                logger.warning("Could not store the trace of evaluation case %s", case.id, exc_info=True)
                stored_trace = None
            await self.result_repo.create(
                TestResultModel(
                    run_id=run.id,
                    case_id=case.id,
                    actual_output=None,
                    execution_trace=stored_trace,
                    metrics=None,
                    error=mask_hidden_values(error, value_map),
                    status=status,
                )
            )

        async def failed_turn_trace(states: List[Any]) -> Dict[str, Any] | None:
            """How far a failed turn got, so the step that broke can be seen."""
            if not states:
                return None
            try:
                trace = states[0].format_state_as_response()
                trace["stateful_values"] = await _stateful_values(
                    states[0], trace, stateful_inputs, read_memory=keeps_state
                )
                return trace
            except Exception:  # pylint: disable=broad-except
                logger.warning("Could not read the trace of a failed evaluation turn", exc_info=True)
                return None

        async def fail_turn(
            case: TestCaseInDB,
            error: str,
            states: List[Any],
            inputs: Dict[str, Any],
            raw_arguments: Dict[str, Any],
        ) -> str:
            """Store a turn that did not finish, with how far it got."""
            trace = await failed_turn_trace(states)
            remember_turn(case, trace, inputs, raw_arguments, crashed=True, error=error)
            await record_case_error(case, error, ResultStatus.EXECUTION_FAILED, trace, inputs)
            return "failed"

        async def execute_single(
            case: TestCaseInDB, thread_id: str | None, carried: Dict[str, Any]
        ) -> str:
            """Run one turn and report whether it completed, failed, or paused."""
            # A threadless turn runs on a throwaway thread, forgotten once the turn is graded.
            run_thread_id = thread_id or str(uuid4())
            if not thread_id:
                ConversationMemory.track_children(run_thread_id)
            try:
                return await run_turn(case, thread_id, run_thread_id, carried)
            finally:
                if not thread_id:
                    await _forget_thread(run_thread_id)

        async def run_turn(
            case: TestCaseInDB,
            thread_id: str | None,
            run_thread_id: str,
            carried: Dict[str, Any],
        ) -> str:
            merged_input: Dict[str, Any] = {}
            if run_input_metadata:
                merged_input.update(run_input_metadata)
                # use_memory configures the run; it is not a workflow input.
                merged_input.pop("use_memory", None)
            if suite.default_input_metadata:
                merged_input.update(suite.default_input_metadata)
            # This turn's own conversation-level inputs are already in carried.
            merged_input.update(carried)
            merged_input.update(
                {key: value for key, value in (case.input_data or {}).items() if key in per_turn_keys}
            )

            # Applied last so stored run, suite or case metadata cannot point a
            # case at another conversation's memory thread.
            if thread_id:
                merged_input["thread_id"] = thread_id
            else:
                merged_input.pop("thread_id", None)
            # Execution and scoring fail differently: a turn that never ran or never
            # reached memory breaks the thread, while a scoring error does not.
            states: List[Any] = []
            raw_arguments: Dict[str, Any] = {}
            # Checks compare real tool arguments, which the stored events redact.
            raw_token = RAW_TOOL_ARGUMENTS.set(raw_arguments) if checks_requested else None
            try:
                state = await asyncio.wait_for(
                    engine.execute_from_node(
                        # The case's attachments name File Manager files by id; resolve them
                        # as a chat turn would, or the nodes (File Reader included) skip them.
                        input_data=await resolve_attachments_by_file_id(merged_input),
                        thread_id=run_thread_id,
                        persist=bool(thread_id),
                        await_persist=bool(thread_id),
                        usage_context=WorkflowUsageContext(
                            source="test_suite", workflow_id=coerce_uuid(engine.workflow_id)
                        ),
                        state_sink=states,
                    ),
                    timeout=CASE_EXECUTION_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.error("Test case %s timed out after %ss", case.id, CASE_EXECUTION_TIMEOUT_SECONDS)
                return await fail_turn(
                    case,
                    f"Execution timed out after {CASE_EXECUTION_TIMEOUT_SECONDS}s",
                    states,
                    merged_input,
                    raw_arguments,
                )
            except MemoryPersistenceError as exc:
                logger.error("Memory write failed for test case %s: %s", case.id, exc)
                return await fail_turn(
                    case, f"Memory write failed, later turns skipped: {exc}", states, merged_input, raw_arguments
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.exception("Error executing test case %s: %s", case.id, exc)
                return await fail_turn(case, f"Execution failed: {exc}", states, merged_input, raw_arguments)
            finally:
                if raw_token is not None:
                    RAW_TOOL_ARGUMENTS.reset(raw_token)

            # The engine reports some failures on the state instead of raising, and
            # a failed run is never written to memory.
            if getattr(state, "status", None) == "failed":
                reason = _failure_reason(state)
                logger.error("Test case %s finished in a failed state: %s", case.id, reason)
                return await fail_turn(case, f"Execution failed: {reason}", [state], merged_input, raw_arguments)

            waiting_for_human = _is_waiting_for_human(state.output)
            execution_trace: Dict[str, Any] | None = None
            try:
                output = state.output
                truncated_output = _truncate_output(output)
                # Capture full workflow execution response in the same shape used
                # elsewhere in the app.
                execution_trace = state.format_state_as_response()
                execution_trace["stateful_values"] = await _stateful_values(
                    state, execution_trace, stateful_inputs, read_memory=keeps_state
                )
                if tool_usage_requested:
                    node_status = (execution_trace.get("state") or {}).get("nodeExecutionStatus") or {}
                    case_events[str(case.id)] = execution_trace.get("tool_events") or []
                    case_executed_agents[str(case.id)] = set(node_status.keys())
                # Built once and shared with the evaluators; a turn that produced no
                # trace records nothing, which is how a scope reports "not evaluated".
                grading_context = _build_grading_context(execution_trace)
                if route_or_action_requested:
                    case_routes[str(case.id)] = route_observations(grading_context)
                    case_actions[str(case.id)] = action_observations(grading_context)
                remember_turn(
                    case,
                    execution_trace,
                    merged_input,
                    raw_arguments,
                    waiting_for_human=waiting_for_human,
                    grading_context=grading_context,
                )
                # The prefix keeps judge rows off the execution's own ledger key; without
                # an execution id there is nothing to key on, so metering stays off
                state_execution_id = getattr(state, "execution_id", None)
                usage_ref = (
                    EvaluationUsageRef(
                        execution_id=f"eval:{state_execution_id}",
                        workflow_id=coerce_uuid(engine.workflow_id),
                        agent_id=coerce_uuid(workflow.agent_id),
                    )
                    if state_execution_id
                    else None
                )
                try:
                    metrics = await asyncio.wait_for(
                        self.evaluators.evaluate(
                            per_case_keys,
                            inputs=merged_input,
                            outputs=output,
                            reference_outputs=case.expected_output,
                            execution_trace=execution_trace,
                            grading_context=grading_context,
                            technique_configs=technique_configs,
                            # Evaluators resolve node/tool ids to display labels from
                            # the graph; without it comments degrade to "unknown node".
                            workflow=workflow,
                            usage_ref=usage_ref,
                        ),
                        timeout=EVALUATOR_TIMEOUT_SECONDS,
                    )
                finally:
                    await self._flush_judge_usage(usage_ref, provider_name_cache, metering_state)
                actual_output = (
                    truncated_output if isinstance(truncated_output, dict) else {"value": truncated_output}
                )
                # Graded on the real values; stored masked.
                value_map = _hidden_value_map(hidden_keys, execution_trace, merged_input)
                result = TestResultModel(
                    run_id=run.id,
                    case_id=case.id,
                    actual_output=mask_hidden_values(actual_output, value_map),
                    execution_trace=mask_hidden_values(execution_trace, value_map),
                    metrics=mask_hidden_values(metrics, value_map),
                    error=None,
                    status=ResultStatus.SCORED,
                )
                await self.result_repo.create(result)
                per_case_metrics.append(metrics)
                stored_turns[str(case.id)] = StoredResult(
                    case_id=case.id, status=ResultStatus.SCORED, metrics=metrics
                )
                status_counts[ResultStatus.SCORED] = (
                    status_counts.get(ResultStatus.SCORED, 0) + 1
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.exception("Error scoring test case %s: %s", case.id, exc)
                remember_unreadable(case)
                await record_case_error(
                    case,
                    f"Scoring failed: {exc}",
                    ResultStatus.SCORING_FAILED,
                    execution_trace,
                    merged_input,
                )
            return "waiting_for_human" if waiting_for_human else "completed"

        use_memory = bool((run_input_metadata or {}).get("use_memory"))
        conversations = _group_cases_into_conversations(cases)

        progress = {
            "conversations_done": 0,
            "conversations_total": len(conversations),
            "turns_done": 0,
            "turns_total": len(cases),
        }

        async def save_progress() -> None:
            run.progress = dict(progress)
            await self.run_repo.update(run)
            await self.run_repo.db.commit()

        async def publish_progress() -> None:
            """Show turn progress at once; the turns' results commit with their conversation."""
            try:
                await self.run_repo.publish_progress(run.id, dict(progress))
            except Exception:  # pylint: disable=broad-except
                logger.warning("Could not publish the progress of test run %s", run.id, exc_info=True)

        await save_progress()

        # A fresh thread per conversation per run isolates conversations from each
        # other and stops a run from reading a previous run's memory. Without memory
        # every case runs threadless, so the engine isolates each one.
        for conversation_cases in conversations:
            thread_id = str(uuid4()) if use_memory else None
            if thread_id:
                ConversationMemory.track_children(thread_id)
            carried: Dict[str, Any] = {}

            # A turn only reaches memory when its input carries a message field.
            # Single-turn cases need no memory, so any input shape is valid there.
            is_multi_turn = bool(thread_id) and len(conversation_cases) > 1

            try:
                for position, case in enumerate(conversation_cases):
                    if position:
                        await publish_progress()
                    _carry_forward(carried, case.input_data or {}, per_turn_keys)
                    # A turn with no message field cannot be written to memory, so every
                    # turn after it would replay without its context. An empty message is
                    # fine: the field exists and is persisted.
                    missing_message = is_multi_turn and "message" not in (case.input_data or {})
                    if missing_message:
                        await record_case_error(
                            case,
                            "Skipped: turn has no 'message' field, so it cannot join "
                            "the conversation's memory",
                            ResultStatus.SKIPPED,
                        )
                        turn_outcome = "failed"
                    else:
                        turn_outcome = await execute_single(case, thread_id, carried)
                    progress["turns_done"] += 1

                    if turn_outcome == "completed":
                        continue

                    # Only a shared thread creates a dependency between turns. Without
                    # memory an ordinary failure stops nothing. A HIL pause still stops
                    # its conversation because later turns do not contain the requested
                    # human answer.
                    if turn_outcome != "waiting_for_human" and not thread_id:
                        continue

                    skip_reason = (
                        "Skipped: an earlier turn is waiting for human input"
                        if turn_outcome == "waiting_for_human"
                        else "Skipped: an earlier turn was not persisted to memory"
                    )
                    for skipped in conversation_cases[position + 1:]:
                        await record_case_error(
                            skipped,
                            skip_reason,
                            ResultStatus.SKIPPED,
                        )
                        progress["turns_done"] += 1
                    break
            finally:
                # The thread is never reused, so its stored memory can go, even after a crash.
                if thread_id:
                    await _forget_thread(thread_id)

            progress["conversations_done"] += 1
            # Commit each finished conversation so a crash or timeout keeps earlier results.
            await save_progress()

        # Aggregate metrics. A metric can be scored, an evaluator error, or not
        # evaluated (no source). Only scored metrics count toward pass/fail; the
        # others are surfaced as coverage so a run with skipped checks never
        # reports a misleading 100%.
        summary: Dict[str, Any] = {}
        counts: Dict[str, int] = {}
        evaluated: Dict[str, int] = {}
        sums: Dict[str, float] = {}
        passes: Dict[str, int] = {}
        errors: Dict[str, int] = {}
        not_evaluated: Dict[str, int] = {}

        for metrics in per_case_metrics:
            for key, value in metrics.items():
                counts[key] = counts.get(key, 0) + 1
                if value.get("error"):
                    errors[key] = errors.get(key, 0) + 1
                    continue
                if value.get("not_evaluated"):
                    not_evaluated[key] = not_evaluated.get(key, 0) + 1
                    continue
                evaluated[key] = evaluated.get(key, 0) + 1
                if value.get("passed"):
                    passes[key] = passes.get(key, 0) + 1
                score = value.get("score")
                if isinstance(score, (int, float, bool)):
                    sums[key] = sums.get(key, 0.0) + float(score)

        for key, count in counts.items():
            scored = evaluated.get(key, 0)
            # No scored cases → the metric was not evaluated; leave scores null so
            # it does not read as 0% in health or pass-rate displays.
            avg_score = sums.get(key, 0.0) / scored if scored else None
            accuracy = passes.get(key, 0) / scored if scored else None
            summary[key] = {
                "avg_score": avg_score,
                "accuracy": accuracy,
                "cases": count,
                "evaluated": scored,
                "errors": errors.get(key, 0),
                "not_evaluated": not_evaluated.get(key, 0),
            }

        summary.update(
            await self._evaluate_rule_techniques(
                run=run,
                cases=cases,
                conversations=conversations,
                technique_configs=technique_configs,
                workflow=workflow,
                requested=rule_keys,
                case_events=case_events,
                case_executed_agents=case_executed_agents,
                case_routes=case_routes,
                case_actions=case_actions,
                case_turns=case_turns,
                case_value_maps=case_value_maps,
                provider_name_cache=provider_name_cache,
                metering_state=metering_state,
                started=started,
            )
        )
        conversation_counts = await self._conversation_counts(run, cases, stored_turns)
        if conversation_counts is not None:
            summary[CONVERSATIONS_KEY] = conversation_counts

        # Metrics above cover scored cases only. A case can run yet fail scoring, so
        # "executed" and "scored" are counted separately rather than merged.
        scored = status_counts.get(ResultStatus.SCORED, 0)
        scoring_failed = status_counts.get(ResultStatus.SCORING_FAILED, 0)
        summary[RUN_TOTALS_KEY] = {
            "cases": len(cases),
            "executed": scored + scoring_failed,
            "scored": scored,
            "scoring_failed": scoring_failed,
            "execution_failed": status_counts.get(ResultStatus.EXECUTION_FAILED, 0),
            "skipped": status_counts.get(ResultStatus.SKIPPED, 0),
        }

        run.status = "completed"
        run.summary_metrics = summary
        await self.run_repo.update(run)

    async def _evaluate_rule_techniques(
        self,
        *,
        run: TestRunModel,
        cases: List[TestCaseInDB],
        conversations: List[List[TestCaseInDB]],
        technique_configs: Dict[str, Dict[str, Any]] | None,
        workflow: WorkflowInDB,
        requested: List[str],
        case_events: Dict[str, List[Dict[str, Any]]],
        case_executed_agents: Dict[str, set],
        case_routes: Dict[str, List[Dict[str, Any]]],
        case_actions: Dict[str, List[Dict[str, Any]]],
        case_turns: Dict[str, TurnRecord] | None = None,
        case_value_maps: Dict[str, Dict[str, str]] | None = None,
        provider_name_cache: Dict[str, Tuple[str, str]] | None = None,
        metering_state: Dict[str, Any] | None = None,
        started: float | None = None,
    ) -> Dict[str, Any]:
        """Grade each requested rule-based technique across its scopes, persist the
        per-rule results, and return their summaries.

        Every technique is bounded and isolated: a bug or a stuck DB call in one
        must not leave the whole run stuck in "running", nor drop the others.
        """
        def seconds_left() -> float:
            return RUN_TIME_LIMIT_SECONDS - (time.monotonic() - started if started is not None else 0.0)

        graders: Dict[str, Callable[[], Any]] = {
            TOOL_USED_TECHNIQUE: lambda: self._evaluate_tool_usage(
                run=run,
                cases=cases,
                conversations=conversations,
                technique_configs=technique_configs,
                workflow=workflow,
                case_events=case_events,
                case_executed_agents=case_executed_agents,
            ),
            ROUTE_TAKEN_TECHNIQUE: lambda: self._evaluate_route_or_action(
                technique=ROUTE_TAKEN_TECHNIQUE,
                run=run,
                cases=cases,
                conversations=conversations,
                technique_configs=technique_configs,
                workflow=workflow,
                observations_by_turn=case_routes,
            ),
            ACTION_TAKEN_TECHNIQUE: lambda: self._evaluate_route_or_action(
                technique=ACTION_TAKEN_TECHNIQUE,
                run=run,
                cases=cases,
                conversations=conversations,
                technique_configs=technique_configs,
                workflow=workflow,
                observations_by_turn=case_actions,
            ),
        }

        def grade_checks(judge_budget: float) -> Any:
            return self._evaluate_checks(
                run=run,
                conversations=conversations,
                cases=cases,
                technique_configs=technique_configs,
                workflow=workflow,
                case_turns=case_turns or {},
                case_value_maps=case_value_maps or {},
                provider_name_cache=provider_name_cache if provider_name_cache is not None else {},
                metering_state=metering_state if metering_state is not None else {"timed_out": False},
                judge_budget=judge_budget,
            )

        summaries: Dict[str, Any] = {}
        for technique in RULE_ROW_TECHNIQUES:
            if technique not in requested:
                continue
            label = _RULE_TECHNIQUE_LABELS[technique]
            try:
                if technique == CHECKS_TECHNIQUE:
                    # Measured now, so the time the techniques before them took is left out.
                    judge_budget = _checks_judge_budget(
                        technique_configs, len(cases), len(conversations), seconds_left()
                    )
                    # The checks keep their usual margin over however long their AI grading may take.
                    timeout = judge_budget + CHECKS_EVALUATION_TIMEOUT_SECONDS - CHECKS_JUDGE_BUDGET_SECONDS
                    grading = grade_checks(judge_budget)
                else:
                    timeout, grading = RULE_EVALUATION_TIMEOUT_SECONDS, graders[technique]()
                # Never past the run's limit either, so the run still stores its results.
                timeout = max(0.0, min(timeout, seconds_left() - RUN_FINISH_SECONDS))
                summary = await asyncio.wait_for(grading, timeout=timeout)
                if summary is not None:
                    summaries[technique] = summary
            except Exception as exc:  # pylint: disable=broad-except
                logger.exception("%s evaluation failed for run %s: %s", label, run.id, exc)
                summaries[technique] = {
                    "avg_score": None, "accuracy": None, "cases": 0,
                    "error": f"{label} evaluation failed or timed out.",
                }
        return summaries

    async def _evaluate_tool_usage(
        self,
        *,
        run: TestRunModel,
        cases: List[TestCaseInDB],
        conversations: List[List[TestCaseInDB]],
        technique_configs: Dict[str, Dict[str, Any]] | None,
        workflow: WorkflowInDB,
        case_events: Dict[str, List[Dict[str, Any]]],
        case_executed_agents: Dict[str, set],
    ) -> Dict[str, Any] | None:
        """Grade tool-usage rules per scope, persist one result per rule/scope unit,
        and return a summary computed from those results (the canonical source)."""
        from app.services.tool_usage_rules import (
            describe_tool_rule,
            parse_tool_usage_config,
            plan_tool_rule_results,
            summarize_planned_results,
        )

        config = (technique_configs or {}).get(TOOL_USED_TECHNIQUE)
        if not config:
            return None

        # Resolve any legacy display names to graph ids via the full (nested/MCP) catalogue.
        agents = await self._full_agent_catalog(workflow.id)
        resolve_tool_id, resolve_agent_id, agent_ids, all_tool_ids = resolvers_from_agents(agents)
        try:
            parsed = parse_tool_usage_config(
                config,
                resolve_tool_id=resolve_tool_id,
                resolve_agent_id=resolve_agent_id,
                all_tool_ids=all_tool_ids,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("Invalid tool_used config for run %s: %s", run.id, exc)
            return _invalid_rule_config_summary(exc)

        if not parsed.rules:
            return None

        # Only real agents count as "executed"; a required-tool rule then becomes
        # not_evaluated (rather than failing) when no agent actually ran.
        if agent_ids is not None:
            case_executed_agents = {
                case_id: (executed & agent_ids)
                for case_id, executed in case_executed_agents.items()
            }

        # Human-readable snapshot captured at run time, so results stay legible even
        # if a tool or agent is later renamed. Labels come from the resolved catalogue.
        agent_labels = {agent["id"]: agent["label"] for agent in agents}
        tool_labels = {
            tool["id"]: tool["label"] for agent in agents for tool in agent["tools"]
        }
        all_events = [event for events in case_events.values() for event in events]
        label_of = _tool_usage_labeler({**agent_labels, **tool_labels}, all_events)

        planned = plan_tool_rule_results(
            parsed.rules,
            _turn_descriptors(cases),
            _conversation_groups(conversations),
            case_events,
            case_executed_agents,
            label_of,
        )

        rule_by_id = {rule.id: rule for rule in parsed.rules}
        turn_positions = _turn_positions(conversations)
        rule_snapshot_by_id = {
            rule.id: self._rule_snapshot(
                rule,
                index,
                agent_labels,
                tool_labels,
                describe_tool_rule,
                turn_positions.get(rule.target_source_conversation_id),
            )
            for index, rule in enumerate(parsed.rules)
        }

        def extra_details(entry: Dict[str, Any]) -> Dict[str, Any]:
            rule = rule_by_id[entry["rule_id"]]
            return {
                "rule": rule.model_dump(mode="json"),
                **rule_snapshot_by_id[entry["rule_id"]],
                # Label every tool the result mentions (including forbidden/outside
                # tools) so the UI never has to fall back to a raw id.
                "tools": self._entry_tool_labels(entry["result"], rule.tool_ids, tool_labels),
            }

        await self._persist_rule_results(
            run=run,
            technique=TOOL_USED_TECHNIQUE,
            planned=planned,
            cases=cases,
            conversations=conversations,
            extra_details=extra_details,
        )
        return summarize_planned_results(planned)

    async def _evaluate_route_or_action(
        self,
        *,
        technique: str,
        run: TestRunModel,
        cases: List[TestCaseInDB],
        conversations: List[List[TestCaseInDB]],
        technique_configs: Dict[str, Dict[str, Any]] | None,
        workflow: WorkflowInDB,
        observations_by_turn: Dict[str, List[Dict[str, Any]]],
    ) -> Dict[str, Any] | None:
        """Grade route/action rules per scope, persist one result per rule/scope unit,
        and return a summary computed from those results (the canonical source)."""
        from app.services.rule_scopes import summarize_planned_results
        from app.services.route_action_rules import (
            describe_action_rule,
            describe_route_rule,
            parse_action_config,
            parse_route_config,
            plan_action_results,
            plan_route_results,
        )
        from app.services.tool_catalog import resolve_branch_labels, resolve_node_labels

        config = (technique_configs or {}).get(technique)
        if not config:
            return None

        is_route = technique == ROUTE_TAKEN_TECHNIQUE
        parse = parse_route_config if is_route else parse_action_config
        plan = plan_route_results if is_route else plan_action_results
        describe = describe_route_rule if is_route else describe_action_rule
        try:
            rules = parse(config).rules
        except ValueError as exc:
            logger.exception("Invalid %s config for run %s: %s", technique, run.id, exc)
            return _invalid_rule_config_summary(exc)

        if not rules:
            return None

        # Labels are snapshotted per result, so a later node rename never rewrites
        # what a past run reported.
        node_labels = resolve_node_labels(workflow) if workflow is not None else {}
        if is_route and workflow is not None:
            # Switch case labels, so results name a branch rather than its case id.
            branch_labels = resolve_branch_labels(workflow)
            plan = partial(plan, branch_labels=branch_labels)
            describe = partial(describe, branch_labels=branch_labels)
        planned = plan(
            rules,
            _turn_descriptors(cases),
            _conversation_groups(conversations),
            observations_by_turn,
            node_labels,
        )

        rule_by_id = {rule.id: rule for rule in rules}
        turn_positions = _turn_positions(conversations)

        def extra_details(entry: Dict[str, Any]) -> Dict[str, Any]:
            rule = rule_by_id[entry["rule_id"]]
            return {
                "rule": rule.model_dump(mode="json"),
                "rule_summary": describe(
                    rule,
                    node_labels,
                    turn_positions=turn_positions.get(rule.target_source_conversation_id),
                ),
            }

        await self._persist_rule_results(
            run=run,
            technique=technique,
            planned=planned,
            cases=cases,
            conversations=conversations,
            extra_details=extra_details,
        )
        return summarize_planned_results(planned)

    async def _evaluate_checks(
        self,
        *,
        run: TestRunModel,
        cases: List[TestCaseInDB],
        conversations: List[List[TestCaseInDB]],
        technique_configs: Dict[str, Dict[str, Any]] | None,
        workflow: WorkflowInDB,
        case_turns: Dict[str, TurnRecord],
        case_value_maps: Dict[str, Dict[str, str]],
        provider_name_cache: Dict[str, Tuple[str, str]],
        metering_state: Dict[str, Any],
        judge_budget: float = CHECKS_JUDGE_BUDGET_SECONDS,
    ) -> Dict[str, Any] | None:
        """Grade the Should / Should not checks over every conversation and store one row each."""
        from app.services.rule_scopes import summarize_planned_results

        config = (technique_configs or {}).get(CHECKS_TECHNIQUE)
        if not config:
            return None
        try:
            parsed = parse_checks_config(config)
        except ValueError as exc:
            logger.exception("Invalid checks config for run %s: %s", run.id, exc)
            return _invalid_rule_config_summary(exc)
        if not parsed.checks:
            return None

        # Names resolve against the version that ran, so a copied workflow still matches.
        try:
            catalog = await self._walk_workflow_catalog(workflow.id)
        except Exception:  # pylint: disable=broad-except
            logger.warning("Could not load the catalog of workflow %s for checks", workflow.id, exc_info=True)
            catalog = None
        targets = {check.id: resolve_targets(check, catalog) for check in parsed.checks}

        groups: List[List[TurnRecord]] = []
        for group in conversations:
            records = []
            for position, case in enumerate(group):
                record = case_turns.get(str(case.id)) or TurnRecord(
                    case_id=str(case.id),
                    conversation_key=str(case.source_conversation_id or case.id),
                    turn_index=case.turn_index,
                    position=position,
                    message=_normalize_text((case.input_data or {}).get("message")),
                    ran=False,
                    skip_reason=skip_reason(records),
                )
                record.position = position
                records.append(record)
            groups.append(records)

        requests = judge_requests(parsed.checks, groups, targets)
        verdicts = (
            await self._judge_checks(
                requests,
                parsed.llm_provider_id,
                run=run,
                workflow=workflow,
                provider_name_cache=provider_name_cache,
                metering_state=metering_state,
                budget_seconds=judge_budget,
            )
            if requests
            else {}
        )
        planned = grade_checks(parsed.checks, groups, targets, verdicts)
        summary = summarize_planned_results(planned)
        by_conversation = list(conversation_verdicts(planned, groups).values())

        # A row can quote a hidden value, seen in a turn or typed into the check, so its texts are
        # masked with every hidden value of the run. Statuses and fields the grading reads stay as they are.
        value_map: Dict[str, str] = {}
        for case_map in case_value_maps.values():
            value_map.update(case_map)

        def masked(values: Dict[str, Any], fields: Tuple[str, ...]) -> Dict[str, Any]:
            if not value_map:
                return values
            return {
                key: mask_hidden_values(value, value_map) if key in fields else value
                for key, value in values.items()
            }

        for entry in planned:
            entry["result"] = masked(entry["result"], _CHECK_RESULT_TEXTS)

        check_by_id = {check.id: check for check in parsed.checks}

        def check_details(entry: Dict[str, Any]) -> Dict[str, Any]:
            check = check_by_id[entry["rule_id"]]
            rule = masked(check.model_dump(mode="json"), _CHECK_RULE_TEXTS)
            # Each other tool's values and result text too.
            rule["tools"] = [masked(ref, _TOOL_REF_TEXTS) for ref in rule.get("tools") or []]
            return {
                "rule": rule,
                "rule_summary": mask_hidden_values(describe_check(check), value_map) if value_map else describe_check(check),
            }

        await self._persist_rule_results(
            run=run,
            technique=CHECKS_TECHNIQUE,
            planned=planned,
            cases=cases,
            conversations=conversations,
            extra_details=check_details,
        )

        passed = by_conversation.count("passed")
        failed = by_conversation.count("failed")
        summary["conversations"] = {
            "total": len(by_conversation),
            "passed": passed,
            "failed": failed,
            "not_evaluated": by_conversation.count("not_evaluated"),
        }
        # Checks report on conversations, so their pass rate is the conversations'.
        summary["accuracy"] = summary["avg_score"] = passed / (passed + failed) if passed + failed else None
        return summary

    async def _judge_checks(
        self,
        requests: List[JudgeRequest],
        provider_id: str | None,
        *,
        run: TestRunModel,
        workflow: WorkflowInDB,
        provider_name_cache: Dict[str, Tuple[str, str]],
        metering_state: Dict[str, Any],
        budget_seconds: float = CHECKS_JUDGE_BUDGET_SECONDS,
    ) -> Dict[Any, JudgeVerdict]:
        """Grade the checks that need a score: by AI, one model per grader and metered, or as NLI and Provenance did."""
        models: Dict[Any, Any] = {}
        unreachable = JudgeVerdict(error=True, reason="The AI grader could not be reached.")
        for grader in {request.check.llm_provider_id or provider_id for request in requests if request.check.ai_graded}:
            try:
                models[grader] = await injector.get(LLMProvider).get_model(grader)
            except Exception:  # pylint: disable=broad-except
                logger.warning("Could not load the judge model %s for the checks of run %s", grader, run.id, exc_info=True)

        usage_ref = EvaluationUsageRef(
            execution_id=f"eval-checks:{run.id}",
            workflow_id=coerce_uuid(workflow.id),
            agent_id=coerce_uuid(workflow.agent_id),
        )
        call_indexes = iter(range(len(requests)))

        async def judge(request: JudgeRequest) -> JudgeVerdict:
            if not request.check.ai_graded:
                return await self._grade_locally(request)
            # A check can name its own grader; the evaluation's grades the rest.
            grader = request.check.llm_provider_id or provider_id
            if grader not in models:
                return unreachable
            system_prompt, user_content = judge_prompt(request)
            score, reason = await asyncio.wait_for(
                self.evaluators._invoke_json_judge(
                    system_prompt=system_prompt,
                    user_content=user_content,
                    provider_id=grader,
                    usage_ref=usage_ref,
                    purpose="checks_judge",
                    call_index=next(call_indexes),
                    model=models[grader],
                ),
                timeout=CHECK_JUDGE_TIMEOUT_SECONDS,
            )
            if score is None:
                return JudgeVerdict(error=True, reason=reason or "The AI grader did not give a usable score.")
            return JudgeVerdict(score=score, reason=reason)

        try:
            return await run_judge(requests, judge, budget_seconds=budget_seconds)
        finally:
            await self._flush_judge_usage(usage_ref, provider_name_cache, metering_state)

    async def _grade_locally(self, request: JudgeRequest) -> JudgeVerdict:
        """A reply against its source as NLI or Provenance's embeddings graded it, with their own rules."""
        check, turn = request.check, request.turns[0]
        name = grader_name(check)
        config: Dict[str, Any]
        try:
            if check.grader == "nli":
                config = {"min_entail_score": check.passes_at, "fail_on_contradiction": check.fail_on_contradiction}
                if check.nli_model:
                    config["nli_model_name"] = check.nli_model
                result = await self.evaluators.nli_result(turn.reply, material_text(check, turn), config)
            else:
                config = {"min_score": check.passes_at, **{f"embedding_{key}": value for key, value in check.embedding.items()}}
                result = await self.evaluators.similarity_result(turn.reply, material_text(check, turn), config)
        except Exception:  # pylint: disable=broad-except
            logger.warning("%s could not grade check %s", name, check.id, exc_info=True)
            return JudgeVerdict(error=True, reason=f"{name} could not grade this reply.")
        reason = _normalize_text(result.get("comment")) or None
        if result.get("not_evaluated"):
            return JudgeVerdict(skipped=reason or f"{name} could not grade this reply.")
        if result.get("error"):
            return JudgeVerdict(error=True, reason=reason or f"{name} could not grade this reply.")
        held = bool(result.get("passed"))
        # A Should not holds when the reply does not stick to its source.
        return JudgeVerdict(score=result.get("score"), reason=reason, passed=held if check.expect == "should" else not held)

    async def _persist_rule_results(
        self,
        *,
        run: TestRunModel,
        technique: str,
        planned: List[Dict[str, Any]],
        cases: List[TestCaseInDB],
        conversations: List[List[TestCaseInDB]],
        extra_details: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> None:
        """Store one row per rule check, each carrying what it graded and why."""
        # Turn index per case so a per-turn result can name the turn it graded.
        turn_index_by_case = {str(case.id): case.turn_index for case in cases}
        # Labels use the turn's position in its conversation, as the dataset page does.
        position_by_case = {
            str(case.id): position for group in conversations for position, case in enumerate(group)
        }
        turn_count_by_conv, conv_number_by_id = self._conversation_index(conversations)

        rows = [
            TestToolRuleResultModel(
                run_id=run.id,
                technique=technique,
                rule_id=entry["rule_id"],
                scope=entry["scope"],
                case_id=entry["case_id"],
                source_conversation_id=entry["source_conversation_id"],
                status=entry["result"]["status"],
                score=self._rule_score(entry["result"]["status"]),
                details={
                    **entry["result"],
                    "turn_index": turn_index_by_case.get(entry["case_id"]),
                    "target": self._target_snapshot(
                        entry, position_by_case, turn_count_by_conv, conv_number_by_id
                    ),
                    **extra_details(entry),
                },
            )
            for entry in planned
        ]
        await self.tool_rule_result_repo.create_many(rows)

    @staticmethod
    def _rule_snapshot(
        rule, index, agent_labels, tool_labels, describe_tool_rule, turn_positions=None
    ) -> Dict[str, Any]:
        """Readable, rename-proof snapshot of a rule stored with every result.

        Tool labels are attached per-result by ``_entry_tool_labels`` (which also
        covers forbidden/outside tools), so they are not duplicated here.
        """
        agent = (
            {"id": rule.agent_id, "label": agent_labels.get(rule.agent_id, "Unknown agent")}
            if rule.agent_id
            else {"id": None, "label": "Any agent"}
        )
        return {
            "rule_number": index + 1,
            "rule_summary": describe_tool_rule(rule, agent_labels, tool_labels, turn_positions),
            "agent": agent,
        }

    @staticmethod
    def _entry_tool_labels(result: Dict[str, Any], target_ids: List[str], tool_labels: Dict[str, str]) -> Dict[str, Any]:
        """{tool_id: {label}} for every tool this result references, target or not."""
        ids = set(target_ids)
        for key in ("observed_tools", "missing_tools", "failed_tools", "forbidden_tools"):
            ids.update(result.get(key) or [])
        ids.update((result.get("call_counts") or {}).keys())
        return {
            tool_id: {"label": _display_name(tool_id, tool_labels, fallback="unknown tool")}
            for tool_id in ids
        }

    @staticmethod
    def _conversation_index(conversations: List[List[TestCaseInDB]]):
        """(turn_count_by_conversation_id, conversation_number_by_id) for labelling."""
        turn_count_by_conv: Dict[str, int] = {}
        conv_number_by_id: Dict[str, int] = {}
        for index, group in enumerate(conversations):
            first = group[0] if group else None
            conv_id = str(first.source_conversation_id) if first and first.source_conversation_id else None
            if conv_id:
                turn_count_by_conv[conv_id] = len(group)
                conv_number_by_id[conv_id] = index + 1
        return turn_count_by_conv, conv_number_by_id

    @staticmethod
    def _target_snapshot(entry, position_by_case, turn_count_by_conv, conv_number_by_id) -> Dict[str, Any]:
        """What this result graded: a whole conversation, or a single turn."""
        if entry["scope"] in ("conversation", "every_conversation"):
            conv_id = entry.get("source_conversation_id")
            number = conv_number_by_id.get(conv_id)
            return {
                "type": "conversation",
                "label": f"Conversation {number}" if number else "Conversation",
                "turn_count": turn_count_by_conv.get(conv_id, 1),
            }
        position = position_by_case.get(entry["case_id"])
        return {
            "type": "turn",
            "label": f"Turn {position + 1}" if position is not None else "Turn",
        }

    @staticmethod
    def _rule_score(status: str) -> Optional[float]:
        if status == "passed":
            return 1.0
        if status == "failed":
            return 0.0
        return None

    async def _runs_with_workflow_labels(self, rows: List[Any]) -> List[TestRun]:
        """Attach the executed workflow's name/version to each run for display."""
        runs = [TestRun.model_validate(r, from_attributes=True) for r in rows]
        ids = list({run.workflow_id for run in runs if run.workflow_id})
        workflows = await self.workflow_service.get_minimal_by_ids(ids)
        by_id = {workflow.id: workflow for workflow in workflows}
        for run in runs:
            workflow = by_id.get(run.workflow_id)
            if workflow:
                run.workflow_name = workflow.name
                run.workflow_version = workflow.version
        return runs

    async def get_runs_by_ids(self, ids: List[str]) -> List[TestRun]:
        rows = await self.run_repo.get_by_ids(ids)
        return await self._runs_with_workflow_labels(rows)

    async def get_run(self, run_id: UUID) -> TestRun:
        run = await self.run_repo.get_by_id(run_id)
        if not run:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        return (await self._runs_with_workflow_labels([run]))[0]

    async def list_runs_for_suite(self, suite_id: UUID) -> List[TestRun]:
        rows = await self.run_repo.get_all_for_suite(suite_id)
        return await self._runs_with_workflow_labels(rows)

    async def list_results_for_run(self, run_id: UUID) -> List[TestResultInDB]:
        rows = await self.result_repo.get_all_for_run(run_id)
        return [TestResultInDB.model_validate(r, from_attributes=True) for r in rows]

    async def list_tool_rule_results_for_run(
        self, run_id: UUID
    ) -> List[TestToolRuleResult]:
        rows = await self.tool_rule_result_repo.get_all_for_run(run_id)
        return [TestToolRuleResult.model_validate(r, from_attributes=True) for r in rows]

    async def _conversation_counts(
        self, run: TestRunModel, cases: List[TestCaseInDB], stored: Dict[str, StoredResult]
    ) -> Optional[Dict[str, int]]:
        """How many conversations passed, failed or were not evaluated, kept so lists need no results."""
        try:
            rules = await self.tool_rule_result_repo.get_all_for_run(run.id)
            ran = [case for case in cases if str(case.id) in stored]
            return build_run_outcome(ran, list(stored.values()), rules, _graded_by_methods(run)).counts()
        except Exception:  # pylint: disable=broad-except
            logger.warning("Could not count the conversations of run %s", run.id, exc_info=True)
            return None

    async def get_run_conversations(self, run_id: UUID) -> RunConversations:
        run = await self.run_repo.get_by_id(run_id)
        if not run:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        results = await self.result_repo.get_outcomes_for_run(run_id)
        rules = await self.tool_rule_result_repo.get_all_for_run(run_id)
        # Turns removed from the dataset since the run still show with what they did.
        case_ids = {result.case_id for result in results} | {rule.case_id for rule in rules if rule.case_id}
        cases = await self.case_repo.get_cases_by_ids(run.suite_id, list(case_ids), include_deleted=True)
        outcome = build_run_outcome(cases, results, rules, _graded_by_methods(run))

        def rule_out(rule: Any) -> TestToolRuleResult:
            return TestToolRuleResult.model_validate(rule, from_attributes=True)

        def turn_out(turn: Any) -> RunTurnResult:
            result = turn.result
            return RunTurnResult(
                case_id=turn.case.id,
                number=turn.number,
                message=message_of(turn.case, result.trace_input if result is not None else None),
                expected=as_text(turn.case.expected_output),
                reply=reply_of(result.actual_output) if result is not None else None,
                verdict=turn.verdict,
                reason=turn_reason(turn),
                status=result.status if result is not None else None,
                metrics=(result.metrics or {}) if result is not None else {},
                rules=[rule_out(rule) for rule in turn.rules],
                has_trace=bool(result is not None and result.has_trace and result.status != ResultStatus.SKIPPED),
                in_dataset=not turn.case.is_deleted,
            )

        return RunConversations(
            run_id=run.id,
            counts=ConversationCounts(**outcome.counts()),
            conversations=[
                RunConversationResult(
                    key=conversation.key,
                    verdict=conversation.verdict,
                    turns=[turn_out(turn) for turn in conversation.turns],
                    rules=[rule_out(rule) for rule in conversation.rules],
                )
                for conversation in outcome.conversations
            ],
            other_rules=[rule_out(rule) for rule in outcome.unplaced],
            # Rule rows are written when the run ends, so until it completes its verdicts can change.
            rules_pending=run.status != "completed" and any(t in RULE_ROW_TECHNIQUES for t in run.techniques or []),
        )

    async def get_run_turn_trace(self, run_id: UUID, case_id: UUID) -> RunTurnTrace:
        if not await self.run_repo.get_by_id(run_id):
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        trace = await self.result_repo.get_trace(run_id, case_id)
        return RunTurnTrace(execution_trace=trace if isinstance(trace, dict) else None)

    # ---- Evaluations -------------------------------------------------------

    async def _effective_workflow_id(self, workflow_id: Any, suite_id: Any) -> Any:
        """The workflow a run will actually use: the evaluation's own, or the
        dataset's default when the evaluation defines none — the same rule the run
        loop applies, so canonicalization validates against the real workflow."""
        if workflow_id:
            return workflow_id
        if not suite_id:
            return None
        suite = await self.suite_repo.get_by_id(suite_id)
        return suite.workflow_id if suite else None

    async def _prepare_technique_configs(
        self, workflow_id: Any, technique_configs: Dict[str, Any] | None
    ) -> Dict[str, Any] | None:
        """Validate and canonicalize rule configs before they are stored, so a
        config the run loop could not grade is refused at the API boundary."""
        self._validate_route_action_configs(technique_configs)
        self._validate_checks_config(technique_configs)
        return await self._canonicalize_tool_used_configs(workflow_id, technique_configs)

    @staticmethod
    def _validate_checks_config(technique_configs: Dict[str, Any] | None) -> None:
        """Reject checks the run could not grade, such as one missing its turn or its text."""
        config = (technique_configs or {}).get(CHECKS_TECHNIQUE)
        if not config:
            return
        try:
            parse_checks_config(config)
        except ValueError as exc:
            logger.warning("Invalid checks config: %s", exc)
            raise AppException(
                error_key=ErrorKey.RULE_CONFIG_INVALID,
                status_code=400,
                error_detail="Some checks are not complete. Check what each one looks for and its turn.",
            ) from exc

    @staticmethod
    def _require_techniques(
        techniques: Optional[List[str]], technique_configs: Optional[Dict[str, Any]]
    ) -> None:
        """An empty list would silently run the default methods, and checks without a check grade nothing."""
        if techniques is None:
            return
        has_checks = bool(((technique_configs or {}).get(CHECKS_TECHNIQUE) or {}).get("checks"))
        if not any(technique != CHECKS_TECHNIQUE or has_checks for technique in techniques):
            raise AppException(
                error_key=ErrorKey.EVALUATION_TECHNIQUES_REQUIRED,
                status_code=400,
                error_detail="Add at least one check or method to the evaluation.",
            )

    @staticmethod
    def _validate_route_action_configs(technique_configs: Dict[str, Any] | None) -> None:
        """Reject a route/action config whose rules are not valid (an unknown scope,
        a specific-turn rule with no target, a rule with nothing to assert)."""
        from app.services.route_action_rules import parse_action_config, parse_route_config

        parsers = {
            ROUTE_TAKEN_TECHNIQUE: parse_route_config,
            ACTION_TAKEN_TECHNIQUE: parse_action_config,
        }
        for technique, parse in parsers.items():
            config = (technique_configs or {}).get(technique)
            if not config:
                continue
            try:
                parse(config)
            except ValueError as exc:
                # Raw pydantic text stays in the logs; the client gets a fixed sentence.
                logger.warning("Invalid %s config: %s", technique, exc)
                raise AppException(
                    error_key=ErrorKey.RULE_CONFIG_INVALID,
                    status_code=400,
                    error_detail=(
                        f"{_RULE_TECHNIQUE_LABELS[technique]} rules are not valid. "
                        "Check each rule's settings and selected turns."
                    ),
                ) from exc

    async def _canonicalize_tool_used_configs(
        self, workflow_id: Any, technique_configs: Dict[str, Any] | None
    ) -> Dict[str, Any] | None:
        """Resolve legacy tool/agent names in a tool_used config to canonical ids
        before it is stored, so names are never persisted as if they were ids."""
        if not technique_configs or TOOL_USED_TECHNIQUE not in technique_configs or not workflow_id:
            return technique_configs
        from app.services.tool_usage_rules import canonicalize_tool_usage_config

        agents = await self._full_agent_catalog(workflow_id)
        resolve_tool_id, resolve_agent_id, _, all_tool_ids = resolvers_from_agents(agents)
        try:
            canonical = canonicalize_tool_usage_config(
                technique_configs[TOOL_USED_TECHNIQUE],
                resolve_tool_id=resolve_tool_id,
                resolve_agent_id=resolve_agent_id,
                all_tool_ids=all_tool_ids,
            )
        except ValueError as exc:
            # Raw pydantic text stays in the logs; the client gets a fixed sentence.
            logger.warning("Tool usage config could not be canonicalized: %s", exc)
            raise AppException(
                error_key=ErrorKey.TOOL_USAGE_CONFIG_INVALID,
                status_code=400,
                error_detail=(
                    "Tool usage rules do not match this workflow. "
                    "Check each rule's agent and tools."
                ),
            ) from exc
        return {**technique_configs, TOOL_USED_TECHNIQUE: canonical}

    async def create_evaluation(self, data: TestEvaluationCreate) -> TestEvaluationInDB:
        self._require_techniques(data.techniques, data.technique_configs)
        payload = data.model_dump()
        payload["run_ids"] = []
        payload["category"] = await self._known_category(payload.get("category"))
        workflow_id = await self._effective_workflow_id(
            payload.get("workflow_id"), payload.get("suite_id")
        )
        payload["technique_configs"] = await self._prepare_technique_configs(
            workflow_id, payload.get("technique_configs")
        )
        orm = TestEvaluationModel(**payload)
        created = await self.evaluation_repo.create(orm)
        return TestEvaluationInDB.model_validate(created, from_attributes=True)

    async def list_evaluations(self) -> List[TestEvaluationInDB]:
        rows = await self.evaluation_repo.get_all()
        return [TestEvaluationInDB.model_validate(r, from_attributes=True) for r in rows]

    async def get_evaluation(self, evaluation_id: UUID) -> TestEvaluation:
        row = await self.evaluation_repo.get_by_id(evaluation_id)
        if not row:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        return TestEvaluation.model_validate(row, from_attributes=True)

    async def update_evaluation(
        self, evaluation_id: UUID, data: TestEvaluationUpdate
    ) -> TestEvaluationInDB:
        row = await self.evaluation_repo.get_by_id(evaluation_id)
        if not row:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        updates = data.model_dump(exclude_none=True)
        if "category" in updates:
            # "" clears it, since a null is left out of the update.
            updates["category"] = await self._known_category(updates["category"]) or None
        techniques = updates.get("techniques", row.techniques)
        # An older evaluation saved with no methods keeps running the defaults when only its configs change.
        if "techniques" in updates or ("technique_configs" in updates and techniques):
            self._require_techniques(techniques, updates.get("technique_configs", row.technique_configs))
        if "technique_configs" in updates:
            # Resolve against the evaluation's *new* dataset/workflow when either is
            # being changed, so validation never uses the old dataset's workflow.
            suite_id = updates.get("suite_id") or row.suite_id
            workflow_id = await self._effective_workflow_id(
                updates.get("workflow_id") or row.workflow_id, suite_id
            )
            updates["technique_configs"] = await self._prepare_technique_configs(
                workflow_id, updates["technique_configs"]
            )
        for field, value in updates.items():
            setattr(row, field, value)
        updated = await self.evaluation_repo.update(row)
        return TestEvaluationInDB.model_validate(updated, from_attributes=True)

    async def _checks_for_older_methods(
        self, row: TestEvaluationModel, catalogs: Dict[str, Any]
    ) -> Optional[Tuple[List[str], Dict[str, Any]]]:
        """The evaluation's older methods as checks, or None when it has none or they cannot be read."""
        if not needs_conversion(row.techniques):
            return None
        workflow_id = await self._effective_workflow_id(row.workflow_id, row.suite_id)
        key = str(workflow_id or "")
        if key not in catalogs:
            catalogs[key] = None
            if workflow_id:
                try:
                    catalogs[key] = await self._walk_workflow_catalog(workflow_id)
                except Exception:  # pylint: disable=broad-except
                    logger.warning("Could not load the catalog of workflow %s", workflow_id, exc_info=True)
        try:
            techniques, configs, _ = converted_evaluation(row.techniques, row.technique_configs, catalogs[key])
        except Exception:  # pylint: disable=broad-except
            logger.warning("Could not read the older methods of evaluation %s as checks", row.id, exc_info=True)
            return None
        return techniques, configs

    async def preview_checks(self, data: ChecksPreviewRequest) -> ChecksPreviewResult:
        """Each evaluation's older methods as checks, not saved; saving it in the editor keeps them."""
        catalogs: Dict[str, Any] = {}
        previews: List[TestEvaluation] = []
        for evaluation_id in dict.fromkeys(data.evaluation_ids):
            row = await self.evaluation_repo.get_by_id(evaluation_id)
            converted = await self._checks_for_older_methods(row, catalogs) if row else None
            if converted:
                evaluation = TestEvaluation.model_validate(row, from_attributes=True)
                previews.append(
                    evaluation.model_copy(update={"techniques": converted[0], "technique_configs": converted[1]})
                )
        return ChecksPreviewResult(evaluations=previews)

    async def append_run_to_evaluation(
        self, evaluation_id: UUID, run_id: str
    ) -> TestEvaluationInDB:
        row = await self.evaluation_repo.get_by_id(evaluation_id)
        if not row:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        current: List[str] = list(row.run_ids or [])
        if run_id not in current:
            current.insert(0, run_id)
        row.run_ids = current
        updated = await self.evaluation_repo.update(row)
        return TestEvaluationInDB.model_validate(updated, from_attributes=True)

    async def delete_evaluation(self, evaluation_id: UUID) -> None:
        row = await self.evaluation_repo.get_by_id(evaluation_id)
        if not row:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        await self.run_repo.soft_delete_all_by_ids(list(row.run_ids or []))
        await self.evaluation_repo.soft_delete(row)

    async def start_workflow_evaluations(
        self,
        workflow_id: UUID,
        dispatch: Callable[
            [TestRunInDB, Optional[Dict[str, Any]], Optional[Dict[str, Any]]], None
        ],
        target_workflow_id: Optional[UUID] = None,
        category: Optional[str] = None,
    ) -> List[StartedEvaluationRun]:
        """Queue and dispatch a run for every evaluation targeting this workflow.

        An evaluation targets the workflow either directly (``workflow_id``) or
        through its dataset's default workflow. Each evaluation is created and
        dispatched independently: one failure is reported as ``failed_to_start``
        and does not prevent the rest from running.

        ``target_workflow_id`` runs every evaluation against that version
        instead of its own; it must be a version of ``workflow_id``.
        ``category`` ("" = none set) starts only the evaluations in it, as the lists filter them.
        """
        if target_workflow_id:
            await self._ensure_version_of_same_workflow(
                workflow_id, target_workflow_id
            )
        targeted = await self._evaluations_for_workflow(workflow_id, category)

        # Every evaluation in this scope shares ``workflow_id`` as its effective
        # workflow, so the active version is the same for all of them: resolve it
        # once instead of per evaluation.
        batch_target = target_workflow_id
        if not batch_target and targeted:
            batch_target = await self.workflow_service.get_active_version_id(
                workflow_id
            )

        # Each workflow's names are read once for the batch, for converting older methods.
        catalogs: Dict[str, Any] = {}
        results: List[StartedEvaluationRun] = []
        for ev in targeted:
            try:
                run = await self._start_evaluation_run(
                    ev, dispatch, batch_target, catalogs=catalogs
                )
                results.append(
                    StartedEvaluationRun(
                        evaluation_id=ev.id,
                        run_id=run.id,
                        suite_id=run.suite_id,
                        status=run.status,
                    )
                )
            except Exception as exc:
                logger.exception(
                    "Failed to start evaluation %s for workflow %s", ev.id, workflow_id
                )
                results.append(
                    StartedEvaluationRun(
                        evaluation_id=ev.id,
                        status="failed_to_start",
                        error=_start_failure_detail(exc),
                    )
                )
        return results

    async def start_evaluation_run(
        self,
        evaluation_id: UUID,
        dispatch: Callable[
            [TestRunInDB, Optional[Dict[str, Any]], Optional[Dict[str, Any]]], None
        ],
        target_workflow_id: Optional[UUID] = None,
    ) -> TestRunInDB:
        """Queue and dispatch one evaluation's run, optionally against another
        version of its workflow."""
        ev = await self.evaluation_repo.get_by_id(evaluation_id)
        if not ev:
            raise AppException(status_code=404, error_key=ErrorKey.NOT_FOUND)
        if target_workflow_id:
            base_workflow_id = await self._effective_workflow_id(
                ev.workflow_id, ev.suite_id
            )
            await self._ensure_version_of_same_workflow(
                base_workflow_id, target_workflow_id
            )
        return await self._start_evaluation_run(ev, dispatch, target_workflow_id)

    async def _ensure_version_of_same_workflow(
        self, base_workflow_id: Any, target_workflow_id: UUID
    ) -> None:
        """Reject a target that is not a saved version of the base workflow.

        Versions of one workflow share its agent; comparing agent ids keeps an
        evaluation from being pointed at an unrelated workflow by accident.
        """
        if not base_workflow_id:
            raise AppException(
                status_code=400,
                error_key=ErrorKey.EVALUATION_TARGET_NOT_A_VERSION,
                error_detail=(
                    "The evaluation has no workflow, so a target version "
                    "cannot be resolved."
                ),
            )
        if str(base_workflow_id) == str(target_workflow_id):
            return
        base = await self.workflow_service.get_by_id(UUID(str(base_workflow_id)))
        target = await self.workflow_service.get_by_id(target_workflow_id)
        same_agent = (
            base.agent_id is not None and base.agent_id == target.agent_id
        )
        if not same_agent:
            raise AppException(
                status_code=400,
                error_key=ErrorKey.EVALUATION_TARGET_NOT_A_VERSION,
            )

    async def _evaluations_for_workflow(
        self, workflow_id: UUID, category: Optional[str] = None
    ) -> List[TestEvaluationModel]:
        """The Run all scope: every evaluation for the workflow, or in one category (DB-filtered)."""
        return await self.evaluation_repo.get_all_for_workflow(workflow_id, category=category)

    async def evaluation_ids_in_category(self, category: str) -> Set[UUID]:
        """Evaluations in this category ("" = none set), as the lists filter them."""
        return await self.evaluation_repo.ids_in_category(category)

    async def _walk_workflow_catalog(self, workflow_id: Any) -> Dict[str, List[Dict[str, Any]]]:
        """One cycle-safe walk of a workflow (+ nested) collecting agents, routers and nodes.

        The single catalogue the UI, config canonicalization and run-time grading all
        consume, so a nested or MCP tool shown in the UI resolves everywhere it is
        used — never rejected as unknown, never treated as a non-agent node.
        """
        from app.services.tool_catalog import (
            nested_workflow_refs,
            resolve_action_nodes,
            resolve_agents,
            resolve_routers,
            resolve_state_keys,
        )

        agents: List[Dict[str, Any]] = []
        routers: List[Dict[str, Any]] = []
        action_nodes: List[Dict[str, Any]] = []
        state_keys: List[Dict[str, Any]] = []
        visited: set[str] = set()

        async def walk(current_id: str, path: List[str]) -> None:
            if current_id in visited:
                return
            visited.add(current_id)
            try:
                workflow = await self.workflow_service.get_by_id(UUID(str(current_id)))
            except Exception:  # pylint: disable=broad-except
                return
            graph = {
                "id": str(workflow.id),
                "nodes": workflow.nodes or [],
                "edges": workflow.edges or [],
            }
            agents.extend(resolve_agents(graph, workflow_path=path))
            routers.extend(resolve_routers(graph, workflow_path=path))
            action_nodes.extend(resolve_action_nodes(graph, workflow_path=path))
            state_keys.extend(resolve_state_keys(graph, workflow_path=path))
            for ref in nested_workflow_refs(graph):
                await walk(ref["workflow_id"], path + [ref["label"]])

        await walk(str(workflow_id), [])
        return {"agents": agents, "routers": routers, "action_nodes": action_nodes, "state_keys": state_keys}

    async def _full_agent_catalog(self, workflow_id: Any) -> List[Dict[str, Any]]:
        """Agents + tools for a workflow, expanding nested workflows (cycle-safe)."""
        return (await self._walk_workflow_catalog(workflow_id))["agents"]

    async def get_evaluation_tool_catalog(
        self, workflow_id: UUID
    ) -> "EvaluationToolCatalog":
        """Agents, routers and executable nodes for a workflow, expanding nested (cycle-safe)."""
        catalog = await self._walk_workflow_catalog(workflow_id)
        return EvaluationToolCatalog(
            workflow_id=workflow_id,
            agents=catalog["agents"],
            routers=catalog["routers"],
            action_nodes=catalog["action_nodes"],
            state_keys=catalog["state_keys"],
        )

    async def get_workflow_evaluation_summaries(
        self, search: Optional[str] = None, category: Optional[str] = None
    ) -> List[WorkflowEvaluationSummary]:
        """One row per workflow (and the unassigned bucket): count, health, running.

        A search or category ("" = none set) keeps the workflows with evaluations it matches, summarising only those.
        """
        count_rows = await self.evaluation_repo.count_by_effective_workflow(search, category)
        pointers = await self.evaluation_repo.get_latest_run_pointers(search, category)
        stats_by_workflow = await self._compute_workflow_stats(pointers)
        summaries: List[WorkflowEvaluationSummary] = []
        for workflow_id, count in count_rows:
            health, finished, any_running = stats_by_workflow.get(
                workflow_id, (None, 0, False)
            )
            summaries.append(
                WorkflowEvaluationSummary(
                    workflow_id=workflow_id,
                    eval_count=count,
                    health=health,
                    finished_count=finished,
                    any_running=any_running,
                )
            )
        return summaries

    async def _compute_workflow_stats(
        self,
        pointers: List[Tuple[Optional[UUID], List[str]]],
    ) -> Dict[Optional[UUID], Tuple[Optional[float], int, bool]]:
        """(health, finished_count, any_running) per workflow from latest runs.

        Health is the mean accuracy over evaluations whose latest run has finished,
        counting a failed run as 0. Queued/running runs set ``any_running`` and are
        not scored. Only each evaluation's latest run (``run_ids[0]``) is fetched.
        """
        latest_run_to_workflow: Dict[str, Optional[UUID]] = {}
        for workflow_id, run_ids in pointers:
            if run_ids:
                latest_run_to_workflow[run_ids[0]] = workflow_id
        if not latest_run_to_workflow:
            return {}

        runs = await self.run_repo.get_by_ids(list(latest_run_to_workflow.keys()))
        sums: Dict[Optional[UUID], float] = {}
        counts: Dict[Optional[UUID], int] = {}
        running: Dict[Optional[UUID], bool] = {}
        for run in runs:
            workflow_id = latest_run_to_workflow.get(str(run.id))
            if run.status in ("queued", "running"):
                running[workflow_id] = True
                continue
            if run.status == "failed":
                sums[workflow_id] = sums.get(workflow_id, 0.0)
                counts[workflow_id] = counts.get(workflow_id, 0) + 1
                continue
            if run.status == "completed":
                accuracy = self._run_accuracy(run.summary_metrics)
                if accuracy is None:
                    continue
                sums[workflow_id] = sums.get(workflow_id, 0.0) + accuracy
                counts[workflow_id] = counts.get(workflow_id, 0) + 1

        stats: Dict[Optional[UUID], Tuple[Optional[float], int, bool]] = {}
        for workflow_id in set(counts) | set(running):
            count = counts.get(workflow_id, 0)
            health = sums[workflow_id] / count if count else None
            stats[workflow_id] = (health, count, running.get(workflow_id, False))
        return stats

    async def evaluation_has_active_run(self, evaluation_id: UUID) -> bool:
        """True if this evaluation's latest run is queued or running.

        Used to block edits and deletes while an evaluation is executing.
        """
        row = await self.evaluation_repo.get_by_id(evaluation_id)
        if not row or not row.run_ids:
            return False
        runs = await self.run_repo.get_by_ids([row.run_ids[0]])
        return any(run.status in ("queued", "running") for run in runs)

    async def workflow_has_active_run(self, workflow_id: Optional[UUID]) -> bool:
        """True if any evaluation in the workflow has a queued/running latest run."""
        pointer_lists = await self.evaluation_repo.get_run_pointers_for_workflow(
            workflow_id
        )
        latest_run_ids = [run_ids[0] for run_ids in pointer_lists if run_ids]
        if not latest_run_ids:
            return False
        runs = await self.run_repo.get_by_ids(latest_run_ids)
        return any(run.status in ("queued", "running") for run in runs)

    @staticmethod
    def _run_accuracy(summary_metrics: Optional[Dict[str, Any]]) -> Optional[float]:
        """Mean accuracy across a run's metrics, matching the per-row display."""
        if not summary_metrics:
            return None
        accuracies = [
            metric["accuracy"]
            for metric in summary_metrics.values()
            if isinstance(metric, dict)
            and isinstance(metric.get("accuracy"), (int, float))
            and not isinstance(metric.get("accuracy"), bool)
        ]
        if not accuracies:
            return None
        return sum(accuracies) / len(accuracies)

    async def list_workflow_evaluations(
        self,
        workflow_id: Optional[UUID],
        page: int,
        page_size: int,
        search: Optional[str] = None,
        category: Optional[str] = None,
    ) -> PaginatedEvaluations:
        """One page of a workflow's evaluations (``workflow_id=None`` = unassigned).

        Filtering, search, category ("" = none set) and pagination run in the
        database, so only the requested page is loaded.
        """
        page = max(page, 1)
        page_size = max(1, min(page_size, 100))
        offset = (page - 1) * page_size
        rows = await self.evaluation_repo.get_page_for_workflow(
            workflow_id, offset, page_size, search, category
        )
        total = await self.evaluation_repo.count_for_workflow(workflow_id, search, category)
        total_unfiltered = (
            total
            if not (search and search.strip()) and category is None
            else await self.evaluation_repo.count_for_workflow(workflow_id, None)
        )
        any_running = await self.workflow_has_active_run(workflow_id)
        return PaginatedEvaluations(
            items=[
                TestEvaluationInDB.model_validate(row, from_attributes=True)
                for row in rows
            ],
            total=total,
            total_unfiltered=total_unfiltered,
            page=page,
            page_size=page_size,
            any_running=any_running,
        )

    async def _start_evaluation_run(
        self,
        ev: TestEvaluationModel,
        dispatch: Callable[
            [TestRunInDB, Optional[Dict[str, Any]], Optional[Dict[str, Any]]], None
        ],
        target_workflow_id: Optional[UUID] = None,
        *,
        catalogs: Optional[Dict[str, Any]] = None,
    ) -> TestRunInDB:
        """Create, record and dispatch a single evaluation run.

        Create, attach and dispatch are treated as one unit: if attaching or
        dispatching fails after the run is created, the run is marked ``failed``
        so it is never left stranded in ``queued`` while the caller reports the
        evaluation as failed to start.
        """
        # Threads are generated per conversation during execution; a run-wide one
        # would merge every conversation into a single memory thread.
        input_metadata = dict(ev.input_metadata or {})
        input_metadata.pop("thread_id", None)
        resolved_workflow_id = (
            target_workflow_id or await self._default_run_workflow_id(ev)
        )
        # Neither the evaluation nor its dataset names a workflow.
        if not resolved_workflow_id:
            raise AppException(
                status_code=400, error_key=ErrorKey.EVALUATION_WORKFLOW_REQUIRED
            )
        techniques, technique_configs = list(ev.techniques or []), ev.technique_configs or None
        # Older methods run as the checks they read as; the evaluation keeps them until saved.
        if needs_conversion(techniques):
            converted = await self._checks_for_older_methods(ev, catalogs if catalogs is not None else {})
            if converted:
                techniques, technique_configs = converted
        data = TestRunCreate(
            techniques=techniques,
            technique_configs=technique_configs,
            workflow_id=resolved_workflow_id,
            input_metadata=input_metadata or None,
        )
        run = await self.create_run(ev.suite_id, data)
        try:
            await self.append_run_to_evaluation(ev.id, str(run.id))
            dispatch(run, input_metadata or None, technique_configs)
        except Exception:
            await self._mark_run_failed_to_start(run.id)
            raise
        return run

    async def _default_run_workflow_id(self, ev: TestEvaluationModel) -> Any:
        """The version a run executes when the caller names none.

        The agent's active version, so an evaluation tests what is live rather
        than the version it happened to be configured against. Falls back to its
        own pinned workflow when the workflow has no agent or no active version.
        """
        pinned = await self._effective_workflow_id(ev.workflow_id, ev.suite_id)
        if not pinned:
            return None
        active = await self.workflow_service.get_active_version_id(
            UUID(str(pinned))
        )
        return active or pinned

    async def _mark_run_failed_to_start(self, run_id: UUID) -> None:
        """Flip a still-queued run to ``failed`` so it is not left dangling."""
        try:
            row = await self.run_repo.get_by_id(run_id)
            if row and row.status == "queued":
                row.status = "failed"
                row.summary_metrics = {"error": "Failed to dispatch run"}
                await self.run_repo.update(row)
        except Exception:
            logger.exception("Could not mark run %s as failed after start error", run_id)
