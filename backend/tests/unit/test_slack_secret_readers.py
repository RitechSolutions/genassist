import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

# Importing app.services.webhook first hits a pre-existing circular import; the route module avoids it.
import app.api.v1.routes.webhook  # noqa: F401
import app.modules.workflow.engine.nodes.slack_tool_node as slack_node_module
import app.services.webhook as webhook_module
from app.core.utils.encryption_utils import encrypt_key
from app.services.webhook import WebhookService


def _connector():
    connector = MagicMock()
    connector.return_value.sanitize_channel = AsyncMock()
    connector.return_value.send_slack_message = AsyncMock(return_value={"status": 200})
    return connector


@pytest.fixture
def slack_webhook(monkeypatch):
    connector = _connector()
    verify = MagicMock(return_value=True)
    monkeypatch.setattr(webhook_module, "SlackConnector", connector)
    monkeypatch.setattr(webhook_module, "verify_slack_request", verify)
    monkeypatch.setattr(webhook_module, "get_or_create_conversation",
                        AsyncMock(return_value=SimpleNamespace(id=uuid4())))
    monkeypatch.setattr(webhook_module, "process_conversation_update_with_agent",
                        AsyncMock(return_value=SimpleNamespace(messages=[SimpleNamespace(text="hello back")])))
    payload = json.dumps({"event": {"text": "hello", "channel": "C1"}})

    async def call(values):
        webhook = SimpleNamespace(
            app_settings=SimpleNamespace(values=values),
            agent=SimpleNamespace(operator_id=uuid4(), operator=SimpleNamespace(user_id=uuid4())))
        return await WebhookService(MagicMock(), MagicMock())._handle_slack_webhook(
            webhook, SimpleNamespace(headers={}), payload, "master", "v0=signature", "123")

    return SimpleNamespace(call=call, connector=connector, verify=verify, payload=payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [str, encrypt_key], ids=["plain", "encrypted"])
async def test_the_webhook_replies_with_a_plain_or_an_encrypted_token(slack_webhook, stored):
    result = await slack_webhook.call(
        {"slack_bot_token": stored("xoxb-test"), "slack_signing_secret": stored("sign-test")})

    assert result == {"ok": True}
    slack_webhook.verify.assert_called_once_with(slack_webhook.payload, "v0=signature", "123", "sign-test")
    slack_webhook.connector.assert_called_once_with(token="xoxb-test", channel="C1")
    slack_webhook.connector.return_value.send_slack_message.assert_awaited_once_with(text="hello back")


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", [{}, {"slack_signing_secret": ""}, {"slack_signing_secret": "   "},
                                    {"slack_signing_secret": encrypt_key("   ")}],
                         ids=["missing", "empty", "spaces", "encrypted-spaces"])
async def test_the_webhook_refuses_without_a_signing_secret(slack_webhook, secret):
    with pytest.raises(HTTPException) as refused:
        await slack_webhook.call({"slack_bot_token": "xoxb-test", **secret})

    assert refused.value.status_code == 500
    slack_webhook.verify.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [str, encrypt_key], ids=["plain", "encrypted"])
async def test_the_slack_step_sends_with_a_plain_or_an_encrypted_token(monkeypatch, stored):
    connector = _connector()
    app_settings_service = SimpleNamespace(get_by_id=AsyncMock(
        return_value=SimpleNamespace(values={"slack_bot_token": stored("xoxb-test")})))
    monkeypatch.setattr(slack_node_module, "SlackConnector", connector)
    monkeypatch.setattr(slack_node_module, "injector", SimpleNamespace(get=lambda _: app_settings_service))
    node = slack_node_module.SlackToolNode.__new__(slack_node_module.SlackToolNode)

    result = await node.process({"app_settings_id": str(uuid4()), "channel": "#alerts", "message": "hi"})

    assert result == {"status": 200}
    connector.assert_called_once_with(token="xoxb-test", channel="#alerts")
