from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from time import perf_counter
from typing import Any, AsyncIterator, Awaitable, Callable, Optional
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette_context import _request_scope_context_storage, context

from app.auth.dependencies import _set_user_context
from app.auth.utils import has_permission
from app.core.permissions.constants import Permissions as P
from app.core.utils.date_time_utils import previous_period
from app.core.utils.db_connection_utils import create_tenant_request_scope
from app.core.utils.enums.issue_status_enum import IssueStatusCategory
from app.dependencies.injector import injector
from app.schemas.filter import MessageIssueSummaryFilter
from app.schemas.llm_usage import EXPORT_DIMENSIONS, LlmUsageQueryParams
from app.services.analytics_read import AnalyticsReadService
from app.services.audio import AudioService
from app.services.issue_status import IssueStatusService
from app.services.llm_usage_read import LlmUsageReadService
from app.services.transcript_message_service import TranscriptMessageService
from app.services.users import UserService


class BuiltinToolError(ValueError):
    pass


UNEXPECTED_FAILURE = "The tool could not complete the request. Try again later."
MAX_RANGE_DAYS = 366
MAX_TOPICS = 50
TICKET_NODE_TYPES = ("zendeskTicketNode", "jiraNode", "salesforceCaseNode")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LLM_USAGE_GROUPS = ("day", *EXPORT_DIMENSIONS)
_LLM_USAGE_GROUPS_TEXT = ", ".join(LLM_USAGE_GROUPS)
_LLM_SUMMARY_FIELDS = {
    "total_cost_usd",
    "cost_is_partial",
    "cost_per_conversation_usd",
    "distinct_conversations",
    "conversation_cost_usd",
    "non_conversation_cost_usd",
    "total_input_tokens",
    "total_output_tokens",
    "total_tokens",
    "total_cache_read_tokens",
    "total_cache_creation_tokens",
    "total_calls",
    "unpriced_calls",
}


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _RangeArgs(_NoArgs):
    from_date: str = Field(description="First day of the range, YYYY-MM-DD, UTC")
    to_date: str = Field(description="Last day of the range, YYYY-MM-DD, UTC, included. At most 366 days")
    agent: Optional[str] = Field(None, description="Agent name or id from list_agents. Leave out for every agent")
    compare: bool = Field(
        False,
        description="Set true to add a `previous` block: the same numbers for the equally long range right "
        "before from_date, with its own dates. For calendar months, call once per month. It doubles the "
        "reply, so keep per-day ranges short",
    )


class _TopicsArgs(_RangeArgs):
    limit: int = Field(10, description="How many topics to return, 1 to 50. The rest is grouped as Other")


class _LlmUsageArgs(_RangeArgs):
    group_by: Optional[str] = Field(None, description=f"Split the totals by one of: {_LLM_USAGE_GROUPS_TEXT}")


class _StepStatsArgs(_RangeArgs):
    agent: str = Field(description="Agent name or id from list_agents")


class _BusyHoursArgs(_RangeArgs):
    from_date: str = Field(description="First day of the range, YYYY-MM-DD, read in the timezone argument")
    to_date: str = Field(
        description="Last day of the range, YYYY-MM-DD, read in the timezone argument, included. At most 366 days"
    )
    timezone: str = Field("UTC", description="IANA time zone name for the days and the hours, such as Europe/London")


def _parse_args(model: type[BaseModel], arguments: Optional[dict]) -> BaseModel:
    try:
        return model.model_validate(arguments or {})
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(str(part) for part in first["loc"]) or "arguments"
        if first["type"] == "missing":
            raise BuiltinToolError(f"{field} is required") from None
        if first["type"] == "extra_forbidden":
            raise BuiltinToolError(f"Unknown argument: {field}") from None
        raise BuiltinToolError(f"{field}: {first['msg']}") from None


def _date_range(args: _RangeArgs) -> tuple[date, date]:
    days = []
    for name in ("from_date", "to_date"):
        try:
            days.append(datetime.strptime(getattr(args, name).strip(), "%Y-%m-%d").date())
        except ValueError:
            raise BuiltinToolError(f"{name} must be a date like 2026-11-01") from None
    start, end = days
    if start > end:
        raise BuiltinToolError("from_date must be on or before to_date")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise BuiltinToolError(f"The date range can be at most {MAX_RANGE_DAYS} days")
    return start, end


def _day_start(day: date, zone: tzinfo = timezone.utc) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)


def _day_end(day: date) -> datetime:
    return datetime.combine(day, time.max, tzinfo=timezone.utc)


async def _resolve_agent(value: Optional[str]) -> Optional[dict]:
    wanted = (value or "").strip()
    if not wanted:
        return None
    agents = await injector.get(AnalyticsReadService).get_agents()
    matches = [a for a in agents if str(a["id"]) == wanted.lower()] or [
        a for a in agents if a["name"].strip().casefold() == wanted.casefold()
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        names = ", ".join(sorted({a["name"] for a in agents})) or "none"
        raise BuiltinToolError(f"Unknown agent '{wanted}'. Agents: {names}")
    listed = ", ".join(f"{a['name']} ({a['id']})" for a in matches)
    raise BuiltinToolError(f"More than one agent is named '{wanted}': {listed}. Pass the id instead")


async def _range_and_agent(args: _RangeArgs) -> tuple[date, date, Optional[UUID], dict]:
    start, end = _date_range(args)
    agent = await _resolve_agent(args.agent)
    echo = {
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "agent": {"id": str(agent["id"]), "name": agent["name"]} if agent else None,
    }
    return start, end, agent["id"] if agent else None, echo


def _containment(total: int, node: Optional[str], reached: dict[str, int]) -> tuple[Optional[int], Optional[float]]:
    if not node or total <= 0:
        return None, None
    escalated = min(reached.get(node, 0), total)
    return escalated, round((1 - escalated / total) * 100, 1)


def _whole_ms(value: Optional[float]) -> Optional[int]:
    return None if value is None else round(value)


def _top_topics(rows: list[dict], limit: int) -> tuple[int, list[dict]]:
    counts: dict[str, int] = {}
    for row in rows:
        label = (row["topic"] or "").strip() or "Other"
        counts[label] = counts.get(label, 0) + row["count"]
    total = sum(counts.values())
    other = counts.pop("Other", 0)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    other += sum(count for _, count in ranked[limit:])
    top = ranked[:limit] + ([("Other", other)] if other else [])
    return total, [
        {"topic": label, "count": count, "share_pct": round(count / total * 100, 1)} for label, count in top
    ]


async def _list_agents(args: _NoArgs) -> dict:
    agents = await injector.get(AnalyticsReadService).get_agents()
    return {"agents": [{"id": str(a["id"]), "name": a["name"], "active": a["is_active"]} for a in agents]}


async def _get_conversation_stats(args: _RangeArgs) -> dict:
    start, end, agent_id, echo = await _range_and_agent(args)
    analytics = injector.get(AnalyticsReadService)
    summary = await analytics.get_agent_stats_summary(
        agent_id=agent_id,
        from_date=start,
        to_date=end,
        activity_from_datetime=_day_start(start),
        activity_to_datetime=_day_start(end + timedelta(days=1)),
    )
    total = summary.total_unique_conversations
    result = {
        **echo,
        "conversations": {
            "total": total,
            "finalized": summary.total_finalized_conversations,
            "in_progress": summary.total_in_progress_conversations,
        },
        "thumbs_up": summary.total_thumbs_up,
        "thumbs_down": summary.total_thumbs_down,
        "escalation_node": None,
        "escalated_conversations": None,
        "containment_pct": None,
        "ticket_steps": None,
        "conversations_with_ticket": None,
    }
    if agent_id is None:
        return result
    breakdown = await analytics.get_node_type_breakdown(agent_id=agent_id, from_date=start, to_date=end)
    reached = {item.node_type: item.unique_conversations for item in breakdown.items}
    escalated, containment_pct = _containment(total, breakdown.escalation_node_type, reached)
    tickets = {node: reached.get(node, 0) for node in TICKET_NODE_TYPES}
    result.update(
        escalation_node=breakdown.escalation_node_type,
        escalated_conversations=escalated,
        containment_pct=containment_pct,
        ticket_steps=tickets,
        conversations_with_ticket=min(sum(tickets.values()), total),
    )
    return result


async def _get_quality_metrics(args: _RangeArgs) -> dict:
    start, end, agent_id, echo = await _range_and_agent(args)
    metrics = await injector.get(AudioService).fetch_and_calculate_metrics(
        from_date=_day_start(start), to_date=_day_end(end), agent_id=agent_id
    )
    analyzed = metrics["total_analyzed_audios"]
    scores = {
        key.lower().replace(" ", "_"): int(value.rstrip("%")) if analyzed else None
        for key, value in metrics.items()
        if key != "total_analyzed_audios"
    }
    scores["response_time_score"] = scores.pop("response_time")
    return {**echo, "conversations_analyzed": analyzed, **scores}


async def _get_conversation_trend(args: _RangeArgs) -> dict:
    start, end, agent_id, echo = await _range_and_agent(args)
    daily = await injector.get(AnalyticsReadService).get_agent_daily_stats(
        agent_id=agent_id, from_date=start, to_date=end
    )
    counts: dict[str, int] = {}
    for row in daily.items:
        day = row.stat_date.isoformat()
        counts[day] = counts.get(day, 0) + row.unique_conversations
    metrics = await injector.get(AudioService).fetch_metrics_per_day(
        from_date=_day_start(start), to_date=_day_end(end), agent_id=agent_id
    )
    scores = {row["date"]: row for row in metrics}
    days = []
    for day in sorted(counts.keys() | scores.keys()):
        score = scores.get(day, {})
        days.append(
            {
                "date": day,
                "conversations": counts.get(day, 0),
                "satisfaction": score.get("satisfaction"),
                "quality_of_service": score.get("quality_of_service"),
                "resolution_rate": score.get("resolution_rate"),
                "efficiency": score.get("efficiency"),
            }
        )
    return {**echo, "days": days}


async def _get_topics(args: _TopicsArgs) -> dict:
    if not 1 <= args.limit <= MAX_TOPICS:
        raise BuiltinToolError(f"limit must be between 1 and {MAX_TOPICS}")
    start, end, agent_id, echo = await _range_and_agent(args)
    rows = await injector.get(AnalyticsReadService).get_topic_counts(
        agent_id=agent_id, from_date=_day_start(start), to_date=_day_end(end)
    )
    total, topics = _top_topics(rows, args.limit)
    return {**echo, "conversations_analyzed": total, "topics": topics}


async def _get_guardrail_events(args: _RangeArgs) -> dict:
    start, end, agent_id, echo = await _range_and_agent(args)
    totals = await injector.get(AnalyticsReadService).get_guardrail_totals(
        agent_id=agent_id,
        activity_from_datetime=_day_start(start),
        activity_to_datetime=_day_start(end + timedelta(days=1)),
    )
    return {
        **echo,
        "checks": [
            {"check": item.check_type, "blocked": item.blocked, "flagged": item.flagged, "errors": item.errors}
            for item in totals.items
        ],
    }


async def _get_llm_usage(args: _LlmUsageArgs) -> dict:
    if args.group_by is not None and args.group_by not in LLM_USAGE_GROUPS:
        raise BuiltinToolError(f"group_by must be one of: {_LLM_USAGE_GROUPS_TEXT}")
    start, end, agent_id, echo = await _range_and_agent(args)
    try:
        params = LlmUsageQueryParams(from_date=start, to_date=end, agent_id=agent_id)
    except HTTPException as error:
        raise BuiltinToolError(str(error.detail)) from None
    usage = injector.get(LlmUsageReadService)
    summary = await usage.get_summary(params)
    result = {
        **echo,
        "summary": summary.model_dump(mode="json", include=_LLM_SUMMARY_FIELDS),
        "group_by": args.group_by,
        "groups": [],
    }
    if args.group_by == "day":
        series = await usage.get_timeseries(params)
        result["groups"] = [
            {
                "date": item.stat_date.isoformat(),
                "cost_usd": item.cost_usd,
                "total_tokens": item.total_tokens,
                "calls": item.calls,
                "unpriced_calls": item.unpriced_calls,
            }
            for item in series.items
        ]
    elif args.group_by:
        split = await usage.get_breakdown(params, args.group_by)
        result["groups"] = [
            {
                "label": item.label,
                "cost_usd": item.cost_usd,
                "cost_is_partial": item.cost_is_partial,
                "total_tokens": item.total_tokens,
                "calls": item.calls,
                "unpriced_calls": item.unpriced_calls,
            }
            for item in split.items
        ]
    return result


async def _get_reported_issues(args: _RangeArgs) -> dict:
    start, end, agent_id, echo = await _range_and_agent(args)
    summary = await injector.get(TranscriptMessageService).get_issue_status_summary(
        MessageIssueSummaryFilter(from_date=start, to_date=_day_end(end), agent_id=agent_id)
    )
    known = {status.key: status for status in await injector.get(IssueStatusService).list_statuses()}
    by_category = {category.value: 0 for category in IssueStatusCategory}
    statuses = []
    for key, count in summary.by_status.items():
        status = known.get(key)
        if status is None:
            statuses.append({"key": key, "label": key, "category": None, "count": count})
        else:
            by_category[status.category.value] += count
            if count or status.is_active:
                statuses.append(
                    {"key": key, "label": status.label, "category": status.category.value, "count": count}
                )
    return {**echo, "total": summary.total, "by_category": by_category, "statuses": statuses}


async def _get_workflow_step_stats(args: _StepStatsArgs) -> dict:
    start, end, agent_id, echo = await _range_and_agent(args)
    if agent_id is None:
        raise BuiltinToolError("agent is required")
    breakdown = await injector.get(AnalyticsReadService).get_node_type_breakdown(
        agent_id=agent_id, from_date=start, to_date=end
    )
    return {
        **echo,
        "escalation_node": breakdown.escalation_node_type,
        "steps": [
            {
                "node_type": item.node_type,
                "executions": item.execution_count,
                "failures": item.failure_count,
                "failure_pct": round(item.failure_count / item.execution_count * 100, 1)
                if item.execution_count
                else None,
                "avg_ms": _whole_ms(item.avg_execution_ms),
                "total_ms": _whole_ms(item.total_execution_ms),
            }
            for item in breakdown.items
        ],
    }


async def _get_busy_hours(args: _BusyHoursArgs) -> dict:
    try:
        zone = ZoneInfo(args.timezone.strip())
    except (ValueError, ZoneInfoNotFoundError, OSError):
        raise BuiltinToolError("timezone must be a name like Europe/London") from None
    start, end, agent_id, echo = await _range_and_agent(args)
    rows = await injector.get(AnalyticsReadService).get_busy_hours(
        from_datetime=_day_start(start, zone),
        to_datetime=_day_start(end + timedelta(days=1), zone),
        zone=zone.key,
        agent_id=agent_id,
    )
    grid = [[0] * 24 for _ in WEEKDAYS]
    for row in rows:
        grid[row["weekday"] - 1][row["hour"]] = row["count"]
    days = [0] * len(WEEKDAYS)
    for offset in range((end - start).days + 1):
        days[(start + timedelta(days=offset)).weekday()] += 1
    return {
        **echo,
        "timezone": zone.key,
        "conversations": sum(map(sum, grid)),
        "by_hour": [sum(hour) for hour in zip(*grid)],
        "weekdays": [
            {"weekday": name, "days_in_range": days[index], "conversations": sum(grid[index]), "by_hour": grid[index]}
            for index, name in enumerate(WEEKDAYS)
        ],
    }


@dataclass(frozen=True)
class BuiltinTool:
    group: str
    name: str
    description: str
    args: type[BaseModel]
    permission: str
    handler: Callable[[Any], Awaitable[dict]]


@asynccontextmanager
async def _as_owner(mcp_server) -> AsyncIterator[dict[str, BuiltinTool]]:
    enabled = builtin_tools_in(mcp_server.builtin_tools)
    if not enabled:
        yield {}
        return
    log = logger.bind(uid=str(mcp_server.user_id))
    async with create_tenant_request_scope():
        owner = await injector.get(UserService).get_by_id_for_auth(mcp_server.user_id)
        if owner is None or not owner.is_active:
            log.warning(
                "MCP server {!r}: built-in tools are off, the owner is {}",
                mcp_server.name,
                "missing" if owner is None else "inactive",
            )
            yield {}
            return
        allowed = {tool.name: tool for tool in served_builtin_tools(enabled, owner.permissions)}
        if not allowed:
            log.warning(
                "MCP server {!r}: built-in tools are off, the owner lacks {}",
                mcp_server.name,
                ", ".join(sorted({tool.permission for tool in enabled})),
            )
        # A write to the shared request context would leak the owner into other tool calls on the connection.
        token = _request_scope_context_storage.set(context.copy() if context.exists() else {})
        try:
            _set_user_context(owner, owner.roles)
            yield allowed
        finally:
            _request_scope_context_storage.reset(token)


async def allowed_builtin_tools(mcp_server) -> list[BuiltinTool]:
    try:
        async with _as_owner(mcp_server) as tools:
            return list(tools.values())
    except Exception:
        logger.bind(uid=str(mcp_server.user_id)).opt(exception=True).error(
            "MCP server {!r}: built-in tools could not be listed", mcp_server.name
        )
        return []


async def call_builtin_tool(mcp_server, name: str, arguments: Optional[dict]) -> Optional[dict]:
    started = perf_counter()
    outcome = ""
    log = logger.bind(uid=str(mcp_server.user_id))
    try:
        async with _as_owner(mcp_server) as tools:
            tool = tools.get(name)
            if tool is None:
                return None
            outcome = "cancelled"
            args = _parse_args(tool.args, arguments)
            result = await tool.handler(args)
            if isinstance(args, _RangeArgs) and args.compare:
                before, until = previous_period(*_date_range(args))
                earlier = args.model_copy(update={"from_date": before.isoformat(), "to_date": until.isoformat()})
                result["previous"] = await tool.handler(earlier)
        outcome = "ok"
        return result
    except BuiltinToolError:
        outcome = "refused"
        raise
    except Exception:
        outcome = "failed"
        log.opt(exception=True).error("MCP built-in tool {} failed on server {!r}", name, mcp_server.name)
        raise BuiltinToolError(UNEXPECTED_FAILURE) from None
    finally:
        if outcome:
            log.info(
                "MCP built-in tool {} {} in {:.0f} ms on server {!r}",
                name,
                outcome,
                (perf_counter() - started) * 1000,
                mcp_server.name,
            )


ANALYTICS = "analytics"

BUILTIN_TOOLS: tuple[BuiltinTool, ...] = (
    BuiltinTool(
        ANALYTICS,
        "list_agents",
        "Lists the agents this server's owner can see: id, name and whether each is active. "
        "Use a name or id from here as the agent argument of the other tools.",
        _NoArgs,
        P.Dashboard.READ,
        _list_agents,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_conversation_stats",
        "Conversation counts for a date range (UTC): total, finalized, in progress, thumbs up and down. "
        "With an agent it adds containment_pct, the share of conversations that did not reach the agent's "
        "escalation node (null when the agent has no escalation node saved), and conversations that reached "
        "a ticket step (Zendesk, Jira or Salesforce), which may overcount and is capped at the total. Both are null "
        "without an agent. Containment for a range that includes today can read high until the next "
        "aggregation.",
        _RangeArgs,
        P.Dashboard.READ,
        _get_conversation_stats,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_quality_metrics",
        "AI-scored quality of the analysed conversations that started in the range (UTC): satisfaction, "
        "resolution, efficiency, quality of service and the sentiment split, each 0 to 100. "
        "response_time_score is a 0 to 100 score, not seconds. Values are null when nothing was analysed.",
        _RangeArgs,
        P.Dashboard.READ,
        _get_quality_metrics,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_conversation_trend",
        "Per-day conversation counts and average quality scores (0 to 100). Counts are by day of activity "
        "and scores by the day the conversation started, so a conversation active on two days is counted "
        "on both and the days do not add up to the total.",
        _RangeArgs,
        P.Dashboard.READ,
        _get_conversation_trend,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_topics",
        "Top topics of the analysed conversations that started in the range, with count and share. "
        "Returns the top `limit` topics (default 10, at most 50) and groups the rest as Other.",
        _TopicsArgs,
        P.Dashboard.READ,
        _get_topics,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_guardrail_events",
        "Guardrail results in the range by check: how many were blocked, flagged, or could not be checked.",
        _RangeArgs,
        P.Dashboard.READ,
        _get_guardrail_events,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_llm_usage",
        f"LLM cost in USD, tokens and calls for the range (UTC). group_by splits the totals by one of: "
        f"{_LLM_USAGE_GROUPS_TEXT}. Costs cover priced calls only; cost_is_partial is true when some calls "
        f"had no price.",
        _LlmUsageArgs,
        P.Dashboard.READ,
        _get_llm_usage,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_reported_issues",
        "Reported feedback (message feedback that carries a comment) for a date range, counted by its current "
        "status: the total, totals for the three fixed categories (todo, in_progress, done) and one row per "
        "status in the account's own order. A report counts on the day its feedback was last saved, so an "
        "edited report moves to the later day, and done means its status now, not resolved in the range. "
        "Counts only, never the comment text.",
        _RangeArgs,
        P.Conversation.READ,
        _get_reported_issues,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_workflow_step_stats",
        "How the workflow steps of one agent ran in the range (UTC), most-run first: executions, failures, "
        "failure_pct, and average and total time in milliseconds. A step is a step type, so two LLM steps in "
        "one workflow are one row, and executions count every run, including each pass of a loop. Failures "
        "can include a step that was still waiting on a sub-agent. avg_ms and total_ms are null when no run "
        "was timed. escalation_node is the agent's saved escalation step.",
        _StepStatsArgs,
        P.Dashboard.READ,
        _get_workflow_step_stats,
    ),
    BuiltinTool(
        ANALYTICS,
        "get_busy_hours",
        "When conversations start: counts by weekday and hour of day in the timezone argument (default UTC). "
        "weekdays has seven rows, Monday first, each with 24 hourly counts (index 0 is midnight to 01:00) and "
        "days_in_range, how many of that weekday the range holds, for turning sums into averages. by_hour is "
        "the same 24 hours over the whole range. Counts conversations by their start, so the total differs "
        "from get_conversation_stats, which counts by activity.",
        _BusyHoursArgs,
        P.Dashboard.READ,
        _get_busy_hours,
    ),
)


def builtin_tools_in(groups) -> list[BuiltinTool]:
    return [tool for tool in BUILTIN_TOOLS if tool.group in groups]


def served_builtin_tools(tools: list[BuiltinTool], owner_permissions) -> list[BuiltinTool]:
    return [tool for tool in tools if has_permission(owner_permissions, tool.permission)]
