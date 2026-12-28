from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.repositories.app_settings import AppSettingsRepository
from app.repositories.conversations import ConversationRepository
from app.services import conversation_alerts
from app.services.conversations import ConversationService
from app.services.email import EmailService
from app.tasks import conversations_tasks as tasks


@pytest.fixture
def job(monkeypatch):
    calls = []
    agent_id = uuid4()
    conversation = SimpleNamespace(id=uuid4(), agent_id=agent_id, agent_name="Billing Assistant",
                                   status="in_progress", negative_reason="Bad Words Used", hostility_alerted_at=None)
    alert_row = SimpleNamespace(is_active=1, updated_at="2026-12-28", values={
        "agent_id": str(agent_id), "hostility_limit": 50, "slack_channel": "#alerts",
        "email_recipients": "lead@example.com", "app_link": "https://ga.example.com"})
    slack_row = SimpleNamespace(is_active=1, updated_at="2026-12-28", values={"slack_bot_token": "xoxb-t"})
    rows = {"ConversationAlerts": [alert_row], "Slack": [slack_row]}

    def record(name, result=None):
        async def call(*args, **kwargs):
            calls.append(name)
            return result
        return AsyncMock(side_effect=call)

    conversation_repo = SimpleNamespace(
        fetch_conversation_by_id_with_operator_agent=AsyncMock(return_value=conversation),
        mark_hostility_alerted=record("mark", True),
        clear_hostility_alerted=record("clear"),
    )
    service = SimpleNamespace(rescore_hostility=AsyncMock())
    provided = {
        ConversationRepository: conversation_repo,
        AppSettingsRepository: SimpleNamespace(get_by_type=AsyncMock(side_effect=lambda kind: rows[kind])),
        ConversationService: service,
        EmailService: object(),
    }
    monkeypatch.setattr(tasks, "injector", SimpleNamespace(get=provided.__getitem__))
    monkeypatch.setattr("app.core.utils.db_connection_utils.commit_scope_session", record("commit"))
    deliver = record("deliver", {"email": "sent", "slack": "sent"})
    monkeypatch.setattr(conversation_alerts, "deliver", deliver)

    def delivers(outcomes):
        monkeypatch.setattr(conversation_alerts, "deliver", record("deliver", outcomes))

    async def run(score=82):
        return await tasks.send_conversation_hostility_alert_async(conversation.id, score)

    return SimpleNamespace(run=run, calls=calls, conversation=conversation, alert_row=alert_row, rows=rows,
                           conversation_repo=conversation_repo, service=service, deliver=deliver, delivers=delivers)


@pytest.mark.asyncio
async def test_it_marks_commits_then_sends_once(job):
    assert await job.run() == {"email": "sent", "slack": "sent"}

    assert job.calls == ["mark", "commit", "deliver"]
    alert, recipients, _ = job.deliver.await_args.args
    assert alert.text == (
        "Hostile chat, still live\nAgent: Billing Assistant\nScore: 82 out of 100\nReason: Bad words used\n"
        f"Open the chat: https://ga.example.com/transcripts?conversation={job.conversation.id}")
    assert recipients.emails == ["lead@example.com"]
    assert (recipients.slack_channel, recipients.slack_token) == ("#alerts", "xoxb-t")


@pytest.mark.asyncio
async def test_a_second_job_for_the_same_chat_sends_nothing(job):
    job.conversation_repo.mark_hostility_alerted = AsyncMock(return_value=False)

    assert await job.run() is None

    job.conversation_repo.mark_hostility_alerted.assert_awaited_once_with(job.conversation.id)
    assert job.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outcomes, cleared, retried", [
    ({"email": "failed", "slack": "failed"}, True, True),
    ({"email": "off"}, True, False),
    ({"email": "off", "slack": "failed"}, True, True),
    ({"email": "sent", "slack": "failed"}, False, False),
    ({"email": "failed", "slack": "unknown"}, False, False),
])
async def test_the_mark_is_cleared_only_when_every_channel_clearly_failed(job, outcomes, cleared, retried):
    job.delivers(outcomes)

    assert await job.run() == ({"retry": 82} if retried else outcomes)

    assert job.calls == ["mark", "commit", "deliver"] + (["clear"] if cleared else [])


@pytest.mark.asyncio
async def test_a_rescore_decides_a_finished_chat(job):
    job.conversation.status = "finalized"
    job.service.rescore_hostility.return_value = (
        True, {"hostile_score": 85, "negative_reason": "Frustrated Customer", "topic": "Other"})
    job.delivers({"slack": "failed"})

    assert await job.run(score=None) == {"retry": 85}

    alert = conversation_alerts.deliver.await_args.args[0]
    assert alert.text.splitlines()[:4] == [
        "Hostile chat, finished", "Agent: Billing Assistant", "Score: 85 out of 100", "Reason: Frustrated customer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rescored, result", [
    ((True, None), {"retry": None}),
    ((False, None), None),
    ((True, {"hostile_score": 30, "negative_reason": "Other", "topic": "Other"}), None),
])
async def test_a_rescore_that_earns_no_alert_sends_nothing(job, rescored, result):
    job.service.rescore_hostility.return_value = rescored

    assert await job.run(score=None) == result

    job.service.rescore_hostility.assert_awaited_once_with(job.conversation.id)
    assert job.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["chat is gone", "already alerted", "switched off", "other agent", "under the limit",
                                  "nobody to tell"])
async def test_nothing_is_sent(job, case):
    score = 82
    if case == "chat is gone":
        job.conversation_repo.fetch_conversation_by_id_with_operator_agent.return_value = None
    elif case == "already alerted":
        job.conversation.hostility_alerted_at = "2026-12-28"
    elif case == "switched off":
        job.alert_row.is_active = 0
    elif case == "other agent":
        job.alert_row.values["agent_id"] = str(uuid4())
    elif case == "under the limit":
        score = 49
    else:
        job.alert_row.values["email_recipients"] = ""
        job.rows["Slack"] = []

    assert await job.run(score) is None

    job.conversation_repo.fetch_conversation_by_id_with_operator_agent.assert_awaited_once_with(job.conversation.id)
    assert job.calls == []


class _Retried(Exception):
    pass


@pytest.mark.parametrize("outcome, retry_kwargs", [
    ({"status": "failed"}, {}),
    ({"status": "success", "result": {"retry": 85}}, {"args": ("c1", "t1", 85)}),
    ({"status": "success", "result": {"retry": None}}, {"args": ("c1", "t1", None)}),
    ({"status": "success", "result": {"email": "sent"}}, None),
    ({"status": "success", "result": None}, None),
])
def test_a_failed_or_retry_result_retries_the_task(monkeypatch, outcome, retry_kwargs):
    retries = []

    def run_async(coroutine, **_):
        coroutine.close()
        return outcome

    def retry(**kwargs):
        retries.append(kwargs)
        raise _Retried

    monkeypatch.setattr(tasks, "run_async_in_celery", run_async)
    monkeypatch.setattr(tasks.send_conversation_hostility_alert, "retry", retry)

    if retry_kwargs is None:
        assert tasks.send_conversation_hostility_alert.run("c1", "t1") == outcome
        assert retries == []
    else:
        with pytest.raises(_Retried):
            tasks.send_conversation_hostility_alert.run("c1", "t1")
        assert retries == [retry_kwargs]
