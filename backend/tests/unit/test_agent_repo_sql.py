"""The statement that decides whether a caller's user belongs to an agent"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql
from starlette_context import context, request_cycle_context

import app.db.models  # noqa: F401 - registers mappers for ORM compilation
from app.db.events.group_scope import _group_scope_filter
from app.db.events.soft_delete import _soft_delete_filter
from app.repositories.agent import AgentRepository

USER = UUID("0199e3a0-0000-7000-8000-0000000000a3")


async def _lookup(row):
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(first=MagicMock(return_value=row)))
    found = await AgentRepository(db=db).is_agent_user(USER)
    return found, db.execute.await_args.args[0]


def _sql_for_a_non_admin_caller(statement, execution_options):
    state = SimpleNamespace(is_select=True, execution_options=execution_options, statement=statement)
    with request_cycle_context():
        context["user_id"] = USER
        context["group_id"] = None
        context["supervised_group_ids"] = []
        context["user_roles"] = []
        _soft_delete_filter(state)
        _group_scope_filter(state)
    return str(state.statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
@pytest.mark.parametrize("row, expected", [((USER,), True), (None, False)], ids=["an agent row", "no agent row"])
async def test_a_user_is_an_agent_user_only_when_an_agent_row_matches(row, expected):
    found, _ = await _lookup(row)

    assert found is expected


@pytest.mark.asyncio
async def test_the_lookup_sees_deleted_agents_and_agents_outside_the_callers_group():
    _, statement = await _lookup(None)

    sql = _sql_for_a_non_admin_caller(statement, dict(statement.get_execution_options()))

    assert f"operators.user_id = '{USER}'" in sql
    assert "is_deleted" not in sql
    assert "created_by" not in sql


@pytest.mark.asyncio
async def test_without_its_flags_the_listeners_would_hide_those_agents():
    _, statement = await _lookup(None)

    sql = _sql_for_a_non_admin_caller(statement, {})

    assert "agents.is_deleted = 0" in sql
    assert f"agents.created_by = '{USER}'" in sql
