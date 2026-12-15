from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

import app.api.v1.routes  # noqa: F401
from app.core.utils.enums.conversation_status_enum import ConversationStatus
from app.schemas.conversation_transcript import InProgConvTranscrUpdate
from app.services.agent_config import AgentConfigService
from app.services.agent_response_log import AgentResponseLogService
from app.services.conversations import ConversationService
from app.use_cases import chat_as_client_use_case as use_case

CONVERSATION_ID = UUID("0199e3a0-0000-7000-8000-000000000001")
USER_ID = UUID("0199e3a0-0000-7000-8000-000000000002")
REPLY_ID = UUID("0199e3a0-0000-7000-8000-000000000003")


class _TraceWritten(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("live_voice, expected", [(False, 2500), (True, None)], ids=["chat", "live voice"])
async def test_the_wait_measured_around_the_turn_reaches_the_trace_writer(monkeypatch, live_voice, expected):
    agent = SimpleNamespace(id="agent-1", workflow_id="workflow-1", workflow={"nodes": []})
    conversation = SimpleNamespace(
        status=ConversationStatus.IN_PROGRESS.value,
        created_at=use_case.datetime.now(use_case.timezone.utc),
        in_progress_hostility_score=0,
    )
    updated = MagicMock(id=CONVERSATION_ID, messages=[MagicMock(id=REPLY_ID)])
    log_service = SimpleNamespace(log_response_for_message=AsyncMock())

    def broadcast(**kwargs):
        raise _TraceWritten

    services = {
        ConversationService: SimpleNamespace(
            get_conversation_by_id=AsyncMock(return_value=conversation),
            update_in_progress_conversation=AsyncMock(return_value=updated),
        ),
        AgentConfigService: SimpleNamespace(get_by_user_id=AsyncMock(return_value=agent)),
        AgentResponseLogService: log_service,
        use_case.SocketConnectionManager: SimpleNamespace(broadcast=broadcast),
    }
    clock = iter([10.0, 12.5])

    monkeypatch.setattr(use_case, "injector", SimpleNamespace(get=lambda cls: services.get(cls, MagicMock())))
    monkeypatch.setattr(use_case, "send_message_to_socket", AsyncMock())
    monkeypatch.setattr(use_case, "release_idle_connection", AsyncMock())
    monkeypatch.setattr(use_case, "run_query_agent_logic", AsyncMock(return_value={"status": "success", "response": "Hello"}))
    monkeypatch.setattr(use_case, "spawn", MagicMock())
    update_stats = MagicMock()
    monkeypatch.setattr(use_case, "update_stats_incrementally", update_stats)
    monkeypatch.setattr(use_case._pii_redactor, "redact", lambda text: text)
    monkeypatch.setattr(use_case, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    update = InProgConvTranscrUpdate(messages=[{"start_time": 0, "end_time": 0, "speaker": "customer", "text": "hi"}])

    with pytest.raises(_TraceWritten):
        await use_case.process_conversation_update_with_agent(
            CONVERSATION_ID, update, "tenant", USER_ID, live_voice=live_voice
        )

    assert log_service.log_response_for_message.await_args.kwargs["response_time_ms"] == expected
    assert update_stats.call_args.kwargs["response_time_ms"] == expected
