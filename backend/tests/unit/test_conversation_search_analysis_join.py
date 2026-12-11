"""Regression tests: conversation search combined with filters that join the analysis table"""

import re

import pytest
from sqlalchemy.dialects import postgresql

# Register every mapper before a statement is compiled.
import app.db.models  # noqa: F401
import app.db.models.test_suite  # noqa: F401
from app.core.utils.enums.sentiment_enum import Sentiment
from app.core.utils.enums.sort_field_enum import SortField
from app.repositories.conversations_read import ANALYSIS_SCORE_FIELDS, ConversationReadRepository
from app.schemas.filter import ConversationFilter


class _Result:
    def unique(self):
        return self

    def scalars(self):
        return self

    def all(self):
        return []

    def scalar_one(self):
        return 0


class CapturingDb:

    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result()


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def _repo():
    db = CapturingDb()
    return ConversationReadRepository(db), db


def _filter(**values) -> ConversationFilter:
    # The list fields default to FastAPI Query objects that only resolve under Depends().
    return ConversationFilter(
        **{"conversation_status": None, "conversation_topics": None, "conversation_subtopics": None, **values}
    )


async def _list(repo, conversation_filter):
    return await repo.fetch_conversations_with_relations(conversation_filter, include_messages=False)


async def _count(repo, conversation_filter):
    return await repo.count_conversations(conversation_filter)


def _assert_correlated_exists(sql: str, table: str):
    """The EXISTS keeps its own FROM and is tied to the outer conversation row"""
    correlation = rf"(conversations\.id = {table}\.conversation_id|{table}\.conversation_id = conversations\.id)"
    pattern = rf"EXISTS \(SELECT [^()]*?\s+FROM {table}\s+WHERE {correlation}"
    assert re.search(pattern, sql), sql


SENTIMENT_FILTER = {
    "sentiment": Sentiment.NEGATIVE,
    "hostility_positive_max": 3,
    "hostility_neutral_max": 6,
}

ANALYSIS_JOIN_FILTERS = [
    pytest.param(SENTIMENT_FILTER, id="sentiment"),
    *[
        pytest.param({f"{field}_min": 2, f"{field}_max": 8}, id=f"{field}-range")
        for field in sorted(ANALYSIS_SCORE_FIELDS)
    ],
    *[
        pytest.param({"order_by": SortField(field)}, id=f"order-by-{field}")
        for field in sorted(ANALYSIS_SCORE_FIELDS)
    ],
]

REPOSITORY_CALLS = [pytest.param(_list, id="list"), pytest.param(_count, id="count")]


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_call", REPOSITORY_CALLS)
@pytest.mark.parametrize("analysis_filter", ANALYSIS_JOIN_FILTERS)
async def test_search_with_analysis_join_keeps_correlated_subquery(repository_call, analysis_filter):
    repo, db = _repo()

    await repository_call(repo, _filter(search="refund", **analysis_filter))

    sql = _sql(db.statements[0])
    assert "LEFT OUTER JOIN conversation_analysis" in sql
    _assert_correlated_exists(sql, "conversation_analysis")


@pytest.mark.asyncio
async def test_email_with_analysis_join_keeps_correlated_subquery():
    repo, db = _repo()

    await _list(repo, _filter(email="customer@example.com", **SENTIMENT_FILTER))

    sql = _sql(db.statements[0])
    assert "LEFT OUTER JOIN conversation_analysis" in sql
    _assert_correlated_exists(sql, "transcript_messages")


@pytest.mark.asyncio
async def test_search_alone_keeps_correlated_subqueries():
    repo, db = _repo()

    await _list(repo, _filter(search="refund"))

    sql = _sql(db.statements[0])
    assert "LEFT OUTER JOIN conversation_analysis" not in sql
    _assert_correlated_exists(sql, "conversation_analysis")
    _assert_correlated_exists(sql, "transcript_messages")


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_call", REPOSITORY_CALLS)
async def test_topic_filters_match_free_strings(repository_call):
    repo, db = _repo()

    await repository_call(repo, _filter(conversation_topics=["Technical Support"], conversation_subtopics=["Login"]))

    sql = str(db.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "lower(trim(conversation_analysis.topic)) IN ('technical support')" in sql
    assert "lower(trim(conversations.topic)) IN ('technical support')" in sql
    assert "lower(trim(conversation_analysis.subtopic)) IN ('login')" in sql
    assert "conversations.subtopic" not in sql


REPLY_FILTERS = [
    pytest.param({"failed_step": True}, "EXISTS (SELECT agent_response_logs.id", id="failed"),
    pytest.param({"tool": "look_up_order", "tool_failed": True}, "EXISTS (SELECT agent_response_logs.id", id="tool"),
    pytest.param({"tool_failed": True}, "EXISTS (SELECT agent_response_logs.id", id="any-failed-tool"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_call", REPOSITORY_CALLS)
@pytest.mark.parametrize("reply_filter,subquery_start", REPLY_FILTERS)
async def test_reply_filters_are_correlated_and_keep_literal_predicates(repository_call, reply_filter, subquery_start):
    repo, db = _repo()

    await repository_call(repo, _filter(**reply_filter))

    sql = _sql(db.statements[0])
    correlation = r"(conversations\.id = agent_response_logs\.conversation_id|agent_response_logs\.conversation_id = conversations\.id)"
    pattern = rf"{re.escape(subquery_start)}[^()]*?\s+FROM agent_response_logs\s+WHERE {correlation}"
    assert re.search(pattern, sql), sql
    assert "agent_response_logs.is_deleted = 0" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_call", REPOSITORY_CALLS)
async def test_failed_reply_filter_keeps_index_predicate_literals(repository_call):
    repo, db = _repo()

    await repository_call(repo, _filter(failed_step=True))

    sql = _sql(db.statements[0])
    assert "agent_response_logs.status = 'failed'" in sql
    assert "'[]'::jsonb" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_call", REPOSITORY_CALLS)
async def test_no_reply_filter_leaves_reply_logs_out(repository_call):
    repo, db = _repo()

    await repository_call(repo, _filter(tool=""))

    assert "agent_response_logs" not in _sql(db.statements[0])


@pytest.mark.asyncio
async def test_reply_sort_stays_out_of_the_count():
    repo, db = _repo()
    conversation_filter = _filter(order_by=SortField.SLOWEST_REPLY)

    await _list(repo, conversation_filter)
    await _count(repo, conversation_filter)

    list_sql, count_sql = _sql(db.statements[0]), _sql(db.statements[1])
    assert "ORDER BY (SELECT max(agent_response_logs.response_time_ms)" in list_sql
    assert "NULLS LAST" in list_sql
    assert "agent_response_logs" not in count_sql
