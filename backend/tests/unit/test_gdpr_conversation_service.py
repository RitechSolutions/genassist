"""Unit tests for ``ConversationService.gdpr_delete_conversation``.

These tests exercise the three GDPR delete modes (``soft``, ``anonymize``,
``hard``) against a mocked ``ConversationRepository`` so they can run fast
without a database. The goal is to validate:

- the right repository operations are called,
- the PII namespace inside ``custom_attributes`` is scrubbed in soft/anonymize,
- ``pii_redacted_at`` is stamped only in anonymize,
- transcript message text is redacted only in anonymize,
- the service raises ``CONVERSATION_NOT_FOUND`` if the conversation is missing.

Email-search filter behavior at the repository level is covered by an
integration-style assertion that constructs a ``ConversationFilter`` with the
new ``email`` parameter and verifies the schema accepts it; the actual JSONB
SQL is exercised by full-stack tests when a Postgres database is available.
"""

import json
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import pytest

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.enums.gdpr_delete_mode_enum import GdprDeleteMode
from app.repositories.agent_response_log import AgentResponseLogRepository
from app.repositories.conversations import ConversationRepository
from app.repositories.transcript_message import TranscriptMessageRepository
from app.schemas.filter import ConversationFilter
from app.services.conversations import ConversationService


def _build_service(conversation_repo, transcript_repo=None, raw_responses=None):
    """Construct a ``ConversationService`` with mocked collaborators.

    The service has several collaborators that are unrelated to the GDPR path
    (operator stats, KPI analyzer, conversation analysis service, llm
    analyst service). They're stubbed with ``MagicMock`` because the GDPR
    code path never touches them.
    """
    agent_response_log_repo = AsyncMock(spec=AgentResponseLogRepository)
    agent_response_log_repo.get_raw_responses_by_conversation.return_value = raw_responses or {}
    return ConversationService(
        operator_statistics_service=MagicMock(),
        conversation_repo=conversation_repo,
        conversation_read_repo=AsyncMock(),
        transcript_message_repo=transcript_repo or AsyncMock(spec=TranscriptMessageRepository),
        audit_log_repo=AsyncMock(),
        recordings_repo=AsyncMock(),
        conversation_read_receipt_repo=AsyncMock(),
        thread_rag=AsyncMock(),
        gpt_kpi_analyzer_service=MagicMock(),
        conversation_analysis_service=MagicMock(),
        llm_analyst_service=MagicMock(),
        agent_response_log_repo=agent_response_log_repo,
    )


def _build_conversation(*, with_messages=False, custom_attributes=None):
    conversation = MagicMock()
    conversation.id = uuid4()
    conversation.is_deleted = 0
    # Real string/None fields the File Manager attachment sweep reads, so its regex
    # scan doesn't choke on a bare MagicMock.
    conversation.transcription = None
    conversation.recording_id = None
    conversation.custom_attributes = custom_attributes or {
        "region": "EU",
        "pii": {
            "requester_email": "user@example.com",
            "requester_name": "User Example",
        },
    }
    conversation.pii_redacted_at = None
    conversation.feedback = "user@example.com left a complaint"
    conversation.negative_reason = None
    if with_messages:
        msg1 = MagicMock()
        msg1.text = "Please contact me at user@example.com or call 555-123-4567."
        msg2 = MagicMock()
        msg2.text = "Thanks, your SSN 123-45-6789 has been received."
        conversation.messages = [msg1, msg2]
    else:
        conversation.messages = []
    return conversation


@pytest.fixture
def mock_repository():
    repo = AsyncMock(spec=ConversationRepository)
    return repo


@pytest.mark.asyncio
async def test_gdpr_delete_conversation_not_found_raises(mock_repository):
    mock_repository.fetch_conversation_by_id.return_value = None
    service = _build_service(mock_repository)

    with pytest.raises(AppException) as exc_info:
        await service.gdpr_delete_conversation(uuid4(), GdprDeleteMode.SOFT)

    assert exc_info.value.error_key == ErrorKey.CONVERSATION_NOT_FOUND


@pytest.mark.asyncio
async def test_gdpr_delete_conversation_soft_scrubs_pii_and_flags_deleted(mock_repository):
    conversation = _build_conversation()
    mock_repository.fetch_conversation_by_id.return_value = conversation
    service = _build_service(mock_repository)

    result = await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.SOFT)

    assert result["mode"] == "soft"
    assert conversation.is_deleted == 1
    assert "pii" not in (conversation.custom_attributes or {})
    assert conversation.custom_attributes == {"region": "EU"}
    mock_repository.update_conversation.assert_awaited_once_with(conversation)
    mock_repository.delete_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_gdpr_delete_conversation_anonymize_redacts_messages_and_stamps_timestamp(
    mock_repository,
):
    conversation = _build_conversation(with_messages=True)
    mock_repository.fetch_conversation_by_id.return_value = conversation
    transcript_repo = AsyncMock(spec=TranscriptMessageRepository)
    note = MagicMock(body="Customer user@example.com is still charged")
    transcript_repo.get_issue_notes_by_conversation_id.return_value = [note]
    service = _build_service(mock_repository, transcript_repo)

    result = await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.ANONYMIZE)

    assert result["mode"] == "anonymize"
    assert "user@example.com" not in note.body
    assert conversation.is_deleted == 0
    assert "pii" not in (conversation.custom_attributes or {})
    assert conversation.pii_redacted_at is not None
    assert "user@example.com" not in conversation.feedback
    for message in conversation.messages:
        assert "user@example.com" not in message.text
        assert "123-45-6789" not in message.text
    mock_repository.update_conversation.assert_awaited_once_with(conversation)
    mock_repository.delete_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_gdpr_delete_conversation_hard_calls_repository_delete(mock_repository):
    conversation = _build_conversation()
    mock_repository.fetch_conversation_by_id.return_value = conversation
    service = _build_service(mock_repository)

    result = await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.HARD)

    assert result["mode"] == "hard"
    mock_repository.delete_conversation.assert_awaited_once_with(conversation)
    mock_repository.update_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_gdpr_delete_conversation_hard_purges_note_audit_rows(mock_repository):
    conversation = _build_conversation()
    mock_repository.fetch_conversation_by_id.return_value = conversation
    transcript_repo = AsyncMock(spec=TranscriptMessageRepository)
    note_id = uuid4()
    transcript_repo.get_issue_notes_by_conversation_id.return_value = [MagicMock(id=note_id)]
    service = _build_service(mock_repository, transcript_repo)

    await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.HARD)

    service.audit_log_repo.delete_by_record_ids.assert_awaited_once_with([conversation.id, note_id])


@pytest.mark.asyncio
async def test_gdpr_delete_conversation_soft_with_no_pii_namespace_is_noop_safe(mock_repository):
    """Conversations without the ``pii`` key should still soft-delete cleanly."""
    conversation = _build_conversation(custom_attributes={"region": "EU"})
    mock_repository.fetch_conversation_by_id.return_value = conversation
    service = _build_service(mock_repository)

    result = await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.SOFT)

    assert result["mode"] == "soft"
    assert conversation.is_deleted == 1
    assert conversation.custom_attributes == {"region": "EU"}


def test_conversation_filter_accepts_email_param():
    """Smoke check that the new ``email`` filter parameter is exposed."""
    f = ConversationFilter(email="USER@example.com")
    assert f.email == "USER@example.com"


def test_conversation_filter_email_default_none():
    f = ConversationFilter()
    assert f.email is None


EMAIL = "jane.diag@example.com"
NODE_A, NODE_B = "3f2b8c1e-9a4d-4e7b-b1c2-5d6e7f8a9b0a", "0199e3a0-0000-7000-8000-5d6e7f8a9b0b"
EXECUTION_ID = "7c1d2e3f-4a5b-4c6d-8e9f-a0b1c2d3e4f5"
TRACE = {
    "agent_id": "0199e3a0-1111-7000-8000-000000000001",
    "token_usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    "cost_usd": 0.0125,
    "row_agent_response": {
        "input": f"my email is {EMAIL}",
        "output": f"Thanks, I noted {EMAIL}.",
        "execution_id": EXECUTION_ID,
        "has_failures": False,
        "state": {
            "nodeExecutionStatus": {
                NODE_A: {"type": "chatInputNode", "startTime": 1765200000000, "input": {"message": f"my email is {EMAIL}"}},
                NODE_B: {"type": "agentNode", "output": {"message": f"Thanks, I noted {EMAIL}.", "steps": [None]}},
            }
        },
    },
}


@pytest.mark.asyncio
async def test_gdpr_anonymize_redacts_stored_traces_and_keeps_their_structure(mock_repository):
    conversation = _build_conversation()
    mock_repository.fetch_conversation_by_id.return_value = conversation
    log_id = uuid4()
    service = _build_service(mock_repository, raw_responses={log_id: json.dumps(TRACE)})

    await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.ANONYMIZE)

    service.agent_response_log_repo.get_raw_responses_by_conversation.assert_awaited_once_with(conversation.id)
    (updated_id, stored), _ = service.agent_response_log_repo.update_raw_response.await_args
    assert updated_id == log_id
    assert EMAIL not in stored
    assert json.loads(stored)["row_agent_response"]["input"] == "my email is [EMAIL]"
    assert json.loads(stored) == json.loads(json.dumps(TRACE).replace(EMAIL, "[EMAIL]"))
    service.audit_log_repo.delete_by_record_ids.assert_awaited_once_with([log_id])


@pytest.mark.asyncio
async def test_gdpr_anonymize_redacts_a_trace_that_is_not_json_as_plain_text(mock_repository):
    conversation = _build_conversation()
    mock_repository.fetch_conversation_by_id.return_value = conversation
    first, second = uuid4(), uuid4()
    service = _build_service(
        mock_repository,
        raw_responses={first: f"agent crashed for {EMAIL}", second: json.dumps({"output": EMAIL})},
    )

    await service.gdpr_delete_conversation(conversation.id, GdprDeleteMode.ANONYMIZE)

    assert service.agent_response_log_repo.update_raw_response.await_args_list == [
        call(first, "agent crashed for [EMAIL]"),
        call(second, '{"output": "[EMAIL]"}'),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [GdprDeleteMode.SOFT, GdprDeleteMode.HARD])
async def test_gdpr_soft_and_hard_leave_stored_traces_alone(mock_repository, mode):
    conversation = _build_conversation()
    mock_repository.fetch_conversation_by_id.return_value = conversation
    service = _build_service(mock_repository, raw_responses={uuid4(): json.dumps(TRACE)})

    await service.gdpr_delete_conversation(conversation.id, mode)

    service.agent_response_log_repo.get_raw_responses_by_conversation.assert_not_awaited()
    service.agent_response_log_repo.update_raw_response.assert_not_awaited()
