import asyncio
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from aiosmtplib import SMTPConnectError, SMTPServerDisconnected

from app.db.models.app_settings import AppSettingsModel
from app.modules.integration.slack import SlackApiError
from app.schemas.app_settings import AppSettingsCreate, AppSettingsType
from app.schemas.dynamic_form_schemas.app_settings_schemas import get_schema_for_type
from app.services import conversation_alerts as alerts
from app.services.ml_run_alerts import AlertRecipients


def test_conversation_alerts_is_an_app_setting_type_the_api_and_database_accept():
    assert "ConversationAlerts" in get_args(AppSettingsType)
    created = AppSettingsCreate(
        name="Hostile chat alerts", type="ConversationAlerts", values={"agent_id": ""}, is_active=1
    )
    assert created.type == "ConversationAlerts"
    constraint = next(c for c in AppSettingsModel.__table_args__ if getattr(c, "name", "") == "app_settings_type_check")
    assert "'ConversationAlerts'" in str(constraint.sqltext)


def test_the_setting_offers_its_fields():
    schema = get_schema_for_type("ConversationAlerts")
    assert schema is not None
    assert {f.name: f.required for f in schema.fields} == {
        "agent_id": True,
        "hostility_limit": False,
        "slack_channel": False,
        "email_recipients": False,
        "app_link": True,
    }


def _alert(**changes):
    values = {
        "conversation_id": "c1",
        "live": True,
        "agent_name": "Billing Assistant",
        "score": 82,
        "reason": "Bad words used",
        "url": "https://ga.example.com/transcripts?conversation=c1",
    }
    return alerts.ConversationAlert(**{**values, **changes})


def test_the_message_says_what_happened_and_links_to_the_chat():
    assert _alert().text == (
        "Hostile chat, still live\n"
        "Agent: Billing Assistant\n"
        "Score: 82 out of 100\n"
        "Reason: Bad words used\n"
        "Open the chat: https://ga.example.com/transcripts?conversation=c1"
    )
    finished = _alert(live=False, reason=None, url=None)
    assert finished.text == "Hostile chat, finished\nAgent: Billing Assistant\nScore: 82 out of 100\nChat ID: c1"
    assert finished.subject == "Hostile chat, finished: Billing Assistant"


def test_an_agent_name_cannot_break_the_subject_or_mention_people_in_slack():
    alert = _alert(agent_name="<!channel>\nBilling")
    assert alert.subject == "Hostile chat, still live: <!channel> Billing"
    assert "Agent: &lt;!channel&gt; Billing\n" in alert.slack_text
    assert "<p>Agent: &lt;!channel&gt; Billing</p>" in alert.html


@pytest.mark.parametrize("raw, label", [
    ("bad words used", "Bad words used"),
    ("Frustrated Customer", "Frustrated customer"),
    ("Other", None),
    ("Customer said: call me on 555-0100", None),
    (None, None),
])
def test_only_listed_reasons_leave_the_app(raw, label):
    assert alerts.reason_label(raw) == label


@pytest.mark.parametrize("raw, limit", [(70, 70), (1, 1), (100, 100), (0, 50), (101, 50), ("abc", 50), (None, 50)])
def test_an_unusable_limit_counts_as_50(raw, limit):
    assert alerts.alert_limit({"hostility_limit": raw}) == limit


def test_the_link_needs_a_web_address():
    chat = uuid4()
    assert alerts.conversation_url("https://ga.example.com/", chat) == (
        f"https://ga.example.com/transcripts?conversation={chat}")
    assert alerts.conversation_url("javascript:alert(1)", chat) is None
    assert alerts.conversation_url("", chat) is None


def test_the_newest_active_setting_for_the_agent_decides():
    agent = uuid4()

    def row(channel, updated_at, is_active=1, agent_id=agent):
        return SimpleNamespace(is_active=is_active, updated_at=updated_at,
                               values={"agent_id": str(agent_id), "slack_channel": channel})

    rows = [row("#new", "2026-06-01"), row("#old", "2026-01-01"), row("#off", "2026-07-01", is_active=0),
            row("#other", "2026-08-01", agent_id=uuid4())]
    assert alerts.matching_values(rows, agent)["slack_channel"] == "#new"
    assert alerts.matching_values(rows, uuid4()) == {}
    assert alerts.matching_values(rows, None) == {}


def _recipients(**changes):
    values = {"emails": [], "slack_channel": None, "slack_token": None}
    return AlertRecipients(**{**values, **changes})


@pytest.mark.asyncio
@pytest.mark.parametrize("error, outcome", [
    (None, "sent"),
    (SlackApiError("not_in_channel"), "failed"),
    (asyncio.TimeoutError(), "unknown"),
])
async def test_slack_is_failed_only_when_it_clearly_refused(monkeypatch, error, outcome):
    connector = MagicMock()
    connector.return_value.sanitize_channel = AsyncMock()
    connector.return_value.send_slack_message = AsyncMock(side_effect=error)
    monkeypatch.setattr(alerts, "SlackConnector", connector)

    result = await alerts.deliver(_alert(), _recipients(slack_channel="#alerts", slack_token="xoxb-t"), AsyncMock())

    assert result == {"slack": outcome}
    connector.assert_called_once_with("xoxb-t", "#alerts", verify_ssl=True)
    connector.return_value.send_slack_message.assert_awaited_once_with(_alert().slack_text)


@pytest.mark.asyncio
@pytest.mark.parametrize("send, outcome", [
    ({"return_value": {"sent": True}}, "sent"),
    ({"return_value": {"sent": False}}, "off"),
    ({"side_effect": SMTPConnectError("refused")}, "failed"),
    ({"side_effect": SMTPServerDisconnected("gone")}, "unknown"),
])
async def test_email_is_failed_only_when_nothing_went_out(send, outcome):
    email = SimpleNamespace(send=AsyncMock(**send))

    result = await alerts.deliver(_alert(), _recipients(emails=["lead@example.com"]), email)

    assert result == {"email": outcome}
    assert email.send.await_args.kwargs["to"] == ["lead@example.com"]
    assert email.send.await_args.kwargs["subject"] == "Hostile chat, still live: Billing Assistant"
