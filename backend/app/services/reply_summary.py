from typing import Any, Dict, List, Optional

from app.schemas.dynamic_form_schemas.nodes import NODE_TYPE_LABELS
from app.services.search_checks import knowledge_searches

MAX_STATUS_LENGTH = 32


def summarize_reply(agent_response: Any) -> Dict[str, Any]:
    response = _dict(agent_response)
    run = _dict(response.get("row_agent_response"))
    state = _dict(run.get("state"))
    node_status = _dict(state.get("nodeExecutionStatus"))
    steps = _latest_steps(node_status)
    status = response.get("status")
    run_ms = state.get("time_taken")
    return {
        "status": status[:MAX_STATUS_LENGTH] if isinstance(status, str) else None,
        "response_time_ms": round(run_ms) if _is_number(run_ms) and run_ms > 0 else None,
        "step_count": len(steps) or None,
        "slowest_step": _slowest_step(steps, state.get("execution_start_time")),
        "failed_steps": [
            _step_name(node, node.get("node_id"))
            for node in _list(response.get("failed_nodes"))
            if isinstance(node, dict)
        ],
        "tool_calls": [
            {"name": event["tool_name"], "status": event.get("status") if isinstance(event.get("status"), str) else None}
            for event in _list(run.get("tool_events"))
            if isinstance(event, dict) and isinstance(event.get("tool_name"), str)
        ],
        "knowledge_articles": _article_count(node_status),
    }


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _latest_steps(node_status: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    # Imported here: workflow_state imports this package on its way, so a module-level import is a cycle
    from app.modules.workflow.engine.workflow_state import _is_archived_run

    keys = set(node_status.keys())
    return {
        step_id: entry
        for step_id, entry in node_status.items()
        if isinstance(entry, dict) and not _is_archived_run(str(step_id), keys)
    }


def _step_name(entry: Dict[str, Any], step_id: Any) -> str:
    name = entry.get("name")
    if isinstance(name, str) and name:
        return name
    step_type = entry.get("type")
    if isinstance(step_type, str) and step_type:
        return NODE_TYPE_LABELS.get(step_type, step_type)
    return str(step_id) if step_id else "step"


def _step_ms(entry: Dict[str, Any], run_started: Any) -> Optional[float]:
    start, end, time_taken = entry.get("startTime"), entry.get("endTime"), entry.get("time_taken")
    if not _is_number(end) and _is_number(start) and _is_number(time_taken):
        end = start + time_taken
    if _is_number(start) and _is_number(end) and _is_number(run_started) and start < run_started:
        return end - run_started
    return time_taken if _is_number(time_taken) else None


def _slowest_step(steps: Dict[str, Dict[str, Any]], run_started: Any) -> Optional[Dict[str, Any]]:
    timed = [
        (ms, step_id, entry)
        for step_id, entry in steps.items()
        if (ms := _step_ms(entry, run_started)) is not None and ms > 0
    ]
    if not timed:
        return None
    ms, step_id, entry = max(timed, key=lambda item: item[0])
    return {"name": _step_name(entry, step_id), "ms": round(ms)}


def _article_count(node_status: Dict[str, Any]) -> Optional[int]:
    searches = knowledge_searches(node_status)
    if not searches:
        return None
    return len({
        article.get("id")
        for search in searches
        if not search.get("failed")
        for article in search.get("articles") or []
        if article.get("id")
    })
