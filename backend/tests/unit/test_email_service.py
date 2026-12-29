from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import email as email_module
from app.services.email import EmailService


@pytest.fixture
def smtp(monkeypatch):
    client = MagicMock()
    client.return_value.__aenter__ = AsyncMock()
    client.return_value.__aexit__ = AsyncMock(return_value=False)
    send = AsyncMock()
    monkeypatch.setattr(email_module.aiosmtplib, "SMTP", client)
    monkeypatch.setattr(email_module.aiosmtplib, "send", send)
    monkeypatch.setattr(email_module.settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(email_module.settings, "SMTP_HOST", None)
    monkeypatch.setattr(email_module.settings, "SMTP_TIMEOUT", 15)
    return SimpleNamespace(client=client, send=send)


def _service(**values):
    rows = [SimpleNamespace(is_active=1, values=values)] if values else []
    return EmailService(SimpleNamespace(repo=SimpleNamespace(get_by_type=AsyncMock(return_value=rows))))


MAIL_SERVER = {"smtp_host": "mail.example.com", "smtp_from_email": "bot@example.com",
               "smtp_user": "bot", "smtp_password": "pw"}


@pytest.mark.asyncio
async def test_a_check_needs_email_switched_on_and_a_mail_server(smtp, monkeypatch):
    assert await _service().check_connection() == "no SMTP config"

    monkeypatch.setattr(email_module.settings, "EMAIL_ENABLED", False)
    assert await _service(**MAIL_SERVER).check_connection() == "EMAIL_ENABLED is False"

    smtp.client.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("port, use_tls, start_tls", [(465, True, False), (587, False, True)])
async def test_a_check_signs_in_like_a_send_and_sends_nothing(smtp, port, use_tls, start_tls):
    service = _service(**MAIL_SERVER, smtp_port=port)
    connection = {"hostname": "mail.example.com", "port": port, "username": "bot", "password": "pw",
                  "use_tls": use_tls, "start_tls": start_tls, "timeout": 15}

    assert await service.check_connection() is None

    smtp.client.assert_called_once_with(**connection)
    smtp.client.return_value.__aenter__.assert_awaited_once()
    smtp.send.assert_not_called()

    await service.send(to="lead@example.com", subject="Hi", html_body="<p>Hi</p>")

    assert smtp.send.await_args.kwargs == {"recipients": ["lead@example.com"], **connection}
