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

SLACK_MARK, EMAIL_MARK = "hostility_slack_alerted_at", "hostility_email_alerted_at"


@pytest.fixture
def job(monkeypatch):
    calls, sent = [], []
    outcomes = {"slack": "sent", "email": "sent"}
    agent_id = uuid4()
    conversation = SimpleNamespace(id=uuid4(), agent_id=agent_id, agent_name="Billing Assistant",
                                   status="in_progress", negative_reason="Bad Words Used",
                                   hostility_slack_alerted_at=None, hostility_email_alerted_at=None)

    def alert_row(channel, limit, **values):
        return SimpleNamespace(is_active=1, updated_at="2026-12-28", values={
            "channel": channel, "agent_id": str(agent_id), "hostility_limit": limit, **values})

    slack_alert = alert_row("slack", 50, slack_channel="#alerts", app_link="https://ga.example.com")
    email_alert = alert_row("email", 80, email_recipients="lead@example.com", app_link="https://mail-link.example.com")
    slack_row = SimpleNamespace(is_active=1, updated_at="2026-12-28", values={"slack_bot_token": "xoxb-t"})
    rows = {"ConversationAlerts": [slack_alert, email_alert], "Slack": [slack_row]}

    async def mark(conversation_id, column):
        if getattr(conversation, column) is not None:
            return False
        calls.append(("mark", column))
        setattr(conversation, column, "now")
        return True

    async def clear(conversation_id, column):
        calls.append(("clear", column))
        setattr(conversation, column, None)

    async def commit(**_):
        calls.append("commit")

    async def deliver(alert, recipients, email_service):
        channels = ["email"] * bool(recipients.emails) + ["slack"] * bool(recipients.slack_channel)
        calls.append(("deliver", *channels))
        sent.append((alert, recipients))
        return {channel: outcomes[channel] for channel in channels}

    conversation_repo = SimpleNamespace(
        fetch_conversation_by_id_with_operator_agent=AsyncMock(return_value=conversation),
        mark_hostility_alerted=mark,
        clear_hostility_alerted=clear,
    )
    service = SimpleNamespace(rescore_hostility=AsyncMock())
    provided = {
        ConversationRepository: conversation_repo,
        AppSettingsRepository: SimpleNamespace(get_by_type=AsyncMock(side_effect=lambda kind: rows[kind])),
        ConversationService: service,
        EmailService: object(),
    }
    monkeypatch.setattr(tasks, "injector", SimpleNamespace(get=provided.__getitem__))
    monkeypatch.setattr("app.core.utils.db_connection_utils.commit_scope_session", commit)
    monkeypatch.setattr(conversation_alerts, "deliver", deliver)

    async def run(score):
        return await tasks.send_conversation_hostility_alert_async(conversation.id, score)

    return SimpleNamespace(run=run, calls=calls, sent=sent, outcomes=outcomes, conversation=conversation, rows=rows,
                           conversation_repo=conversation_repo, service=service)


@pytest.mark.asyncio
async def test_a_score_between_the_two_limits_alerts_slack_only(job):
    assert await job.run(60) == {"slack": "sent"}

    assert job.calls == [("mark", SLACK_MARK), "commit", ("deliver", "slack")]
    [(alert, recipients)] = job.sent
    assert alert.text == (
        "Hostile chat, still live\nAgent: Billing Assistant\nScore: 60 out of 100\nReason: Bad words used\n"
        f"Open the chat: https://ga.example.com/transcripts?conversation={job.conversation.id}")
    assert (recipients.slack_channel, recipients.slack_token) == ("#alerts", "xoxb-t")


@pytest.mark.asyncio
async def test_a_later_higher_score_alerts_email_only_after_slack(job):
    await job.run(60)
    job.calls.clear()

    assert await job.run(85) == {"email": "sent"}

    assert job.calls == [("mark", EMAIL_MARK), "commit", ("deliver", "email")]
    alert, recipients = job.sent[-1]
    assert alert.url == f"https://mail-link.example.com/transcripts?conversation={job.conversation.id}"
    assert recipients.emails == ["lead@example.com"]


@pytest.mark.asyncio
async def test_a_retry_sends_only_the_channel_that_failed(job):
    job.outcomes["slack"] = "failed"

    assert await job.run(85) == {"retry": 85}
    assert job.calls == [
        ("mark", SLACK_MARK), "commit", ("deliver", "slack"), ("clear", SLACK_MARK),
        ("mark", EMAIL_MARK), "commit", ("deliver", "email")]

    job.calls.clear()
    job.outcomes["slack"] = "sent"
    assert await job.run(85) == {"slack": "sent"}
    assert job.calls == [("mark", SLACK_MARK), "commit", ("deliver", "slack")]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, cleared, result", [
    ("failed", True, {"retry": 60}),
    ("off", True, {"slack": "off"}),
    ("unknown", False, {"slack": "unknown"}),
])
async def test_the_mark_is_cleared_only_when_nothing_went_out(job, outcome, cleared, result):
    job.outcomes["slack"] = outcome

    assert await job.run(60) == result

    assert (job.conversation.hostility_slack_alerted_at is None) is cleared


@pytest.mark.asyncio
async def test_a_channel_another_job_claimed_is_left_alone(job):
    async def email_only(conversation_id, column):
        return column == EMAIL_MARK

    job.conversation_repo.mark_hostility_alerted = email_only

    assert await job.run(85) == {"email": "sent"}

    assert job.calls == ["commit", ("deliver", "email")]


@pytest.mark.asyncio
async def test_a_missing_slack_token_does_not_stop_the_email(job):
    job.rows["Slack"] = []

    assert await job.run(85) == {"email": "sent"}

    assert job.conversation.hostility_slack_alerted_at is None


@pytest.mark.asyncio
async def test_a_rescore_decides_a_finished_chat(job):
    job.conversation.status = "finalized"
    job.service.rescore_hostility.return_value = (
        True, {"hostile_score": 75, "negative_reason": "Frustrated Customer", "topic": "Other"})
    job.outcomes["slack"] = "failed"

    assert await job.run(None) == {"retry": 75}

    [(alert, _)] = job.sent
    assert alert.text.splitlines()[:4] == [
        "Hostile chat, finished", "Agent: Billing Assistant", "Score: 75 out of 100", "Reason: Frustrated customer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rescored, result", [
    ((True, None), {"retry": None}),
    ((False, None), None),
    ((True, {"hostile_score": 30, "negative_reason": "Other", "topic": "Other"}), None),
])
async def test_a_rescore_that_earns_no_alert_sends_nothing(job, rescored, result):
    job.service.rescore_hostility.return_value = rescored

    assert await job.run(None) == result

    job.service.rescore_hostility.assert_awaited_once_with(job.conversation.id)
    assert job.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["chat is gone", "already alerted", "switched off", "other agent", "under both limits",
                                  "nobody to tell"])
async def test_nothing_is_sent(job, case):
    score = 82
    alert_rows = job.rows["ConversationAlerts"]
    if case == "chat is gone":
        job.conversation_repo.fetch_conversation_by_id_with_operator_agent.return_value = None
    elif case == "already alerted":
        job.conversation.hostility_slack_alerted_at = job.conversation.hostility_email_alerted_at = "2026-12-28"
    elif case == "switched off":
        for row in alert_rows:
            row.is_active = 0
    elif case == "other agent":
        for row in alert_rows:
            row.values["agent_id"] = str(uuid4())
    elif case == "under both limits":
        score = 49
    else:
        alert_rows[1].values["email_recipients"] = ""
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
