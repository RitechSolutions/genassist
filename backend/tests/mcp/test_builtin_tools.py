"""Built-in analytics tools, driven through the adapter every MCP transport calls"""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from starlette_context import context, request_cycle_context

from app.core.utils.enums.issue_status_enum import IssueStatusCategory
from app.modules.workflow.mcp import builtin_tools
from app.modules.workflow.mcp.builtin_tools import UNEXPECTED_FAILURE, BuiltinToolError
from app.modules.workflow.mcp.mcp_server_adapter import WorkflowMCPServerAdapter
from app.schemas.llm_usage import (
    LlmUsageBreakdownItem,
    LlmUsageBreakdownResponse,
    LlmUsageSummaryResponse,
    LlmUsageTimeseriesItem,
    LlmUsageTimeseriesResponse,
)
from app.services.analytics_read import AnalyticsReadService
from app.services.audio import AudioService
from app.services.issue_status import IssueStatusService
from app.services.llm_usage_read import LlmUsageReadService
from app.services.transcript_message_service import TranscriptMessageService
from app.services.users import UserService

OWNER_ID = UUID("00000000-0000-4000-8000-000000000001")
SUPPORT_ID = UUID("00000000-0000-4000-8000-0000000000a1")
SALES_ID = UUID("00000000-0000-4000-8000-0000000000a2")
NOVEMBER = {"from_date": "2026-11-01", "to_date": "2026-11-30"}
BUILTIN_NAMES = [
    "list_agents",
    "get_conversation_stats",
    "get_quality_metrics",
    "get_conversation_trend",
    "get_topics",
    "get_guardrail_events",
    "get_llm_usage",
    "get_reported_issues",
    "get_workflow_step_stats",
    "get_busy_hours",
]
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _owner(**overrides):
    values = dict(
        id=OWNER_ID,
        is_active=True,
        roles=[SimpleNamespace(name="operator")],
        permissions=["read:dashboard", "read:conversation"],
        operator=None,
        group_id=None,
        supervised_group_ids=[],
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeUsers:
    def __init__(self):
        self.owner = _owner()
        self.calls = 0

    async def get_by_id_for_auth(self, user_id):
        self.calls += 1
        if isinstance(self.owner, Exception):
            raise self.owner
        return self.owner


class FakeAnalytics:
    def __init__(self):
        self.calls = []
        self.agents = [
            {"id": SUPPORT_ID, "name": "Support", "is_active": True},
            {"id": SALES_ID, "name": "Sales", "is_active": False},
        ]
        self.summary = SimpleNamespace(
            total_unique_conversations=120,
            total_finalized_conversations=100,
            total_in_progress_conversations=20,
            total_thumbs_up=3,
            total_thumbs_down=1,
        )
        self.breakdown = SimpleNamespace(escalation_node_type=None, items=[])
        self.daily = SimpleNamespace(items=[])
        self.topics = []
        self.guardrails = SimpleNamespace(items=[])
        self.busy = []

    async def get_agents(self):
        self.calls.append(("get_agents", {}))
        return self.agents

    async def get_agent_stats_summary(self, **kwargs):
        self.calls.append(("get_agent_stats_summary", kwargs))
        return self.summary

    async def get_node_type_breakdown(self, **kwargs):
        self.calls.append(("get_node_type_breakdown", kwargs))
        return self.breakdown

    async def get_agent_daily_stats(self, **kwargs):
        self.calls.append(("get_agent_daily_stats", kwargs))
        return self.daily

    async def get_topic_counts(self, **kwargs):
        self.calls.append(("get_topic_counts", kwargs))
        return self.topics

    async def get_guardrail_totals(self, **kwargs):
        self.calls.append(("get_guardrail_totals", kwargs))
        return self.guardrails

    async def get_busy_hours(self, **kwargs):
        self.calls.append(("get_busy_hours", kwargs))
        return self.busy


class FakeIssues:
    def __init__(self):
        self.calls = []
        self.summary = SimpleNamespace(total=0, by_status={})

    async def get_issue_status_summary(self, filter_obj):
        self.calls.append(filter_obj)
        return self.summary


class FakeStatuses:
    def __init__(self):
        self.statuses = []

    async def list_statuses(self):
        return self.statuses


class FakeAudio:
    def __init__(self):
        self.calls = []
        self.metrics = {}
        self.per_day = []

    async def fetch_and_calculate_metrics(self, **kwargs):
        self.calls.append(("fetch_and_calculate_metrics", kwargs))
        return self.metrics

    async def fetch_metrics_per_day(self, **kwargs):
        self.calls.append(("fetch_metrics_per_day", kwargs))
        return self.per_day


def _usage_summary():
    return LlmUsageSummaryResponse(
        total_cost_usd=1.5,
        cost_is_partial=True,
        agent_studio_test_cost_usd=0.2,
        total_input_tokens=100,
        total_output_tokens=50,
        total_tokens=150,
        total_calls=4,
        configured_calls=3,
        fallback_calls=0,
        legacy_estimate_calls=0,
        unpriced_calls=1,
        priced_token_coverage_pct=75.0,
        last_unpriced_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
    )


class FakeUsage:
    def __init__(self):
        self.calls = []

    async def get_summary(self, params):
        self.calls.append(("get_summary", params))
        return _usage_summary()

    async def get_timeseries(self, params):
        self.calls.append(("get_timeseries", params))
        item = LlmUsageTimeseriesItem(
            stat_date=date(2026, 11, 2), cost_usd=0.5, total_tokens=60, calls=2, unpriced_calls=0
        )
        return LlmUsageTimeseriesResponse(items=[item], total=1)

    async def get_breakdown(self, params, dimension):
        self.calls.append(("get_breakdown", dimension))
        item = LlmUsageBreakdownItem(
            key="m1", label="Model one", cost_usd=1.5, cost_is_partial=False, total_tokens=150, calls=4, unpriced_calls=0
        )
        return LlmUsageBreakdownResponse(dimension="model", items=[item], total=1)


class FakeInjector:
    def __init__(self, services):
        self.services = services

    def get(self, cls):
        return self.services[cls]


class FakeWorkflows:
    def __init__(self):
        self.workflow = SimpleNamespace(nodes=[], edges=[])

    async def get_by_id(self, workflow_id):
        return self.workflow


@pytest.fixture
def env(monkeypatch):
    fakes = SimpleNamespace(
        users=FakeUsers(),
        analytics=FakeAnalytics(),
        audio=FakeAudio(),
        usage=FakeUsage(),
        issues=FakeIssues(),
        statuses=FakeStatuses(),
    )
    fakes.scopes = 0
    monkeypatch.setattr(
        builtin_tools,
        "injector",
        FakeInjector(
            {
                UserService: fakes.users,
                AnalyticsReadService: fakes.analytics,
                AudioService: fakes.audio,
                LlmUsageReadService: fakes.usage,
                TranscriptMessageService: fakes.issues,
                IssueStatusService: fakes.statuses,
            }
        ),
    )

    @asynccontextmanager
    async def scope():
        fakes.scopes += 1
        yield

    monkeypatch.setattr(builtin_tools, "create_tenant_request_scope", scope)
    return fakes


def _server(builtin=("analytics",), tool_names=("summarise",)):
    workflows = [
        SimpleNamespace(workflow_id=uuid4(), tool_name=name, tool_description=f"Workflow {name}") for name in tool_names
    ]
    return SimpleNamespace(name="Stats test", user_id=OWNER_ID, builtin_tools=list(builtin), workflows=workflows)


def _adapter(server=None, workflows=None):
    return WorkflowMCPServerAdapter(server or _server(), workflows or FakeWorkflows())


async def _call(adapter, name, arguments):
    content = await adapter.call_tool(name, arguments)
    assert len(content) == 1
    return json.loads(content[0].text)


@pytest.mark.asyncio
async def test_built_in_tools_are_listed_after_the_workflow_tools(env):
    tools = await _adapter().list_tools()
    assert [tool.name for tool in tools] == ["summarise", *BUILTIN_NAMES]
    stats = next(tool for tool in tools if tool.name == "get_conversation_stats")
    assert stats.inputSchema["required"] == ["from_date", "to_date"]
    assert stats.inputSchema["additionalProperties"] is False


@pytest.mark.asyncio
async def test_a_server_without_groups_lists_as_before_and_looks_nobody_up(env):
    tools = await _adapter(_server(builtin=())).list_tools()
    assert [tool.name for tool in tools] == ["summarise"]
    assert env.users.calls == 0
    assert env.scopes == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "owner",
    [None, _owner(is_active=False), _owner(permissions=["write:mcp_server"])],
    ids=["missing", "inactive", "no-access"],
)
async def test_an_unusable_owner_hides_the_tools_and_calls_answer_not_found(env, owner):
    env.users.owner = owner
    adapter = _adapter()
    assert [tool.name for tool in await adapter.list_tools()] == ["summarise"]
    with pytest.raises(ValueError) as raised:
        await adapter.call_tool("list_agents", {})
    assert str(raised.value) == "Tool 'list_agents' not found or not exposed by this server"
    assert not isinstance(raised.value, BuiltinToolError)


@pytest.mark.asyncio
async def test_a_workflow_tool_keeps_its_name_over_a_built_in_tool(env):
    workflows = FakeWorkflows()
    adapter = _adapter(_server(tool_names=("get_topics",)), workflows)
    tools = await adapter.list_tools()
    assert [tool.name for tool in tools].count("get_topics") == 1
    assert next(tool for tool in tools if tool.name == "get_topics").description == "Workflow get_topics"
    workflows.workflow = None
    with pytest.raises(ValueError, match="^Workflow not found$"):
        await adapter.call_tool("get_topics", NOVEMBER)


@pytest.mark.asyncio
async def test_list_agents_returns_a_json_object(env):
    env.analytics.agents = [{"id": SUPPORT_ID, "name": "Support", "is_active": True}]
    assert await _call(_adapter(), "list_agents", {}) == {
        "agents": [{"id": str(SUPPORT_ID), "name": "Support", "active": True}]
    }


@pytest.mark.asyncio
async def test_the_owner_is_set_for_the_call_only(env):
    seen = []
    release = asyncio.Event()

    async def get_agents():
        seen.append(("call", context.get("user_id"), context.get("tenant_marker")))
        if not release.is_set():
            await release.wait()
        return []

    async def sibling():
        while not seen:
            await asyncio.sleep(0)
        seen.append(("sibling", context.get("user_id")))
        release.set()

    env.analytics.get_agents = get_agents
    adapter = _adapter()
    with request_cycle_context({"tenant_marker": "t1"}):
        await asyncio.gather(adapter.call_tool("list_agents", {}), sibling())
        assert context.get("user_id") is None

        await adapter.call_tool("list_agents", {})
        assert context.get("user_id") is None

        async def failing():
            raise RuntimeError("boom")

        env.analytics.get_agents = failing
        with pytest.raises(BuiltinToolError):
            await adapter.call_tool("list_agents", {})
        assert context.get("user_id") is None
        assert context.get("tenant_marker") == "t1"

    assert seen == [("call", OWNER_ID, "t1"), ("sibling", None), ("call", OWNER_ID, "t1")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool, arguments, message",
    [
        ("get_guardrail_events", {"from_date": "11/01/2026", "to_date": "2026-11-30"}, "from_date must be a date like 2026-11-01"),
        ("get_guardrail_events", {"from_date": "2026-11-30", "to_date": "2026-11-01"}, "from_date must be on or before to_date"),
        ("get_guardrail_events", {"from_date": "2024-01-01", "to_date": "2025-01-01"}, "The date range can be at most 366 days"),
        ("get_guardrail_events", {"from_date": "2026-11-01"}, "to_date is required"),
        ("get_guardrail_events", {**NOVEMBER, "agent_name": "Support"}, "Unknown argument: agent_name"),
        ("get_topics", {**NOVEMBER, "limit": 0}, "limit must be between 1 and 50"),
        ("get_topics", {**NOVEMBER, "limit": 51}, "limit must be between 1 and 50"),
        ("get_llm_usage", {**NOVEMBER, "group_by": "llm"}, "group_by must be one of: day, provider, model, agent, source"),
        ("list_agents", {"compare": True}, "Unknown argument: compare"),
        ("get_reported_issues", {**NOVEMBER, "search": "refund"}, "Unknown argument: search"),
        ("get_workflow_step_stats", NOVEMBER, "agent is required"),
        ("get_workflow_step_stats", {**NOVEMBER, "agent": " "}, "agent is required"),
        ("get_busy_hours", {**NOVEMBER, "timezone": "Mars/Olympus"}, "timezone must be a name like Europe/London"),
        ("get_busy_hours", {**NOVEMBER, "timezone": ""}, "timezone must be a name like Europe/London"),
        ("get_busy_hours", {**NOVEMBER, "timezone": "Europe"}, "timezone must be a name like Europe/London"),
    ],
)
async def test_bad_input_is_refused_with_a_plain_sentence(env, tool, arguments, message):
    with pytest.raises(BuiltinToolError) as raised:
        await _adapter().call_tool(tool, arguments)
    assert str(raised.value) == message
    assert env.analytics.calls == [] and env.usage.calls == [] and env.issues.calls == []


@pytest.mark.asyncio
async def test_a_366_day_range_is_accepted(env):
    result = await _call(_adapter(), "get_guardrail_events", {"from_date": "2024-01-01", "to_date": "2024-12-31"})
    assert (result["from_date"], result["to_date"]) == ("2024-01-01", "2024-12-31")


@pytest.mark.asyncio
async def test_an_unknown_agent_lists_the_owners_agents(env):
    with pytest.raises(BuiltinToolError) as raised:
        await _adapter().call_tool("get_conversation_stats", {**NOVEMBER, "agent": "Billing"})
    assert str(raised.value) == "Unknown agent 'Billing'. Agents: Sales, Support"


@pytest.mark.asyncio
async def test_two_agents_with_one_name_ask_for_the_id(env):
    other = UUID("00000000-0000-4000-8000-0000000000a3")
    env.analytics.agents = [
        {"id": SUPPORT_ID, "name": "Support", "is_active": True},
        {"id": other, "name": "Support", "is_active": True},
    ]
    with pytest.raises(BuiltinToolError) as raised:
        await _adapter().call_tool("get_conversation_stats", {**NOVEMBER, "agent": "Support"})
    assert str(raised.value) == (
        f"More than one agent is named 'Support': Support ({SUPPORT_ID}), Support ({other}). Pass the id instead"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("value, expected", [("support ", SUPPORT_ID), (str(SALES_ID).upper(), SALES_ID)])
async def test_an_agent_resolves_by_trimmed_name_or_by_id(env, value, expected):
    result = await _call(_adapter(), "get_conversation_stats", {**NOVEMBER, "agent": value})
    summary_call = next(kwargs for name, kwargs in env.analytics.calls if name == "get_agent_stats_summary")
    assert summary_call["agent_id"] == expected
    assert result["agent"]["id"] == str(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent, node, total, reached, escalated, containment",
    [
        (None, "humanInTheLoopNode", 120, 30, None, None),
        ("Support", None, 120, 30, None, None),
        ("Support", "humanInTheLoopNode", 0, 30, None, None),
        ("Support", "humanInTheLoopNode", 120, None, 0, 100.0),
        ("Support", "humanInTheLoopNode", 120, 30, 30, 75.0),
        ("Support", "humanInTheLoopNode", 120, 150, 120, 0.0),
    ],
    ids=["no-agent", "no-node", "no-conversations", "node-did-not-run", "quarter", "capped"],
)
async def test_containment_follows_the_one_rule(env, agent, node, total, reached, escalated, containment):
    env.analytics.summary.total_unique_conversations = total
    items = [] if reached is None else [SimpleNamespace(node_type="humanInTheLoopNode", unique_conversations=reached)]
    env.analytics.breakdown = SimpleNamespace(escalation_node_type=node, items=items)
    arguments = {**NOVEMBER, **({"agent": agent} if agent else {})}
    result = await _call(_adapter(), "get_conversation_stats", arguments)
    assert result["escalated_conversations"] == escalated
    assert result["containment_pct"] == containment
    if agent is None:
        assert result["ticket_steps"] is None and result["conversations_with_ticket"] is None


@pytest.mark.asyncio
async def test_ticket_steps_are_counted_and_capped_at_the_total(env):
    env.analytics.summary.total_unique_conversations = 10
    env.analytics.breakdown = SimpleNamespace(
        escalation_node_type=None,
        items=[
            SimpleNamespace(node_type="zendeskTicketNode", unique_conversations=5),
            SimpleNamespace(node_type="jiraNode", unique_conversations=3),
            SimpleNamespace(node_type="salesforceCaseNode", unique_conversations=4),
        ],
    )
    result = await _call(_adapter(), "get_conversation_stats", {**NOVEMBER, "agent": "Support"})
    assert result["ticket_steps"] == {"zendeskTicketNode": 5, "jiraNode": 3, "salesforceCaseNode": 4}
    assert result["conversations_with_ticket"] == 10
    assert result["conversations"] == {"total": 10, "finalized": 100, "in_progress": 20}


@pytest.mark.asyncio
async def test_each_read_gets_the_dashboards_utc_bounds(env):
    adapter = _adapter()
    await adapter.call_tool("get_conversation_stats", NOVEMBER)
    env.audio.metrics = {"Customer Satisfaction": "0%", "Response Time": "0%", "total_analyzed_audios": 0}
    await adapter.call_tool("get_quality_metrics", NOVEMBER)
    await adapter.call_tool("get_topics", NOVEMBER)

    calls = dict(env.analytics.calls + env.audio.calls)
    assert calls["get_agent_stats_summary"] == {
        "agent_id": None,
        "from_date": date(2026, 11, 1),
        "to_date": date(2026, 11, 30),
        "activity_from_datetime": datetime(2026, 11, 1, tzinfo=timezone.utc),
        "activity_to_datetime": datetime(2026, 12, 1, tzinfo=timezone.utc),
    }
    end_of_day = datetime(2026, 11, 30, 23, 59, 59, 999999, tzinfo=timezone.utc)
    for read in ("fetch_and_calculate_metrics", "get_topic_counts"):
        assert calls[read]["from_date"] == datetime(2026, 11, 1, tzinfo=timezone.utc)
        assert calls[read]["to_date"] == end_of_day


@pytest.mark.asyncio
async def test_quality_metrics_become_numbers(env):
    env.audio.metrics = {
        "Customer Satisfaction": "71%",
        "Resolution Rate": "60%",
        "Positive Sentiment": "50%",
        "Neutral Sentiment": "30%",
        "Negative Sentiment": "20%",
        "Efficiency": "80%",
        "Response Time": "64%",
        "Quality of Service": "75%",
        "total_analyzed_audios": 12,
    }
    result = await _call(_adapter(), "get_quality_metrics", NOVEMBER)
    assert result == {
        "from_date": "2026-11-01",
        "to_date": "2026-11-30",
        "agent": None,
        "conversations_analyzed": 12,
        "customer_satisfaction": 71,
        "resolution_rate": 60,
        "positive_sentiment": 50,
        "neutral_sentiment": 30,
        "negative_sentiment": 20,
        "efficiency": 80,
        "quality_of_service": 75,
        "response_time_score": 64,
    }


@pytest.mark.asyncio
async def test_quality_metrics_are_null_when_nothing_was_analysed(env):
    env.audio.metrics = {"Customer Satisfaction": "0%", "Response Time": "0%", "total_analyzed_audios": 0}
    result = await _call(_adapter(), "get_quality_metrics", NOVEMBER)
    assert result["conversations_analyzed"] == 0
    assert result["customer_satisfaction"] is None and result["response_time_score"] is None


@pytest.mark.asyncio
async def test_topics_keep_the_top_ones_and_fold_the_rest_into_other(env):
    env.analytics.topics = [
        {"topic": "Billing", "count": 5},
        {"topic": "Refunds", "count": 3},
        {"topic": None, "count": 2},
        {"topic": "Shipping", "count": 1},
        {"topic": "Other", "count": 1},
    ]
    result = await _call(_adapter(), "get_topics", {**NOVEMBER, "limit": 2})
    assert result["conversations_analyzed"] == 12
    assert result["topics"] == [
        {"topic": "Billing", "count": 5, "share_pct": 41.7},
        {"topic": "Refunds", "count": 3, "share_pct": 25.0},
        {"topic": "Other", "count": 4, "share_pct": 33.3},
    ]


@pytest.mark.asyncio
async def test_topics_without_rows_are_empty(env):
    result = await _call(_adapter(), "get_topics", NOVEMBER)
    assert (result["conversations_analyzed"], result["topics"]) == (0, [])


@pytest.mark.asyncio
async def test_the_trend_sums_agents_per_day_and_keeps_every_day(env):
    env.analytics.daily = SimpleNamespace(
        items=[
            SimpleNamespace(stat_date=date(2026, 11, 3), unique_conversations=4),
            SimpleNamespace(stat_date=date(2026, 11, 2), unique_conversations=2),
            SimpleNamespace(stat_date=date(2026, 11, 2), unique_conversations=5),
        ]
    )
    env.audio.per_day = [
        {"date": "2026-11-01", "satisfaction": 80.0, "quality_of_service": 70.0, "resolution_rate": 60.0, "efficiency": 50.0},
        {"date": "2026-11-02", "satisfaction": 90.0, "quality_of_service": 85.0, "resolution_rate": 75.0, "efficiency": 65.0},
    ]
    result = await _call(_adapter(), "get_conversation_trend", NOVEMBER)
    assert result["days"] == [
        {"date": "2026-11-01", "conversations": 0, "satisfaction": 80.0, "quality_of_service": 70.0, "resolution_rate": 60.0, "efficiency": 50.0},
        {"date": "2026-11-02", "conversations": 7, "satisfaction": 90.0, "quality_of_service": 85.0, "resolution_rate": 75.0, "efficiency": 65.0},
        {"date": "2026-11-03", "conversations": 4, "satisfaction": None, "quality_of_service": None, "resolution_rate": None, "efficiency": None},
    ]


@pytest.mark.asyncio
async def test_llm_usage_exposes_only_the_filtered_summary_fields(env):
    result = await _call(_adapter(), "get_llm_usage", NOVEMBER)
    assert result["summary"]["total_cost_usd"] == 1.5
    assert result["summary"]["cost_is_partial"] is True
    assert "last_unpriced_at" not in result["summary"]
    assert "agent_studio_test_cost_usd" not in result["summary"]
    assert (result["group_by"], result["groups"]) == (None, [])
    assert [name for name, _ in env.usage.calls] == ["get_summary"]


@pytest.mark.asyncio
async def test_llm_usage_by_day_reads_the_timeseries(env):
    result = await _call(_adapter(), "get_llm_usage", {**NOVEMBER, "group_by": "day"})
    assert result["groups"] == [
        {"date": "2026-11-02", "cost_usd": 0.5, "total_tokens": 60, "calls": 2, "unpriced_calls": 0}
    ]
    assert [name for name, _ in env.usage.calls] == ["get_summary", "get_timeseries"]


@pytest.mark.asyncio
async def test_llm_usage_by_model_reads_the_breakdown(env):
    result = await _call(_adapter(), "get_llm_usage", {**NOVEMBER, "group_by": "model"})
    assert result["groups"] == [
        {"label": "Model one", "cost_usd": 1.5, "cost_is_partial": False, "total_tokens": 150, "calls": 4, "unpriced_calls": 0}
    ]
    assert env.usage.calls[-1] == ("get_breakdown", "model")


@pytest.mark.asyncio
async def test_llm_usage_turns_a_query_param_refusal_into_a_plain_sentence(env, monkeypatch):
    def refuse(**kwargs):
        raise HTTPException(status_code=400, detail="x")

    monkeypatch.setattr(builtin_tools, "LlmUsageQueryParams", refuse)
    with pytest.raises(BuiltinToolError) as raised:
        await _adapter().call_tool("get_llm_usage", NOVEMBER)
    assert str(raised.value) == "x"


@pytest.mark.asyncio
async def test_an_internal_failure_reaches_the_client_as_the_fixed_sentence(env):
    async def broken(**kwargs):
        raise RuntimeError('relation "x" does not exist')

    env.analytics.get_guardrail_totals = broken
    with pytest.raises(BuiltinToolError) as raised:
        await _adapter().call_tool("get_guardrail_events", NOVEMBER)
    assert str(raised.value) == UNEXPECTED_FAILURE


@pytest.mark.asyncio
async def test_guardrail_events_pass_through_with_the_activity_bounds(env):
    env.analytics.guardrails = SimpleNamespace(
        items=[SimpleNamespace(check_type="prompt_injection", blocked=2, flagged=1, errors=0)]
    )
    result = await _call(_adapter(), "get_guardrail_events", NOVEMBER)
    assert result["checks"] == [{"check": "prompt_injection", "blocked": 2, "flagged": 1, "errors": 0}]
    assert env.analytics.calls == [
        (
            "get_guardrail_totals",
            {
                "agent_id": None,
                "activity_from_datetime": datetime(2026, 11, 1, tzinfo=timezone.utc),
                "activity_to_datetime": datetime(2026, 12, 1, tzinfo=timezone.utc),
            },
        )
    ]


@pytest.mark.asyncio
async def test_a_failed_owner_lookup_keeps_the_workflow_tools_and_hides_its_sql(env):
    env.users.owner = RuntimeError("[SQL: SELECT users]")
    adapter = _adapter()
    with request_cycle_context({}):
        assert [tool.name for tool in await adapter.list_tools()] == ["summarise"]
        with pytest.raises(BuiltinToolError) as raised:
            await adapter.call_tool("list_agents", {})
        assert str(raised.value) == UNEXPECTED_FAILURE
        assert context.get("user_id") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions, listed, hidden",
    [
        (["read:dashboard"], [name for name in BUILTIN_NAMES if name != "get_reported_issues"], "get_reported_issues"),
        (["read:conversation"], ["get_reported_issues"], "list_agents"),
    ],
    ids=["dashboard-only", "conversation-only"],
)
async def test_a_tool_is_served_only_when_the_owner_holds_its_permission(env, permissions, listed, hidden):
    env.users.owner = _owner(permissions=permissions)
    adapter = _adapter()
    assert [tool.name for tool in await adapter.list_tools()] == ["summarise", *listed]
    with pytest.raises(ValueError) as raised:
        await adapter.call_tool(hidden, NOVEMBER)
    assert str(raised.value) == f"Tool '{hidden}' not found or not exposed by this server"
    assert not isinstance(raised.value, BuiltinToolError)
    assert env.issues.calls == [] and env.analytics.calls == []


@pytest.mark.asyncio
async def test_reported_issues_are_counted_by_status_and_category(env):
    env.statuses.statuses = [
        SimpleNamespace(key="open", label="Open", category=IssueStatusCategory.TODO, is_active=1),
        SimpleNamespace(key="in_progress", label="In Progress", category=IssueStatusCategory.IN_PROGRESS, is_active=1),
        SimpleNamespace(key="resolved", label="Resolved", category=IssueStatusCategory.DONE, is_active=1),
        SimpleNamespace(key="wont_fix", label="Won't Fix", category=IssueStatusCategory.DONE, is_active=0),
        SimpleNamespace(key="parked", label="Parked", category=IssueStatusCategory.TODO, is_active=0),
    ]
    env.issues.summary = SimpleNamespace(
        total=10,
        by_status={"open": 3, "in_progress": 0, "resolved": 2, "wont_fix": 0, "parked": 4, "legacy": 1},
    )
    result = await _call(_adapter(), "get_reported_issues", NOVEMBER)
    assert result == {
        "from_date": "2026-11-01",
        "to_date": "2026-11-30",
        "agent": None,
        "total": 10,
        "by_category": {"todo": 7, "in_progress": 0, "done": 2},
        "statuses": [
            {"key": "open", "label": "Open", "category": "todo", "count": 3},
            {"key": "in_progress", "label": "In Progress", "category": "in_progress", "count": 0},
            {"key": "resolved", "label": "Resolved", "category": "done", "count": 2},
            {"key": "parked", "label": "Parked", "category": "todo", "count": 4},
            {"key": "legacy", "label": "legacy", "category": None, "count": 1},
        ],
    }
    [sent] = env.issues.calls
    assert sent.from_date == date(2026, 11, 1)
    assert sent.to_date == datetime(2026, 11, 30, 23, 59, 59, 999999, tzinfo=timezone.utc)
    assert sent.agent_id is None and sent.search is None and sent.topic is None


@pytest.mark.asyncio
async def test_step_stats_map_the_breakdown_one_row_per_step_type(env):
    env.analytics.breakdown = SimpleNamespace(
        escalation_node_type="humanInTheLoopNode",
        items=[
            SimpleNamespace(
                node_type="llmModelNode",
                execution_count=40,
                failure_count=3,
                avg_execution_ms=812.4,
                total_execution_ms=32496.0,
            ),
            SimpleNamespace(
                node_type="routerNode", execution_count=10, failure_count=0, avg_execution_ms=None, total_execution_ms=None
            ),
        ],
    )
    result = await _call(_adapter(), "get_workflow_step_stats", {**NOVEMBER, "agent": "Support"})
    assert result["steps"] == [
        {"node_type": "llmModelNode", "executions": 40, "failures": 3, "failure_pct": 7.5, "avg_ms": 812, "total_ms": 32496},
        {"node_type": "routerNode", "executions": 10, "failures": 0, "failure_pct": 0.0, "avg_ms": None, "total_ms": None},
    ]
    assert result["escalation_node"] == "humanInTheLoopNode"
    assert env.analytics.calls[-1] == (
        "get_node_type_breakdown",
        {"agent_id": SUPPORT_ID, "from_date": date(2026, 11, 1), "to_date": date(2026, 11, 30)},
    )


@pytest.mark.asyncio
async def test_busy_hours_fold_into_seven_weekday_rows_read_in_the_zone(env):
    env.analytics.busy = [
        {"weekday": 1, "hour": 21, "count": 5},
        {"weekday": 1, "hour": 9, "count": 2},
        {"weekday": 7, "hour": 9, "count": 1},
    ]
    arguments = {"from_date": "2026-11-02", "to_date": "2026-11-15", "timezone": "America/New_York"}
    result = await _call(_adapter(), "get_busy_hours", arguments)
    assert result["timezone"] == "America/New_York"
    assert result["conversations"] == 8
    assert (result["by_hour"][9], result["by_hour"][21], sum(result["by_hour"])) == (3, 5, 8)
    weekdays = result["weekdays"]
    assert [row["weekday"] for row in weekdays] == WEEKDAY_NAMES
    assert (weekdays[0]["days_in_range"], weekdays[0]["conversations"], weekdays[0]["by_hour"][21]) == (2, 7, 5)
    assert weekdays[6]["by_hour"][9] == 1
    assert all(row["days_in_range"] == 2 and len(row["by_hour"]) == 24 for row in weekdays)
    assert env.analytics.calls == [
        (
            "get_busy_hours",
            {
                "from_datetime": datetime(2026, 11, 2, 5, tzinfo=timezone.utc),
                "to_datetime": datetime(2026, 11, 16, 5, tzinfo=timezone.utc),
                "zone": "America/New_York",
                "agent_id": None,
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments, previous, earlier_bounds",
    [
        (NOVEMBER, ("2026-10-02", "2026-10-31"), (datetime(2026, 10, 2, tzinfo=timezone.utc), datetime(2026, 11, 1, tzinfo=timezone.utc))),
        (
            {"from_date": "2026-11-01", "to_date": "2026-11-01"},
            ("2026-10-31", "2026-10-31"),
            (datetime(2026, 10, 31, tzinfo=timezone.utc), datetime(2026, 11, 1, tzinfo=timezone.utc)),
        ),
    ],
    ids=["month", "one-day"],
)
async def test_compare_adds_the_equally_long_range_right_before(env, arguments, previous, earlier_bounds):
    adapter = _adapter()
    result = await _call(adapter, "get_guardrail_events", {**arguments, "compare": True})
    assert (result["from_date"], result["to_date"]) == (arguments["from_date"], arguments["to_date"])
    assert set(result["previous"]) == {"from_date", "to_date", "agent", "checks"}
    assert (result["previous"]["from_date"], result["previous"]["to_date"]) == previous
    assert len(env.analytics.calls) == 2
    second = env.analytics.calls[1][1]
    assert (second["activity_from_datetime"], second["activity_to_datetime"]) == earlier_bounds

    for plain in ({**arguments, "compare": False}, arguments):
        env.analytics.calls.clear()
        assert "previous" not in await _call(adapter, "get_guardrail_events", plain)
        assert len(env.analytics.calls) == 1


@pytest.mark.asyncio
async def test_compare_reruns_the_call_with_its_other_arguments(env):
    arguments = {"from_date": "2026-11-02", "to_date": "2026-11-15", "timezone": "America/New_York", "compare": True}
    result = await _call(_adapter(), "get_busy_hours", arguments)
    reads = [kwargs for name, kwargs in env.analytics.calls if name == "get_busy_hours"]
    assert len(reads) == 2
    assert [read["zone"] for read in reads] == ["America/New_York", "America/New_York"]
    assert reads[1]["from_datetime"] == datetime(2026, 10, 19, 4, tzinfo=timezone.utc)
    assert reads[1]["to_datetime"] == datetime(2026, 11, 2, 5, tzinfo=timezone.utc)
    assert result["previous"]["timezone"] == "America/New_York"
