"""Unit tests for finalizing a conversation whose LLM analyst is inactive, without a database"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

import app.api.v1.routes.conversations as conversation_routes
import app.services.conversations as conversations_module
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.enums.conversation_status_enum import ConversationStatus
from app.db.seed.seed_data_config import seed_test_data
from app.schemas.conversation import ConversationFinalizedWithoutAnalysis, FinalizedConversationAnalysisRead
from app.schemas.conversation_analysis import ConversationAnalysisRead
from app.schemas.conversation_transcript import InProgressConversationTranscriptFinalize
from app.services.conversations import ConversationService


def _inactive_analyst():
    return AppException(error_key=ErrorKey.LLM_ANALYST_INACTIVE, status_code=409)


@pytest.fixture
def harness(monkeypatch):
    invalidate = AsyncMock()
    monkeypatch.setattr(conversations_module, "invalidate_conversation_cache", invalidate)

    conversation = SimpleNamespace(id=uuid4(), status=ConversationStatus.TAKE_OVER.value,
                                   in_progress_hostility_score=0, operator_id=uuid4(), duration=0,
                                   zendesk_ticket_id=None, updated_at=None, topic=None,
                                   finalize_llm_analyst_id=None, hostility_slack_alerted_at=None,
                                   hostility_email_alerted_at=None,
                                   hostility_messages_since_check=0)
    conversation_repo = AsyncMock()
    conversation_repo.db = MagicMock()
    agent_id = uuid4()
    conversation_repo.fetch_conversation_by_id_with_operator_agent.return_value = SimpleNamespace(agent_id=agent_id)
    app_settings_repo = AsyncMock()
    app_settings_repo.get_by_type.return_value = []
    queued = []
    monkeypatch.setattr(conversations_module, "run_after_commit", lambda db, func: queued.append(func))
    conversation_repo.fetch_conversation_by_id.return_value = conversation
    conversation_repo.update_conversation.side_effect = lambda conv: conv
    analysis_service = AsyncMock()
    operator_statistics = AsyncMock()

    service = ConversationService(
        operator_statistics_service=operator_statistics,
        conversation_repo=conversation_repo,
        conversation_read_repo=AsyncMock(),
        transcript_message_repo=AsyncMock(),
        audit_log_repo=AsyncMock(),
        recordings_repo=AsyncMock(),
        conversation_read_receipt_repo=AsyncMock(),
        thread_rag=AsyncMock(),
        gpt_kpi_analyzer_service=MagicMock(),
        conversation_analysis_service=analysis_service,
        llm_analyst_service=AsyncMock(),
        app_settings_repo=app_settings_repo,
    )
    service._analyze_transcript = AsyncMock(side_effect=_inactive_analyst())
    service._notify_finalized_with_hostility = MagicMock()
    return SimpleNamespace(service=service, conversation=conversation, conversation_repo=conversation_repo,
                           analysis_service=analysis_service, operator_statistics=operator_statistics,
                           invalidate=invalidate, agent_id=agent_id, app_settings_repo=app_settings_repo,
                           queued=queued)


def _alert_on(harness):
    harness.app_settings_repo.get_by_type.return_value = [SimpleNamespace(
        is_active=1, updated_at="2026-12-28",
        values={"channel": "slack", "agent_id": str(harness.agent_id), "hostility_limit": 50})]


@pytest.fixture
def alert_task(monkeypatch):
    task = MagicMock()
    monkeypatch.setattr("app.tasks.conversations_tasks.send_conversation_hostility_alert", task)
    return task


@pytest.mark.asyncio
async def test_inactive_analyst_still_finalizes_and_leaves_the_analysis_to_the_backfill(harness):
    analyst_id = uuid4()

    result = await harness.service.finalize_in_progress_conversation(harness.conversation.id,
                                                                     llm_analyst_id=analyst_id)

    assert result is None
    assert harness.conversation.status == ConversationStatus.FINALIZED.value
    assert harness.conversation.finalize_llm_analyst_id == analyst_id
    harness.conversation_repo.update_conversation.assert_awaited_once()
    harness.conversation_repo.set_analysis_last_error.assert_awaited_once_with(
        harness.conversation.id, f"AppException: {ErrorKey.LLM_ANALYST_INACTIVE.value}")
    harness.conversation_repo.mark_analysis_attempt.assert_not_awaited()
    harness.analysis_service.create_conversation_analysis.assert_not_awaited()
    harness.operator_statistics.update_from_analysis.assert_not_awaited()
    harness.invalidate.assert_awaited_once_with(harness.conversation.id)


@pytest.mark.asyncio
async def test_inactive_analyst_still_sends_the_high_hostility_notification(harness):
    harness.conversation.in_progress_hostility_score = 80

    await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    harness.service._notify_finalized_with_hostility.assert_called_once_with(harness.conversation, 80)


@pytest.mark.asyncio
async def test_other_analysis_errors_still_fail_the_finalize(harness):
    harness.service._analyze_transcript.side_effect = AppException(ErrorKey.EMPTY_MESSAGES_FOR_CONVERSATION)

    with pytest.raises(AppException) as raised:
        await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    assert raised.value.error_key == ErrorKey.EMPTY_MESSAGES_FOR_CONVERSATION
    harness.conversation_repo.mark_analysis_attempt.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_analyzed_finalize_saves_the_analysis_and_records_no_attempt(harness, monkeypatch):
    analysis = MagicMock(topic="")
    harness.service._analyze_transcript = AsyncMock(return_value=MagicMock())
    harness.analysis_service.create_conversation_analysis.return_value = analysis
    validated = MagicMock()
    monkeypatch.setattr(conversations_module.ConversationAnalysisRead, "model_validate",
                        MagicMock(return_value=validated))

    result = await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    assert result is validated
    harness.operator_statistics.update_from_analysis.assert_awaited_once()
    harness.conversation_repo.mark_analysis_attempt.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded, still_exists, uses_default", [
    (uuid4(), True, False),
    (uuid4(), False, True),
    (None, True, True),
])
async def test_retry_uses_the_analyst_of_the_finalize_and_the_default_only_without_one(
        harness, recorded, still_exists, uses_default):
    harness.conversation.finalize_llm_analyst_id = recorded
    harness.service.llm_analyst_service.get_by_id.return_value = MagicMock() if still_exists else None
    harness.service._analyze_transcript = AsyncMock(return_value=MagicMock())
    harness.analysis_service.create_conversation_analysis.return_value = MagicMock(topic="")

    await harness.service.re_analyze_conversation(harness.conversation.id)

    expected = seed_test_data.llm_analyst_kpi_analyzer_id if uses_default else recorded
    harness.service._analyze_transcript.assert_awaited_once_with(harness.conversation.id, expected)
    assert harness.analysis_service.create_conversation_analysis.await_args.args[1] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", ["true", "false"])
async def test_retry_stores_the_analysis_in_zendesk_when_enabled(harness, monkeypatch, enabled):
    monkeypatch.setenv("STORE_CONVERSATIONS_IN_ZENDESK", enabled)
    analysis = MagicMock(topic="")
    harness.service._analyze_transcript = AsyncMock(return_value=MagicMock())
    harness.service.store_zendesk_analysis = AsyncMock()
    harness.analysis_service.create_conversation_analysis.return_value = analysis

    await harness.service.re_analyze_conversation(harness.conversation.id)

    if enabled == "true":
        harness.service.store_zendesk_analysis.assert_awaited_once_with(harness.conversation, analysis)
    else:
        harness.service.store_zendesk_analysis.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_keeps_the_analysis_when_zendesk_fails(harness, monkeypatch):
    monkeypatch.setenv("STORE_CONVERSATIONS_IN_ZENDESK", "true")
    harness.service._analyze_transcript = AsyncMock(return_value=MagicMock())
    harness.service.store_zendesk_analysis = AsyncMock(side_effect=RuntimeError("zendesk down"))
    harness.analysis_service.create_conversation_analysis.return_value = MagicMock(topic="")

    await harness.service.re_analyze_conversation(harness.conversation.id)

    harness.operator_statistics.update_from_analysis.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("score, unscored, queued_score", [(80, 0, 80), (80, 2, 80), (20, 2, None)],
                         ids=["stored-score", "stored-score-wins", "asks-for-a-rescore"])
async def test_finalize_queues_an_alert(harness, alert_task, score, unscored, queued_score):
    _alert_on(harness)
    harness.conversation.in_progress_hostility_score = score
    harness.conversation.hostility_messages_since_check = unscored

    await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    assert len(harness.queued) == 1
    await harness.queued[0]()
    alert_task.delay.assert_called_once_with(str(harness.conversation.id), "master", queued_score)


@pytest.mark.asyncio
@pytest.mark.parametrize("score, unscored, queued_scores", [
    (60, 2, {60, None}), (60, 0, {60}), (85, 2, {85}), (20, 2, {None}),
], ids=["between-the-limits", "nothing-new", "over-both-limits", "under-both-limits"])
async def test_finalize_also_rescores_for_a_limit_above_the_stored_score(harness, alert_task, score, unscored,
                                                                         queued_scores):
    _alert_on(harness)
    harness.app_settings_repo.get_by_type.return_value.append(SimpleNamespace(
        is_active=1, updated_at="2026-12-28",
        values={"channel": "email", "agent_id": str(harness.agent_id), "hostility_limit": 80}))
    harness.conversation.in_progress_hostility_score = score
    harness.conversation.hostility_messages_since_check = unscored

    await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    for run in harness.queued:
        await run()
    assert alert_task.delay.call_count == len(queued_scores)
    assert {call.args for call in alert_task.delay.call_args_list} == {
        (str(harness.conversation.id), "master", queued) for queued in queued_scores}


@pytest.mark.asyncio
async def test_finalize_queues_nothing_under_the_limit_with_nothing_new(harness):
    _alert_on(harness)
    harness.conversation.in_progress_hostility_score = 20

    await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    harness.app_settings_repo.get_by_type.assert_awaited_once()
    assert harness.queued == []


@pytest.mark.asyncio
async def test_the_alert_is_queued_before_an_analysis_that_fails(harness):
    _alert_on(harness)
    harness.conversation.in_progress_hostility_score = 80
    harness.service._analyze_transcript.side_effect = AppException(ErrorKey.EMPTY_MESSAGES_FOR_CONVERSATION)

    with pytest.raises(AppException):
        await harness.service.finalize_in_progress_conversation(harness.conversation.id)

    assert len(harness.queued) == 1


def _analysis(conversation_id):
    return ConversationAnalysisRead(
        id=uuid4(), conversation_id=conversation_id, topic="Billing", summary="", negative_sentiment=0,
        positive_sentiment=1, neutral_sentiment=0, tone="calm", customer_satisfaction=8, operator_knowledge=8,
        resolution_rate=8, llm_analyst_id=uuid4(), efficiency=8, response_time=8, quality_of_service=8)


@pytest.fixture
def route(monkeypatch):
    """Calls the finalize route with its collaborators mocked; agent=None means the agent is gone."""
    monkeypatch.setattr(conversation_routes, "invalidate_cache", AsyncMock())
    spawn = MagicMock()
    monkeypatch.setattr(conversation_routes, "spawn", spawn)
    monkeypatch.setattr(conversation_routes, "get_tenant_context", MagicMock(return_value="tenant"))
    monkeypatch.setattr(conversation_routes, "get_current_user_id", MagicMock(return_value=uuid4()))
    monkeypatch.setattr(conversation_routes, "update_conversation_finalized", MagicMock())

    async def call(*, agent, analysis, llm_analyst_id=None):
        conversation_id = uuid4()
        service = AsyncMock()
        service.get_conversation_by_id.return_value = SimpleNamespace(id=conversation_id, operator_id=uuid4())
        service.finalize_in_progress_conversation.return_value = (
            analysis(conversation_id) if callable(analysis) else analysis)
        agent_config_service = AsyncMock()
        if agent is None:
            agent_config_service.get_by_operator_id.side_effect = AppException(ErrorKey.AGENT_NOT_FOUND, 404)
        else:
            agent_config_service.get_by_operator_id.return_value = agent
        response = await conversation_routes.finalize(
            conversation_id=conversation_id,
            finalize=InProgressConversationTranscriptFinalize(llm_analyst_id=llm_analyst_id),
            service=service,
            socket_connection_manager=AsyncMock(),
            agent_config_service=agent_config_service,
        )
        return SimpleNamespace(response=response, service=service, spawn=spawn, conversation_id=conversation_id)

    return call


@pytest.mark.asyncio
async def test_route_answers_a_finalize_without_analysis_with_a_message(route):
    agent = SimpleNamespace(id=uuid4(), llm_analyst_id=uuid4())

    result = await route(agent=agent, analysis=None)

    assert isinstance(result.response, ConversationFinalizedWithoutAnalysis)
    assert result.response.conversation_id == result.conversation_id
    assert result.response.analysis_skipped is True
    assert result.response.agent_not_found is False
    assert result.response.reason == ErrorKey.LLM_ANALYST_INACTIVE.value
    assert "inactive" in result.response.message
    assert "agent" not in result.response.message


@pytest.mark.asyncio
async def test_route_answers_the_plain_analysis_with_the_agents_analyst(route):
    agent = SimpleNamespace(id=uuid4(), llm_analyst_id=uuid4())

    result = await route(agent=agent, analysis=_analysis)

    assert type(result.response) is ConversationAnalysisRead
    result.service.finalize_in_progress_conversation.assert_awaited_once_with(
        conversation_id=result.conversation_id, llm_analyst_id=agent.llm_analyst_id)
    result.spawn.assert_called_once()


@pytest.mark.asyncio
async def test_missing_agent_still_finalizes_with_the_default_analyst_and_says_so(route):
    result = await route(agent=None, analysis=_analysis)

    result.service.finalize_in_progress_conversation.assert_awaited_once_with(
        conversation_id=result.conversation_id, llm_analyst_id=None)
    assert isinstance(result.response, FinalizedConversationAnalysisRead)
    assert result.response.agent_not_found is True
    assert result.response.message == (
        "Conversation finalized. The conversation's agent was not found, so the default LLM analyst was used.")
    assert result.response.topic == "Billing"
    result.spawn.assert_not_called()


@pytest.mark.asyncio
async def test_missing_agent_with_an_explicit_analyst_says_only_the_agent_is_gone(route):
    analyst_id = uuid4()

    result = await route(agent=None, analysis=_analysis, llm_analyst_id=analyst_id)

    result.service.finalize_in_progress_conversation.assert_awaited_once_with(
        conversation_id=result.conversation_id, llm_analyst_id=analyst_id)
    assert result.response.message == "Conversation finalized. The conversation's agent was not found."


@pytest.mark.asyncio
async def test_missing_agent_and_inactive_default_analyst_report_both(route):
    result = await route(agent=None, analysis=None)

    assert isinstance(result.response, ConversationFinalizedWithoutAnalysis)
    assert result.response.agent_not_found is True
    assert result.response.message == (
        "Conversation finalized without an analysis because the default LLM analyst is inactive. "
        "The conversation's agent was not found.")


@pytest.mark.asyncio
async def test_other_agent_lookup_errors_still_fail_the_finalize(monkeypatch):
    service = AsyncMock()
    service.get_conversation_by_id.return_value = SimpleNamespace(operator_id=uuid4())
    agent_config_service = AsyncMock()
    agent_config_service.get_by_operator_id.side_effect = AppException(ErrorKey.INTERNAL_ERROR, 500)

    with pytest.raises(AppException):
        await conversation_routes.finalize(
            conversation_id=uuid4(),
            finalize=InProgressConversationTranscriptFinalize(),
            service=service,
            socket_connection_manager=AsyncMock(),
            agent_config_service=agent_config_service,
        )

    service.finalize_in_progress_conversation.assert_not_awaited()
