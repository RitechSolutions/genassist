"""Unit tests for the in-progress hostility gate and its message window, without a database"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

import app.services.conversations as conversations_module
from app.core.config.settings import settings
from app.core.utils.transcript_utils import CONVERSATIONAL_MESSAGE_TYPES
from app.repositories.conversations import ConversationRepository
from app.repositories.transcript_message import TranscriptMessageRepository
from app.schemas.conversation_transcript import InProgConvTranscrUpdate, TranscriptSegmentInput
from app.services.conversations import ConversationService

STORED = {"in_progress_hostility_score": 30, "topic": "Billing Questions", "negative_reason": "Other"}


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.setattr(conversations_module, "get_current_user_id", lambda: None)
    monkeypatch.setattr(conversations_module, "null_unloaded_attributes", lambda obj: None)
    monkeypatch.setattr("app.core.utils.db_connection_utils.release_idle_connection", AsyncMock())
    monkeypatch.setattr(settings, "HOSTILITY_SCORE_EVERY_N_MESSAGES", 1)

    conversation = SimpleNamespace(id=uuid4(), status="in_progress", word_count=0, agent_ratio=0,
                                   customer_ratio=0, duration=0, updated_by=None,
                                   hostility_messages_since_check=0, hostility_slack_alerted_at=None,
                                   hostility_email_alerted_at=None, **STORED)
    agent_id = uuid4()
    conversation_repo = AsyncMock()
    conversation_repo.fetch_conversation_by_id.return_value = conversation
    conversation_repo.update_conversation.side_effect = lambda conv: conv
    conversation_repo.fetch_conversation_by_id_with_operator_agent.return_value = SimpleNamespace(agent_id=agent_id)
    conversation_repo.db = MagicMock()
    app_settings_repo = AsyncMock()
    app_settings_repo.get_by_type.return_value = []
    queued = []
    monkeypatch.setattr(conversations_module, "run_after_commit", lambda db, func: queued.append(func))

    message_repo = AsyncMock()
    message_repo.get_message_count.return_value = 2
    message_repo.get_latest_messages_by_types.return_value = [
        SimpleNamespace(speaker="customer", text="hi", create_time=None),
        SimpleNamespace(speaker="agent", text="hello", create_time=None),
    ]

    analyst_service = AsyncMock()
    analyst_service.get_by_id.return_value = SimpleNamespace(is_active=True)
    analyzer = MagicMock()
    analyzer.partial_hostility_analysis = AsyncMock(
        return_value={"hostile_score": 72, "topic": "Complaints", "negative_reason": "Bad Communication"})

    service = ConversationService(
        operator_statistics_service=MagicMock(),
        conversation_repo=conversation_repo,
        conversation_read_repo=AsyncMock(),
        transcript_message_repo=message_repo,
        audit_log_repo=AsyncMock(),
        recordings_repo=AsyncMock(),
        conversation_read_receipt_repo=AsyncMock(),
        thread_rag=AsyncMock(),
        gpt_kpi_analyzer_service=analyzer,
        conversation_analysis_service=MagicMock(),
        llm_analyst_service=analyst_service,
        app_settings_repo=app_settings_repo,
    )
    return SimpleNamespace(service=service, conversation=conversation, conversation_repo=conversation_repo,
                           message_repo=message_repo, analyst_service=analyst_service,
                           analyze=analyzer.partial_hostility_analysis, agent_id=agent_id,
                           app_settings_repo=app_settings_repo, queued=queued)


async def _send(h, *segments):
    update = InProgConvTranscrUpdate(messages=[
        TranscriptSegmentInput(start_time=0, end_time=0, speaker=speaker, text=text, type=type)
        for speaker, text, type in segments
    ])
    await h.service.update_in_progress_conversation(h.conversation.id, update)


def _stored(conversation):
    return {key: getattr(conversation, key) for key in STORED}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "segments, scored",
    [
        ([("customer", "this is ridiculous", "message"), ("agent", "sorry about that", "message")], True),
        ([("agent", "Hi! How can I help?", "message")], False),
    ],
    ids=["customer-turn", "agent-only"],
)
async def test_only_turns_with_new_customer_text_are_scored(harness, segments, scored):
    await _send(harness, *segments)

    assert harness.analyze.await_count == int(scored)
    assert harness.message_repo.get_latest_messages_by_types.await_count == int(scored)
    if not scored:
        assert _stored(harness.conversation) == STORED


@pytest.mark.asyncio
async def test_a_scored_turn_sends_the_window_as_lines_and_stores_the_result(harness):
    await _send(harness, ("customer", "hi", "message"))

    harness.message_repo.get_latest_messages_by_types.assert_awaited_once_with(
        harness.conversation.id, CONVERSATIONAL_MESSAGE_TYPES, settings.HOSTILITY_SCORE_MESSAGE_COUNT)
    assert harness.analyze.await_args.args[0] == "customer: hi\nagent: hello"
    assert _stored(harness.conversation) == {
        "in_progress_hostility_score": 72, "topic": "Complaints", "negative_reason": "Bad Communication"}
    assert harness.conversation.hostility_messages_since_check == 0


@pytest.mark.asyncio
async def test_a_failed_analysis_keeps_the_stored_score(harness):
    harness.analyze.return_value = None

    await _send(harness, ("customer", "hi", "message"))

    harness.analyze.assert_awaited_once()
    assert _stored(harness.conversation) == STORED
    harness.conversation_repo.update_conversation.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("analyst", [None, SimpleNamespace(is_active=False)], ids=["missing", "inactive"])
async def test_a_missing_or_inactive_analyst_skips_scoring(harness, analyst):
    harness.analyst_service.get_by_id.return_value = analyst

    await _send(harness, ("customer", "hi", "message"))

    harness.message_repo.get_latest_messages_by_types.assert_not_awaited()
    harness.analyze.assert_not_awaited()
    assert _stored(harness.conversation) == STORED


@pytest.mark.asyncio
async def test_an_empty_window_skips_the_call(harness):
    harness.message_repo.get_latest_messages_by_types.return_value = []

    await _send(harness, ("customer", "hi", "message"))

    harness.analyze.assert_not_awaited()
    assert _stored(harness.conversation) == STORED


@pytest.mark.asyncio
async def test_every_nth_customer_message_is_scored_and_the_counter_survives_between_turns(harness, monkeypatch):
    monkeypatch.setattr(settings, "HOSTILITY_SCORE_EVERY_N_MESSAGES", 3)

    for expected_counter in (1, 2):
        await _send(harness, ("customer", "hi", "message"), ("agent", "hello", "message"))
        assert harness.conversation.hostility_messages_since_check == expected_counter
        harness.analyze.assert_not_awaited()
        assert _stored(harness.conversation) == STORED

    await _send(harness, ("customer", "still waiting", "message"))

    harness.analyze.assert_awaited_once()
    assert harness.conversation.hostility_messages_since_check == 0
    assert _stored(harness.conversation)["in_progress_hostility_score"] == 72
    assert harness.conversation_repo.update_conversation.await_count == 4


@pytest.mark.asyncio
async def test_customer_messages_in_one_update_each_count(harness, monkeypatch):
    monkeypatch.setattr(settings, "HOSTILITY_SCORE_EVERY_N_MESSAGES", 2)

    await _send(harness, ("customer", "hello?", "message"), ("customer", "anyone there?", "message"),
                ("agent", "yes", "message"))

    harness.analyze.assert_awaited_once()
    assert harness.conversation.hostility_messages_since_check == 0


@pytest.mark.asyncio
async def test_a_failed_analysis_still_resets_the_counter(harness, monkeypatch):
    monkeypatch.setattr(settings, "HOSTILITY_SCORE_EVERY_N_MESSAGES", 2)
    harness.conversation.hostility_messages_since_check = 1
    harness.analyze.return_value = None

    await _send(harness, ("customer", "hi", "message"))

    harness.analyze.assert_awaited_once()
    assert harness.conversation.hostility_messages_since_check == 0
    assert _stored(harness.conversation) == STORED
    harness.conversation_repo.update_conversation.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "segments",
    [
        [("agent", "Hi! How can I help?", "message")],
        [("user", '{"url": "https://x/f.pdf"}', "file")],
        [("customer", "[Voice message]", "audio")],
    ],
    ids=["agent-only", "upload", "voice-placeholder"],
)
async def test_updates_without_customer_text_never_score_even_when_the_counter_is_due(harness, monkeypatch, segments):
    monkeypatch.setattr(settings, "HOSTILITY_SCORE_EVERY_N_MESSAGES", 2)
    harness.conversation.hostility_messages_since_check = 3

    await _send(harness, *segments)

    harness.analyze.assert_not_awaited()
    assert harness.conversation.hostility_messages_since_check == 3


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_window_query_returns_the_latest_rows_oldest_first_without_audio_blobs():
    result = MagicMock()
    result.scalars.return_value.all.return_value = ["third", "second", "first"]
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    repo = TranscriptMessageRepository(db)

    rows = await repo.get_latest_messages_by_types(uuid4(), CONVERSATIONAL_MESSAGE_TYPES, 20)
    await repo.get_latest_messages_by_types(uuid4(), CONVERSATIONAL_MESSAGE_TYPES, 0)

    assert rows == ["first", "second", "third"]
    limited, unlimited = (_sql(call.args[0]) for call in db.execute.await_args_list)
    assert "transcript_messages.type IN (" in limited and "'message'" in limited and "'audio'" in limited
    assert "audio_data" not in limited
    assert "ORDER BY transcript_messages.sequence_number DESC" in limited
    assert limited.endswith("LIMIT 20")
    assert "LIMIT" not in unlimited


def _alert_setting(agent_id, is_active=1, channel="slack", limit=50):
    return SimpleNamespace(is_active=is_active, updated_at="2026-12-28",
                           values={"channel": channel, "agent_id": str(agent_id), "hostility_limit": limit})


@pytest.mark.asyncio
async def test_a_hostile_score_queues_one_alert_for_the_chosen_agent(harness, monkeypatch):
    task = MagicMock()
    monkeypatch.setattr("app.tasks.conversations_tasks.send_conversation_hostility_alert", task)
    harness.app_settings_repo.get_by_type.return_value = [_alert_setting(harness.agent_id)]

    await _send(harness, ("customer", "this is ridiculous", "message"))

    assert len(harness.queued) == 1
    task.delay.assert_not_called()
    await harness.queued[0]()
    task.delay.assert_called_once_with(str(harness.conversation.id), "master", 72)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no setting", "inactive", "other agent", "under the limit", "already alerted"])
async def test_nothing_is_queued(harness, case):
    settings_rows = {
        "no setting": [],
        "inactive": [_alert_setting(harness.agent_id, is_active=0)],
        "other agent": [_alert_setting(uuid4())],
    }
    harness.app_settings_repo.get_by_type.return_value = settings_rows.get(case, [_alert_setting(harness.agent_id)])
    if case == "under the limit":
        harness.analyze.return_value = {"hostile_score": 49, "topic": "Complaints", "negative_reason": "Other"}
    if case == "already alerted":
        harness.conversation.hostility_slack_alerted_at = "2026-12-28"
        harness.conversation.hostility_email_alerted_at = "2026-12-28"

    await _send(harness, ("customer", "hi", "message"))

    harness.analyze.assert_awaited_once()
    assert harness.queued == []
    if case in ("no setting", "inactive"):
        harness.app_settings_repo.get_by_type.assert_awaited_once()
        harness.conversation_repo.fetch_conversation_by_id_with_operator_agent.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("email_limit, queued", [(80, 0), (50, 1)])
async def test_after_slack_alerted_only_the_email_limit_counts(harness, email_limit, queued):
    harness.conversation.hostility_slack_alerted_at = "2026-12-28"
    harness.app_settings_repo.get_by_type.return_value = [
        _alert_setting(harness.agent_id), _alert_setting(harness.agent_id, channel="email", limit=email_limit)]

    await _send(harness, ("customer", "hi", "message"))

    assert harness.conversation.in_progress_hostility_score == 72
    assert len(harness.queued) == queued


@pytest.mark.asyncio
async def test_a_live_score_between_the_limits_queues_one_job_with_it(harness, monkeypatch):
    task = MagicMock()
    monkeypatch.setattr("app.tasks.conversations_tasks.send_conversation_hostility_alert", task)
    harness.app_settings_repo.get_by_type.return_value = [
        _alert_setting(harness.agent_id), _alert_setting(harness.agent_id, channel="email", limit=80)]

    await _send(harness, ("customer", "this is ridiculous", "message"))

    for run in harness.queued:
        await run()
    task.delay.assert_called_once_with(str(harness.conversation.id), "master", 72)


@pytest.mark.asyncio
async def test_a_failing_alert_check_never_fails_the_turn(harness):
    harness.app_settings_repo.get_by_type.side_effect = RuntimeError("settings are down")

    await _send(harness, ("customer", "hi", "message"))

    harness.app_settings_repo.get_by_type.assert_awaited_once()
    assert harness.queued == []
    assert _stored(harness.conversation)["in_progress_hostility_score"] == 72


@pytest.mark.asyncio
async def test_a_rescore_saves_score_and_reason_but_not_the_topic(harness, monkeypatch):
    monkeypatch.setattr(conversations_module, "invalidate_conversation_cache", AsyncMock())

    attempted, result = await harness.service.rescore_hostility(harness.conversation.id)

    assert attempted is True and result["hostile_score"] == 72
    harness.conversation_repo.save_hostility_rescore.assert_awaited_once_with(
        harness.conversation.id, 72, "Bad Communication")
    assert harness.conversation.topic == "Billing Questions"

    harness.analyze.return_value = None
    assert await harness.service.rescore_hostility(harness.conversation.id) == (True, None)
    harness.analyst_service.get_by_id.return_value = None
    assert await harness.service.rescore_hostility(harness.conversation.id) == (False, None)
    harness.conversation_repo.save_hostility_rescore.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("matched, marked", [(1, True), (0, False)])
async def test_the_mark_is_a_compare_and_set_that_leaves_updated_at(matched, marked):
    db = MagicMock()
    db.execute = AsyncMock(return_value=SimpleNamespace(rowcount=matched))
    db.flush = AsyncMock()
    repo = ConversationRepository(db)

    assert await repo.mark_hostility_alerted(uuid4(), "hostility_email_alerted_at") is marked
    await repo.save_hostility_rescore(uuid4(), 72, "Bad Communication")

    mark, rescore = (_sql(call.args[0]) for call in db.execute.await_args_list)
    assert "conversations.hostility_email_alerted_at IS NULL" in mark and "hostility_email_alerted_at=" in mark
    assert "hostility_slack_alerted_at" not in mark
    assert "updated_at=conversations.updated_at" in mark and "updated_at=conversations.updated_at" in rescore
    assert "in_progress_hostility_score=72" in rescore and "hostility_messages_since_check=0" in rescore
    assert "topic" not in rescore
