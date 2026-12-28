import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from typing import Any, Optional

import aiohttp
from aiosmtplib import SMTPConnectError, SMTPRecipientsRefused, SMTPResponseException

from app.core.utils.enums.negative_conversation_reason import NegativeConversationReason
from app.modules.integration.slack import SlackApiError, SlackConnector
from app.schemas.dynamic_form_schemas.app_settings_schemas import DEFAULT_HOSTILITY_LIMIT
from app.services.ml_run_alerts import (
    AlertRecipients,
    active_values,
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

_REASON_LABELS = {
    reason.value.lower(): reason.value.capitalize()
    for reason in NegativeConversationReason
    if reason is not NegativeConversationReason.OTHER
}


def matching_values(rows: Any, agent_id: Any) -> dict:
    if agent_id is None:
        return {}
    return active_values(
        [r for r in rows or [] if isinstance(r.values, dict) and r.values.get("agent_id") == str(agent_id)]
    )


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
