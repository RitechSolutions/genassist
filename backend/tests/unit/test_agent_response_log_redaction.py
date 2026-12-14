from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

import app.db.models  # noqa: F401
import app.db.models.test_suite  # noqa: F401
from app.repositories.agent_response_log import AgentResponseLogRepository


class CapturingSession:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.statements = []
        self.add = MagicMock()
        self.flush = AsyncMock()

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return MagicMock(all=MagicMock(return_value=self.rows))


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_raw_responses_are_read_as_columns_keyed_by_log_id():
    conversation_id, first, second = uuid4(), uuid4(), uuid4()
    session = CapturingSession(rows=[(first, '{"a": 1}'), (second, "plain")])

    found = await AgentResponseLogRepository(session).get_raw_responses_by_conversation(conversation_id)

    assert found == {first: '{"a": 1}', second: "plain"}
    sql = _sql(session.statements[0])
    assert sql.startswith("SELECT agent_response_logs.id, agent_response_logs.raw_response \nFROM agent_response_logs")
    assert "JOIN" not in sql
    assert f"agent_response_logs.conversation_id = '{conversation_id}'" in sql


@pytest.mark.asyncio
async def test_a_redacted_trace_is_written_with_one_update_and_no_loaded_row():
    log_id = uuid4()
    session = CapturingSession()

    await AgentResponseLogRepository(session).update_raw_response(log_id, '{"output": "[EMAIL]"}')

    sql = _sql(session.statements[0])
    assert sql.startswith("UPDATE agent_response_logs SET ")
    assert "raw_response='{\"output\": \"[EMAIL]\"}'" in sql
    assert sql.endswith(f"WHERE agent_response_logs.id = '{log_id}'")
    assert len(session.statements) == 1
    session.add.assert_not_called()
