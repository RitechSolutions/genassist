"""Unit tests for agent response log persistence"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.api.v1.routes import conversations as conversation_routes
from app.repositories.agent_response_log import AgentResponseLogRepository
from app.services.agent_response_log import AgentResponseLogService


@pytest.fixture(autouse=True)
def _plain_model(monkeypatch):

    class PlainLog:
        def __init__(self, **fields):
            self.__dict__.update(fields)

    monkeypatch.setattr("app.repositories.agent_response_log.AgentResponseLogModel", PlainLog)


class FakeSavepoint:

    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        self.session.savepoints_opened += 1
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.session.savepoints_rolled_back += 1
        else:
            self.session.savepoints_released += 1
        return False


class FakeSession:
    def __init__(self, flush_error=None):
        self.flush_error = flush_error
        self.added = []
        self.committed = 0
        self.rolled_back = 0
        self.savepoints_opened = 0
        self.savepoints_released = 0
        self.savepoints_rolled_back = 0

    def begin_nested(self):
        return FakeSavepoint(self)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        if self.flush_error is not None:
            raise self.flush_error

    async def commit(self):
        self.committed += 1

    async def rollback(self):
        self.rolled_back += 1

    async def refresh(self, obj):
        return obj


def _integrity_error():
    return IntegrityError("INSERT ...", {}, Exception("duplicate key value"))


async def _log(session, execution_id="exec-1"):
    repo = AgentResponseLogRepository(db=session)
    return await repo.log_response(
        conversation_id=uuid4(),
        transcript_message_id=uuid4(),
        raw_response={"message": "hi"},
        input_tokens=10,
        output_tokens=5,
        total_tokens=15,
        cost_usd=0.001,
        workflow_execution_id=execution_id,
    )


class TestLogResponse:
    @pytest.mark.asyncio
    async def test_writes_inside_a_savepoint_and_defers_commit_to_boundary(self):
        session = FakeSession()
        entry = await _log(session)

        assert session.savepoints_opened == 1
        assert session.savepoints_released == 1
        # Repositories flush inside the savepoint; the request/task transaction
        # boundary owns the commit, so the repo itself never commits.
        assert session.committed == 0
        assert entry.workflow_execution_id == "exec-1"
        assert entry.total_tokens == 15

    @pytest.mark.asyncio
    async def test_duplicate_execution_raises_to_the_caller(self):
        session = FakeSession(flush_error=_integrity_error())

        with pytest.raises(IntegrityError):
            await _log(session)

        assert session.savepoints_opened == 1
        assert session.savepoints_rolled_back == 1

    @pytest.mark.asyncio
    async def test_duplicate_never_commits_the_outer_transaction(self):
        session = FakeSession(flush_error=_integrity_error())

        with pytest.raises(IntegrityError):
            await _log(session)

        assert session.committed == 0

    @pytest.mark.asyncio
    async def test_the_violation_surfaces_from_the_flush_not_the_commit(self):
        session = FakeSession(flush_error=_integrity_error())
        session.commit = AsyncMock()

        with pytest.raises(IntegrityError):
            await _log(session)

        session.commit.assert_not_awaited()


class TestSessionStaysUsable:
    @pytest.mark.asyncio
    async def test_reads_still_work_after_a_swallowed_duplicate(self):
        session = FakeSession(flush_error=_integrity_error())
        session.execute = AsyncMock(return_value=MagicMock())

        try:
            await _log(session)
        except IntegrityError:
            pass

        await session.execute("SELECT 1")
        session.execute.assert_awaited_once()
        assert session.rolled_back == 0


class TestLogResponseSummary:
    @pytest.mark.asyncio
    async def test_a_summary_lands_on_the_written_row(self):
        session = FakeSession()
        repo = AgentResponseLogRepository(db=session)

        await repo.log_response(
            conversation_id=uuid4(),
            transcript_message_id=uuid4(),
            raw_response={"message": "hi"},
            summary={"status": "success", "tool_calls": [{"name": "order_lookup", "status": "succeeded"}]},
        )

        row = session.added[0]
        assert row.status == "success"
        assert row.tool_calls == [{"name": "order_lookup", "status": "succeeded"}]


class FakeRepo:
    def __init__(self):
        self.calls = []

    async def log_response(self, **fields):
        self.calls.append(fields)
        return fields


def _traced_reply():
    return {
        "status": "success",
        "failed_nodes": [],
        "row_agent_response": {
            "state": {
                "time_taken": 6212,
                "execution_start_time": 1000,
                "nodeExecutionStatus": {
                    "agent": {"name": "Shop Desk", "type": "agentNode", "status": "success", "time_taken": 6182},
                },
            },
            "tool_events": [],
        },
    }


async def _log_for_message(repo, response_time_ms):
    service = AgentResponseLogService(repo=repo)
    await service.log_response_for_message(
        conversation_id=uuid4(),
        transcript_message_id=uuid4(),
        agent_response=_traced_reply(),
        response_time_ms=response_time_ms,
    )
    return repo.calls[0]["summary"]


class TestLogResponseForMessage:
    @pytest.mark.asyncio
    async def test_the_measured_wait_replaces_the_workflow_time(self):
        summary = await _log_for_message(FakeRepo(), 2500)

        assert summary["status"] == "success"
        assert summary["step_count"] == 1
        assert summary["response_time_ms"] == 2500

    @pytest.mark.asyncio
    async def test_no_measured_wait_stores_none(self):
        summary = await _log_for_message(FakeRepo(), None)

        assert summary["response_time_ms"] is None

    @pytest.mark.asyncio
    async def test_a_summariser_error_still_writes_the_trace(self, monkeypatch):
        def broken(agent_response):
            raise ValueError("unexpected shape")

        monkeypatch.setattr("app.services.agent_response_log.summarize_reply", broken)
        repo = FakeRepo()

        summary = await _log_for_message(repo, 2500)

        assert summary == {"response_time_ms": 2500}
        assert repo.calls[0]["raw_response"]["status"] == "success"


MESSAGE_ID = uuid4()
STORED = {
    "transcript_message_id": MESSAGE_ID,
    "input_tokens": 10,
    "output_tokens": 5,
    "total_tokens": 15,
    "cost_usd": 0.001,
    "status": None,
    "response_time_ms": None,
    "step_count": None,
    "slowest_step": None,
    "failed_steps": None,
    "tool_calls": None,
    "knowledge_articles": None,
    "unsummarised_raw_response": None,
}


class FakeSummaryRepo:
    def __init__(self, *rows):
        self.rows = rows

    async def get_reply_summary_rows(self, conversation_id):
        return list(self.rows)


async def _summaries(*rows):
    service = AgentResponseLogService(repo=FakeSummaryRepo(*rows))
    return [summary.model_dump() for summary in await service.get_reply_summaries(uuid4())]


class TestGetReplySummaries:
    @pytest.mark.asyncio
    async def test_a_summarised_row_comes_back_as_stored(self):
        row = {
            **STORED,
            "status": "failed",
            "response_time_ms": 2500,
            "step_count": 3,
            "slowest_step": {"name": "Order agent", "ms": 2100},
            "failed_steps": ["Order agent"],
            "tool_calls": [{"name": "update_address", "status": "failed"}],
            "knowledge_articles": 2,
        }

        [summary] = await _summaries(row)

        assert summary == {
            "transcript_message_id": MESSAGE_ID,
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "cost_usd": 0.001,
            "status": "failed",
            "response_time_ms": 2500,
            "step_count": 3,
            "slowest_step": {"name": "Order agent", "ms": 2100},
            "failed_steps": ["Order agent"],
            "tool_calls": [{"name": "update_address", "status": "failed"}],
            "knowledge_articles": 2,
        }

    @pytest.mark.asyncio
    async def test_an_older_row_is_summarised_from_its_trace(self):
        row = {**STORED, "unsummarised_raw_response": json.dumps(_traced_reply())}

        [summary] = await _summaries(row)

        assert summary["status"] == "success"
        assert summary["step_count"] == 1
        assert summary["response_time_ms"] == 6212
        assert summary["total_tokens"] == 15

    @pytest.mark.asyncio
    async def test_a_stored_value_wins_over_the_trace(self):
        row = {**STORED, "response_time_ms": 2500, "unsummarised_raw_response": json.dumps(_traced_reply())}

        [summary] = await _summaries(row)

        assert summary["status"] == "success"
        assert summary["response_time_ms"] == 2500

    @pytest.mark.asyncio
    async def test_a_broken_trace_keeps_tokens_and_leaves_the_summary_empty(self):
        row = {**STORED, "unsummarised_raw_response": "{not json"}

        [summary] = await _summaries(row)

        assert summary["cost_usd"] == 0.001
        assert summary["status"] is None
        assert summary["failed_steps"] is None


class FakeTraceRepo:
    def __init__(self, log):
        self.log = log

    async def get_by_transcript_message_id(self, transcript_message_id):
        return self.log


async def _served_trace(raw_response, **columns):
    log = SimpleNamespace(
        **{
            "id": uuid4(),
            "conversation_id": uuid4(),
            "transcript_message_id": MESSAGE_ID,
            "raw_response": raw_response,
            "logged_at": None,
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "cost_usd": None,
            "status": None,
            "failed_steps": None,
            "tool_calls": None,
            **columns,
        }
    )
    return await conversation_routes.get_agent_response_log_by_message(
        MESSAGE_ID,
        agent_response_log_service=AgentResponseLogService(repo=FakeTraceRepo(log)),
        conversations_service=MagicMock(is_conversation_visible=AsyncMock(return_value=True)),
    )


def _failed_reply():
    reply = _traced_reply()
    reply["status"] = "failed"
    reply["failed_nodes"] = [{"node_id": "agent", "name": "Shop Desk"}]
    reply["row_agent_response"]["tool_events"] = [{"tool_name": "order_lookup", "status": "failed"}]
    return reply


class TestReplyTrace:
    @pytest.mark.asyncio
    async def test_a_summarised_reply_is_served_with_its_stored_status(self):
        served = await _served_trace(
            json.dumps(_traced_reply()),
            status="failed",
            failed_steps=["Order agent"],
            tool_calls=[{"name": "update_address", "status": "failed"}],
        )

        assert served["status"] == "failed"
        assert served["failed_steps"] == ["Order agent"]
        assert served["tool_calls"] == [{"name": "update_address", "status": "failed"}]

    @pytest.mark.asyncio
    async def test_an_older_reply_is_served_with_the_status_read_from_its_trace(self):
        served = await _served_trace(json.dumps(_failed_reply()))

        assert served["status"] == "failed"
        assert served["failed_steps"] == ["Shop Desk"]
        assert served["tool_calls"] == [{"name": "order_lookup", "status": "failed"}]

    @pytest.mark.asyncio
    async def test_a_broken_older_trace_is_served_without_a_status(self):
        served = await _served_trace("{not json")

        assert served["raw_response"] == "{not json"
        assert served["status"] is None
        assert served["failed_steps"] is None
        assert served["tool_calls"] is None
