import hashlib
import hmac
import time
from typing import Dict, Any, Optional
import logging
from urllib.parse import urlencode

from app.core.utils.bi_utils import make_async_web_call

logger = logging.getLogger(__name__)


class SlackApiError(Exception):
    """Raised when the Slack API returns a logical error (``ok: false``)."""

    def __init__(self, message: str, error: str = "unknown_error"):
        super().__init__(message)
        self.error = error


class SlackConnector:

    def __init__(self, token: str, channel: str, verify_ssl: bool = False):
        self.token = token
        self.channel = channel
        self.verify_ssl = verify_ssl
        self.base_url = "https://slack.com/api"

    @property
    def targets_person(self) -> bool:
        return isinstance(self.channel, str) and "@" in self.channel and "." in self.channel

    async def sanitize_channel(self) -> str:
        """Sanitize the channel name."""
        if self.targets_person:
            user_id = await self.lookup_user_by_email(self.channel)
            if user_id:
                channel_id = await self.open_conversation(user_id)
                if channel_id:
                    self.channel = channel_id
        return self.channel

    async def open_conversation(self, user_id: str) -> str:
        """Open a direct message conversation with a user."""
        url = f"{self.base_url}/conversations.open"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        payload = {"users": user_id}

        response = await make_async_web_call(
            method="POST", url=url, headers=headers, payload=payload, verify_ssl=self.verify_ssl
        )
        data = response.get("data") or {}
        if response["status"] != 200 or not data.get("ok"):
            slack_error = data.get("error", "unknown_error")
            message = f"Slack: can't open DM with user '{user_id}' ({slack_error})"
            logger.error(message)
            raise SlackApiError(message, slack_error)
        return data["channel"]["id"]

    async def lookup_user_by_email(self, email: str, also_needs: Optional[str] = None) -> str:
        """Look up a Slack user by email address."""
        url = f"{self.base_url}/users.lookupByEmail?email={email}"
        headers = {"Authorization": f"Bearer {self.token}"}

        response = await make_async_web_call(
            method="GET", url=url, headers=headers, payload=None, verify_ssl=self.verify_ssl,
            include_headers=bool(also_needs),
        )
        data = response.get("data") or {}
        if response["status"] != 200 or not data.get("ok"):
            slack_error = data.get("error", "unknown_error")
            message = f"Slack: can't find user by email '{email}' ({slack_error})"
            if slack_error == "missing_scope":
                message += "; bot token needs the 'users:read.email' scope"
            logger.error(message)
            raise SlackApiError(message, slack_error)
        granted = response["headers"].get("x-oauth-scopes") if also_needs else None
        if granted and also_needs not in [scope.strip() for scope in granted.split(",")]:
            message = f"Slack: bot token needs the '{also_needs}' scope"
            logger.error(message)
            raise SlackApiError(message, "missing_scope")
        return data["user"]["id"]

    async def is_in_channel(self) -> bool:
        name = self.channel.lstrip("#").lower()
        headers = {"Authorization": f"Bearer {self.token}"}
        params = {"types": "public_channel,private_channel", "exclude_archived": "true", "limit": 200}
        while True:
            response = await make_async_web_call(
                method="GET",
                url=f"{self.base_url}/users.conversations?{urlencode(params)}",
                headers=headers,
                payload=None,
                verify_ssl=self.verify_ssl,
            )
            data = response.get("data") or {}
            if response["status"] != 200 or not data.get("ok"):
                slack_error = data.get("error", "unknown_error")
                message = f"Slack: can't list the bot's channels ({slack_error})"
                logger.error(message)
                raise SlackApiError(message, slack_error)
            if any(c.get("id") == self.channel or c.get("name") == name for c in data.get("channels") or []):
                return True
            cursor = (data.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return False
            params["cursor"] = cursor

    async def send_slack_message(self, text: str) -> Dict[str, Any]:
        """Send a Slack message to a channel or user."""
        url = f"{self.base_url}/chat.postMessage"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        payload = {"channel": self.channel, "text": text}

        response = await make_async_web_call(
            method="POST", url=url, headers=headers, payload=payload, verify_ssl=self.verify_ssl
        )
        data = response.get("data") or {}
        if response["status"] != 200 or not data.get("ok"):
            slack_error = data.get("error", "unknown_error")
            message = (
                f"Slack: can't send to channel '{self.channel}' ({slack_error})"
            )
            logger.error(message)
            raise SlackApiError(message, slack_error)
        return response

def verify_slack_request(
    request_body: str,
    slack_signature: Optional[str],
    slack_timestamp: Optional[str],
    slack_signature_secret: str,
) -> bool:
    """Verify Slack request signature."""
    if not slack_signature or not slack_timestamp:
        return False

    if abs(time.time() - int(slack_timestamp)) > 60 * 5:
        return False

    sig_basestring = f"v0:{slack_timestamp}:{request_body}".encode("utf-8")
    my_signature = (
        "v0="
        + hmac.new(
            slack_signature_secret.encode("utf-8"), sig_basestring, hashlib.sha256
        ).hexdigest()
    )

    verified = hmac.compare_digest(my_signature, slack_signature)
    return verified
