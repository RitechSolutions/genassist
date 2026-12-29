import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from typing import Any, Optional

import aiohttp
from aiosmtplib import SMTPAuthenticationError, SMTPConnectError, SMTPRecipientsRefused, SMTPResponseException

from app.core.utils.enums.negative_conversation_reason import NegativeConversationReason
from app.modules.integration.slack import SlackApiError, SlackConnector
from app.schemas.dynamic_form_schemas.app_settings_schemas import DEFAULT_HOSTILITY_LIMIT
from app.services.email import EMAIL_OFF, NO_SMTP
from app.services.ml_run_alerts import (
    AlertRecipients,
    active_values,
    load_recipients,
    send_email,
    send_slack,
    slack_escape,
    text_to_html,
    web_app_base,
)
from app.services.realtime_notifications import transcript_conversation_notification_url

logger = logging.getLogger(__name__)

SENT = "sent"
FAILED = "failed"
UNKNOWN = "unknown"
OFF = "off"
SLACK_TIMEOUT_SECONDS = 30

# The server said no, or was never reached: nothing went out, so trying again is safe.
_EMAIL_REFUSED = (SMTPConnectError, SMTPResponseException, SMTPRecipientsRefused)
_SLACK_REFUSED = (SlackApiError, aiohttp.ClientConnectorError)

CONNECTED = {"success": True, "message": "Connection successful."}
_TOKEN_REJECTED = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"}
_EMAIL_PROBLEMS = {
    EMAIL_OFF: "Email sending is switched off on the server.",
    NO_SMTP: "No mail server is set up on the server.",
}

_REASON_LABELS = {
    reason.value.lower(): reason.value.capitalize()
    for reason in NegativeConversationReason
    if reason is not NegativeConversationReason.OTHER
}


@dataclass(frozen=True)
class Channel:
    target: str
    mark: str


CHANNELS = {
    "slack": Channel("slack_channel", "hostility_slack_alerted_at"),
    "email": Channel("email_recipients", "hostility_email_alerted_at"),
}


def pending_channels(rows: Any, agent_id: Any, conversation: Any) -> dict[str, dict]:
    pending: dict[str, dict] = {}
    for name, channel in CHANNELS.items():
        if agent_id is None or getattr(conversation, channel.mark) is not None:
            continue
        values = active_values(
            [r for r in rows or [] if isinstance(r.values, dict) and r.values.get("channel") == name]
        )
        if values.get("agent_id") == str(agent_id):
            pending[name] = {key: values.get(key) for key in (channel.target, "hostility_limit", "app_link")}
    return pending


def alert_limit(values: dict) -> int:
    try:
        limit = int(values.get("hostility_limit"))
    except (TypeError, ValueError):
        return DEFAULT_HOSTILITY_LIMIT
    return limit if 1 <= limit <= 100 else DEFAULT_HOSTILITY_LIMIT


def reason_label(raw: Any) -> Optional[str]:
    return _REASON_LABELS.get(str(raw or "").strip().lower())


def conversation_url(app_link: Optional[str], conversation_id: Any) -> Optional[str]:
    base = web_app_base(app_link)
    return f"{base}{transcript_conversation_notification_url(conversation_id)}" if base else None


@dataclass(frozen=True)
class ConversationAlert:
    conversation_id: str
    live: bool
    agent_name: str
    score: int
    reason: Optional[str]
    url: Optional[str]

    @property
    def _headline(self) -> str:
        return f"Hostile chat, {'still live' if self.live else 'finished'}"

    @property
    def _agent(self) -> str:
        return " ".join(self.agent_name.split())

    @property
    def subject(self) -> str:
        return f"{self._headline}: {self._agent}"

    @property
    def text(self) -> str:
        lines = [self._headline, f"Agent: {self._agent}", f"Score: {self.score} out of 100"]
        if self.reason:
            lines.append(f"Reason: {self.reason}")
        lines.append(f"Open the chat: {self.url}" if self.url else f"Chat ID: {self.conversation_id}")
        return "\n".join(lines)

    @property
    def slack_text(self) -> str:
        return slack_escape(self.text)

    @property
    def html(self) -> str:
        return text_to_html(self.text)


async def _attempt(channel: str, refused: tuple, send: Any) -> str:
    try:
        sent = await send
    except refused:
        logger.warning("Conversation alert: %s refused it", channel, exc_info=True)
        return FAILED
    except Exception:
        logger.warning("Conversation alert: %s gave no clear answer, counted as sent", channel, exc_info=True)
        return UNKNOWN
    if not sent:
        logger.warning("Conversation alert: %s is switched off or not set up", channel)
        return OFF
    return SENT


async def deliver(alert: ConversationAlert, recipients: AlertRecipients, email_service: Any) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    if recipients.emails:
        outcomes["email"] = await _attempt("email", _EMAIL_REFUSED, send_email(alert, recipients, email_service))
    if recipients.slack_channel and recipients.slack_token:
        slack = send_slack(alert, recipients, partial(SlackConnector, verify_ssl=True))
        outcomes["slack"] = await _attempt("Slack", _SLACK_REFUSED, asyncio.wait_for(slack, SLACK_TIMEOUT_SECONDS))
    elif recipients.slack_channel:
        logger.warning("Conversation alert: a Slack channel is set but no active Slack App Setting has a bot token")
    return outcomes


def _failed(message: str) -> dict:
    return {"success": False, "message": message}


async def _check_email(email_service: Any) -> dict:
    try:
        problem = await email_service.check_connection()
    except SMTPAuthenticationError:
        logger.warning("Conversation alert check: the mail server refused the sign-in", exc_info=True)
        return _failed("The mail server didn't accept the sign-in. Check the mail settings in Configuration Vars.")
    except Exception:
        logger.warning("Conversation alert check: the mail server gave no clear answer", exc_info=True)
        return _failed("The mail server didn't answer. Try again in a moment.")
    return _failed(_EMAIL_PROBLEMS[problem]) if problem else CONNECTED


async def _check_slack(target: str, app_settings_repo: Any) -> dict:
    if not target:
        return _failed("Slack channel is required.")
    token = (await load_recipients(app_settings_repo, {"slack_channel": target})).slack_token
    if not token:
        return _failed("No Slack bot token is saved. Add one in Configuration Vars.")
    connector = SlackConnector(token, target, verify_ssl=True)
    person = connector.targets_person
    lookup = connector.lookup_user_by_email(target, also_needs="im:write") if person else connector.is_in_channel()
    try:
        found = await asyncio.wait_for(lookup, SLACK_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.warning("Conversation alert check: Slack refused or gave no answer", exc_info=True)
        error = exc.error if isinstance(exc, SlackApiError) else None
        if error in _TOKEN_REJECTED:
            return _failed("Slack didn't accept the bot token. Check it in Configuration Vars.")
        if error == "missing_scope" and not person:
            return CONNECTED
        if error == "missing_scope":
            return _failed(
                "The Slack bot can't message people. Use a channel, or add users:read.email and im:write to the bot."
            )
        if error == "users_not_found":
            return _failed(f"Slack can't find {target}. Check the address, then test again.")
        return _failed("Slack didn't answer. Try again in a moment.")
    if not found:
        return _failed(f"The bot is not in {target}. Invite it to the channel, then test again.")
    return CONNECTED


async def check_connection(channel: str, target: str, app_settings_repo: Any, email_service: Any) -> dict:
    if channel == "email":
        return await _check_email(email_service)
    return await _check_slack(target.strip(), app_settings_repo)
