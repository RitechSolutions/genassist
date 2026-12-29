import asyncio
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from aiosmtplib import SMTPAuthenticationError, SMTPConnectError, SMTPServerDisconnected
from multidict import CIMultiDict

from app.api.v1.routes import app_settings as app_settings_routes
from app.core.exceptions.exception_classes import AppException
from app.core.permissions.constants import Permissions as P
from app.core.utils.bi_utils import make_async_web_call
from app.db.models.app_settings import AppSettingsModel
from app.modules.integration.slack import SlackApiError
from app.schemas.app_settings import AppSettingsCreate, AppSettingsType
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


AGENT = uuid4()


def _alert_row(channel, updated_at="2026-06-01", is_active=1, agent_id=AGENT):
    values = {"agent_id": str(agent_id), "hostility_limit": 70, "slack_channel": "#alerts",
              "email_recipients": "lead@example.com", "app_link": "https://ga.example.com"}
    return SimpleNamespace(is_active=is_active, updated_at=updated_at,
                           values={**values, "channel": channel} if channel else values)


def _chat(slack=None, email=None):
    return SimpleNamespace(hostility_slack_alerted_at=slack, hostility_email_alerted_at=email)


def test_each_channel_alerts_only_its_own_target():
    rows = [_alert_row("slack"), _alert_row("email")]
    shared = {"hostility_limit": 70, "app_link": "https://ga.example.com"}

    assert alerts.pending_channels(rows, AGENT, _chat()) == {
        "slack": {"slack_channel": "#alerts", **shared}, "email": {"email_recipients": "lead@example.com", **shared}}


@pytest.mark.parametrize("rows, agent_id, chat, pending", [
    ([_alert_row("slack"), _alert_row("email")], AGENT, _chat(slack="2026-12-28"), ["email"]),
    ([_alert_row("slack"), _alert_row("email")], AGENT, _chat(slack="2026-12-28", email="2026-12-28"), []),
    ([_alert_row(None)], AGENT, _chat(), []),
    ([_alert_row("slack", "2026-07-01", agent_id=uuid4()), _alert_row("slack")], AGENT, _chat(), []),
    ([_alert_row("slack", "2026-07-01", agent_id=uuid4(), is_active=0), _alert_row("slack")], AGENT, _chat(), ["slack"]),
    ([_alert_row("slack")], None, _chat(), []),
], ids=["slack alerted", "both alerted", "no channel saved", "newest is another agent's", "newest is off", "no agent"])
def test_only_channels_still_to_alert_this_agents_chat_are_pending(rows, agent_id, chat, pending):
    assert list(alerts.pending_channels(rows, agent_id, chat)) == pending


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


SLACK_API = "https://slack.com/api/"
FIRST_CHANNELS_URL = SLACK_API + "users.conversations?types=public_channel%2Cprivate_channel&exclude_archived=true&limit=200"
PASSED = {"success": True, "message": "Connection successful."}
TOKEN_REJECTED = "Slack didn't accept the bot token. Check it in Configuration Vars."
SLACK_SILENT = "Slack didn't answer. Try again in a moment."
NO_DIRECT_MESSAGES = (
    "The Slack bot can't message people. Use a channel, or add users:read.email and im:write to the bot.")


def _failed(message):
    return {"success": False, "message": message}


def _channels(*channels, cursor=""):
    return {"ok": True, "channels": [{"id": channel_id, "name": name} for channel_id, name in channels],
            "response_metadata": {"next_cursor": cursor}}


def _refusal(error):
    return {"ok": False, "error": error}


PERSON = {"ok": True, "user": {"id": "U1"}}


@pytest.fixture
def slack(monkeypatch):
    answers, urls, response_headers = [], [], CIMultiDict()

    async def web_call(method, url, headers, payload, verify_ssl=False, include_headers=False):
        urls.append(url)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        response = {"status": 200, "data": answer}
        return {**response, "headers": response_headers} if include_headers else response

    monkeypatch.setattr("app.modules.integration.slack.make_async_web_call", web_call)
    return SimpleNamespace(answers=answers, urls=urls, response_headers=response_headers)


def _slack_settings(*tokens):
    rows = [SimpleNamespace(is_active=1, updated_at="2026-12-28", values={"slack_bot_token": t}) for t in tokens]
    return SimpleNamespace(get_by_type=AsyncMock(return_value=rows))


@pytest.mark.asyncio
@pytest.mark.parametrize("target, answer, result", [
    ("#support-alerts", _channels(("C1", "support-alerts")), PASSED),
    (" Support-Alerts ", _channels(("C1", "support-alerts")), PASSED),
    ("C1", _channels(("C1", "support-alerts")), PASSED),
    ("#support-alerts", _refusal("missing_scope"), PASSED),
    ("#private", _channels(("C1", "support-alerts")),
     _failed("The bot is not in #private. Invite it to the channel, then test again.")),
    ("#support-alerts", _refusal("invalid_auth"), _failed(TOKEN_REJECTED)),
    ("#support-alerts", _refusal("not_authed"), _failed(TOKEN_REJECTED)),
    ("#support-alerts", _refusal("account_inactive"), _failed(TOKEN_REJECTED)),
    ("#support-alerts", _refusal("token_revoked"), _failed(TOKEN_REJECTED)),
    ("#support-alerts", _refusal("token_expired"), _failed(TOKEN_REJECTED)),
    ("#support-alerts", _refusal("ratelimited"), _failed(SLACK_SILENT)),
    ("#support-alerts", aiohttp.ClientConnectionError("no route"), _failed(SLACK_SILENT)),
])
async def test_a_slack_channel_check_only_lists_the_bots_channels(slack, target, answer, result):
    slack.answers.append(answer)

    assert await alerts.check_connection("slack", target, _slack_settings("xoxb-t"), None) == result

    assert slack.urls == [FIRST_CHANNELS_URL]


@pytest.mark.asyncio
async def test_a_channel_on_a_later_page_is_found(slack):
    slack.answers += [_channels(("C1", "general"), cursor="p2="), _channels(("C2", "support-alerts"))]

    assert await alerts.check_connection("slack", "#support-alerts", _slack_settings("xoxb-t"), None) == PASSED

    assert slack.urls == [FIRST_CHANNELS_URL, FIRST_CHANNELS_URL + "&cursor=p2%3D"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, scopes, result", [
    (PERSON, "users:read.email,im:write", PASSED),
    (PERSON, "im:write , users:read.email", PASSED),
    (PERSON, "users:read.email,mpim:write", _failed(NO_DIRECT_MESSAGES)),
    (PERSON, None, PASSED),
    (_refusal("users_not_found"), "users:read.email",
     _failed("Slack can't find lead@example.com. Check the address, then test again.")),
    (_refusal("missing_scope"), "im:write", _failed(NO_DIRECT_MESSAGES)),
    (_refusal("invalid_auth"), None, _failed(TOKEN_REJECTED)),
])
async def test_a_slack_person_check_only_looks_the_person_up(slack, answer, scopes, result):
    slack.answers.append(answer)
    if scopes is not None:
        slack.response_headers["X-OAuth-Scopes"] = scopes

    assert await alerts.check_connection("slack", "lead@example.com", _slack_settings("xoxb-t"), None) == result

    assert slack.urls == [SLACK_API + "users.lookupByEmail?email=lead@example.com"]


@pytest.mark.asyncio
async def test_a_web_call_hands_out_response_headers_only_when_asked():
    async def answer(_):
        return web.json_response({"ok": True}, headers={"X-OAuth-Scopes": "im:write"})

    app = web.Application()
    app.router.add_get("/", answer)
    async with TestServer(app) as server:
        url = str(server.make_url("/"))
        plain = await make_async_web_call("GET", url, {}, None)
        detailed = await make_async_web_call("GET", url, {}, None, include_headers=True)

    assert plain == {"status": 200, "data": {"ok": True}}
    assert detailed["headers"]["x-oauth-scopes"] == "im:write"


@pytest.mark.asyncio
@pytest.mark.parametrize("target, settings, message", [
    ("#support-alerts", _slack_settings(), "No Slack bot token is saved. Add one in Configuration Vars."),
    ("  ", _slack_settings("xoxb-t"), "Slack channel is required."),
])
async def test_slack_is_not_asked_without_a_token_or_a_channel(slack, target, settings, message):
    assert await alerts.check_connection("slack", target, settings, None) == _failed(message)

    assert slack.urls == []


@pytest.mark.asyncio
async def test_a_slack_that_never_answers_ends_the_check(monkeypatch):
    async def silent(**_):
        await asyncio.sleep(5)

    monkeypatch.setattr("app.modules.integration.slack.make_async_web_call", silent)
    monkeypatch.setattr(alerts, "SLACK_TIMEOUT_SECONDS", 0.01)

    assert await alerts.check_connection(
        "slack", "#support-alerts", _slack_settings("xoxb-t"), None) == _failed(SLACK_SILENT)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, result", [
    ({"return_value": None}, PASSED),
    ({"return_value": "EMAIL_ENABLED is False"}, _failed("Email sending is switched off on the server.")),
    ({"return_value": "no SMTP config"}, _failed("No mail server is set up on the server.")),
    ({"side_effect": SMTPAuthenticationError(535, "bad password for bot@example.com")},
     _failed("The mail server didn't accept the sign-in. Check the mail settings in Configuration Vars.")),
    ({"side_effect": SMTPConnectError("mail.internal refused")},
     _failed("The mail server didn't answer. Try again in a moment.")),
])
async def test_an_email_check_answers_in_plain_words(answer, result):
    email = SimpleNamespace(check_connection=AsyncMock(**answer))

    assert await alerts.check_connection("email", "lead@example.com", None, email) == result


def _request(granted):
    return SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(permissions=granted)))


@pytest.mark.asyncio
async def test_only_a_user_who_may_manage_app_settings_can_run_the_check():
    route = next(r for r in app_settings_routes.router.routes if r.path == "/conversation-alerts/test-connection")
    calls = [dependency.dependency for dependency in route.dependencies]
    assert app_settings_routes.auth in calls
    [check_permissions] = [call for call in calls if call is not app_settings_routes.auth]

    with pytest.raises(AppException):
        await check_permissions(_request([P.AppSettings.READ]))
    await check_permissions(_request([P.AppSettings.READ, P.AppSettings.CREATE, P.AppSettings.UPDATE]))
