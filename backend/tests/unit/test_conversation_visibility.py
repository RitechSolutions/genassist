from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from sqlalchemy.dialects import postgresql
from starlette_context import context, request_cycle_context

import app.db.models  # noqa: F401
import app.db.models.test_suite  # noqa: F401
from app.api.v1.routes import conversations as conversation_routes
from app.auth.dependencies import auth
from app.auth.dependencies_conversations import require_visible_conversation
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.events.group_scope import _group_scope_filter
from app.db.events.soft_delete import _soft_delete_filter
from app.repositories.conversations import ConversationRepository
from app.services.conversations import ConversationService

GROUP_A, GROUP_B = uuid4(), uuid4()


@contextmanager
def caller(*, auth_mode, group_id, roles=("operator",)):
    with request_cycle_context():
        context["auth_mode"] = auth_mode
        context["user_id"] = uuid4()
        context["group_id"] = group_id
        context["supervised_group_ids"] = []
        context["user_roles"] = [SimpleNamespace(name=role) for role in roles]
        yield


class CapturingSession:
    def __init__(self, found=True):
        self.statements = []
        self.found = found

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        result = MagicMock()
        result.scalar_one_or_none.return_value = uuid4() if self.found else None
        result.scalars.return_value.first.return_value = None
        return result


def _service(session) -> ConversationService:
    return ConversationService(
        operator_statistics_service=MagicMock(),
        conversation_repo=ConversationRepository(session),
        conversation_read_repo=AsyncMock(),
        transcript_message_repo=AsyncMock(),
        audit_log_repo=AsyncMock(),
        recordings_repo=AsyncMock(),
        conversation_read_receipt_repo=AsyncMock(),
        thread_rag=AsyncMock(),
        gpt_kpi_analyzer_service=MagicMock(),
        conversation_analysis_service=MagicMock(),
        llm_analyst_service=MagicMock(),
    )


def _where_as_executed(stmt) -> str:
    state = SimpleNamespace(is_select=True, execution_options=dict(stmt.get_execution_options()), statement=stmt)
    _soft_delete_filter(state)
    _group_scope_filter(state)
    sql = str(state.statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    return sql.split("\nWHERE ", 1)[1]


async def _visibility_where(conversation_id) -> str:
    session = CapturingSession()
    await _service(session).is_conversation_visible(conversation_id)
    return _where_as_executed(session.statements[0])


@pytest.mark.asyncio
async def test_a_staff_user_sees_only_live_conversations_of_their_group():
    conversation_id = uuid4()
    with caller(auth_mode="token", group_id=GROUP_B):
        where = await _visibility_where(conversation_id)

    assert f"conversations.id = '{conversation_id}'" in where
    assert "conversations.is_deleted = 0" in where
    assert f"conversations.group_id = '{GROUP_B}'" in where


@pytest.mark.asyncio
async def test_an_api_key_reads_across_groups_but_not_deleted_conversations():
    conversation_id = uuid4()
    with caller(auth_mode="api_key", group_id=GROUP_A):
        where = await _visibility_where(conversation_id)

    assert where == f"conversations.id = '{conversation_id}' AND conversations.is_deleted = 0"


@pytest.mark.asyncio
async def test_an_admin_sees_every_live_conversation():
    conversation_id = uuid4()
    with caller(auth_mode="token", group_id=GROUP_A, roles=("admin",)):
        where = await _visibility_where(conversation_id)

    assert where == f"conversations.id = '{conversation_id}' AND conversations.is_deleted = 0"


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_mode", ["guest_token", None])
async def test_any_other_sign_in_is_limited_to_its_group(auth_mode):
    with caller(auth_mode=auth_mode, group_id=GROUP_B):
        where = await _visibility_where(uuid4())

    assert f"conversations.group_id = '{GROUP_B}'" in where


@pytest.mark.asyncio
@pytest.mark.parametrize("found", [True, False])
async def test_visibility_is_whether_the_read_found_a_row(found):
    with caller(auth_mode="token", group_id=GROUP_B):
        visible = await _service(CapturingSession(found=found)).is_conversation_visible(uuid4())

    assert visible is found


@pytest.mark.asyncio
async def test_a_conversation_out_of_sight_answers_not_found():
    service = AsyncMock(spec=ConversationService)
    service.is_conversation_visible.return_value = False

    with pytest.raises(AppException) as exc:
        await require_visible_conversation(uuid4(), conversation_service=service)

    assert exc.value.status_code == 404
    assert exc.value.error_key == ErrorKey.CONVERSATION_NOT_FOUND


@pytest.mark.asyncio
async def test_a_visible_conversation_passes():
    service = AsyncMock(spec=ConversationService)
    service.is_conversation_visible.return_value = True

    assert await require_visible_conversation(uuid4(), conversation_service=service) is None


def test_by_id_reads_check_visibility_after_sign_in():
    checks = {
        route.path: [depends.dependency for depends in route.dependencies]
        for route in conversation_routes.router.routes
        if isinstance(route, APIRoute) and "GET" in route.methods
    }
    for path in ("/{conversation_id}", "/{conversation_id}/agent-response-logs", "/{conversation_id}/guardrail-events"):
        calls = checks[path]
        assert auth in calls[: calls.index(require_visible_conversation)], path


@pytest.mark.asyncio
@pytest.mark.parametrize("visible", [True, False])
async def test_a_reply_trace_is_served_only_for_a_visible_conversation(visible):
    conversation_id = uuid4()
    log = SimpleNamespace(
        id=uuid4(), conversation_id=conversation_id, transcript_message_id=uuid4(), raw_response="{}",
        logged_at=None, input_tokens=1, output_tokens=2, total_tokens=3, cost_usd=None,
    )
    logs = MagicMock(get_log_for_message=AsyncMock(return_value=log))
    conversations = MagicMock(is_conversation_visible=AsyncMock(return_value=visible))

    call = conversation_routes.get_agent_response_log_by_message(
        log.transcript_message_id, agent_response_log_service=logs, conversations_service=conversations
    )
    if visible:
        assert (await call)["conversation_id"] == str(conversation_id)
    else:
        with pytest.raises(AppException) as exc:
            await call
        assert exc.value.status_code == 404
        assert exc.value.error_key == ErrorKey.MESSAGE_NOT_FOUND
    conversations.is_conversation_visible.assert_awaited_once_with(conversation_id)


@pytest.mark.asyncio
async def test_the_chat_lookup_still_skips_group_scope():
    session = CapturingSession()
    conversation_id = uuid4()
    with caller(auth_mode="token", group_id=GROUP_B):
        await ConversationRepository(session).fetch_conversation_by_id(conversation_id)
        where = _where_as_executed(session.statements[0])

    assert where == f"conversations.id = '{conversation_id}' AND conversations.is_deleted = 0"
