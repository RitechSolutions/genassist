"""The Google Drive connector hands out a valid access token and renews it when it expires."""

import logging
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest

from app.core.utils.encryption_utils import decrypt_key, encrypt_key
from app.modules.integration.google_drive_connector import (
    GOOGLE_TOKEN_URL,
    NOT_A_DRIVE_SOURCE_MESSAGE,
    NOT_CONNECTED_MESSAGE,
    RECONNECT_MESSAGE,
    GoogleDriveConnectionError,
    GoogleDriveConnector,
)
from app.services.datasources import DataSourceService

DATA_SOURCE_ID = uuid.uuid4()
APP_SETTINGS_ID = str(uuid.uuid4())
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"


class StoredDataSources:
    """Stands in for the database table behind the real data source service."""

    def __init__(self, source_type: str, connection_data: dict):
        self.row = SimpleNamespace(
            id=DATA_SOURCE_ID,
            name="Team files",
            source_type=source_type,
            is_active=1,
            connection_data=connection_data,
            connection_status=None,
        )
        self.saves = []

    async def get_by_id(self, data_source_id):
        return self.row

    async def update(self, data_source_id, update_data):
        self.saves.append(update_data)
        for field, value in update_data.items():
            setattr(self.row, field, value)
        return self.row


def _connected(expires_in: timedelta, source_type: str = "google_drive") -> StoredDataSources:
    return StoredDataSources(
        source_type,
        {
            "access_token": encrypt_key("access-old"),
            "refresh_token": encrypt_key("refresh-1"),
            "expires_at": (datetime.now() + expires_in).isoformat(),
            "app_settings_id": APP_SETTINGS_ID,
            "user_email": "user@example.com",
        },
    )


def _google_settings():
    service = AsyncMock()
    service.get_by_id.return_value = SimpleNamespace(
        values={"gmail_client_id": "client-1", "gmail_client_secret": "secret-1"}
    )
    return service


class Google:
    """Answers the token renewal and Drive calls, and keeps what it was asked."""

    def __init__(self, renewal_status: int = 200, rejected_tokens=()):
        self.renewal_status = renewal_status
        self.rejected_tokens = set(rejected_tokens)
        self.renewals = []
        self.drive_calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            return self._renew(request)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        self.drive_calls.append(token)
        status = 401 if token in self.rejected_tokens else 200
        return httpx.Response(status, json={"files": []})

    def _renew(self, request: httpx.Request) -> httpx.Response:
        self.renewals.append({key: values[0] for key, values in parse_qs(request.content.decode()).items()})
        if self.renewal_status != 200:
            return httpx.Response(self.renewal_status, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "access-new", "expires_in": 3600})


def _connector(stored: StoredDataSources, google: Google) -> GoogleDriveConnector:
    return GoogleDriveConnector(
        DATA_SOURCE_ID,
        data_sources=DataSourceService(repository=stored),
        app_settings=_google_settings(),
        transport=httpx.MockTransport(google),
    )


@pytest.mark.asyncio
async def test_a_saved_access_that_is_still_valid_is_used_as_it_is():
    stored, google = _connected(timedelta(minutes=30)), Google()

    token = await _connector(stored, google).access_token()

    assert token == "access-old"
    assert google.renewals == []
    assert stored.saves == []


@pytest.mark.asyncio
async def test_an_expired_access_is_renewed_with_the_saved_sign_in():
    stored, google = _connected(timedelta(minutes=-1)), Google()

    token = await _connector(stored, google).access_token()

    assert token == "access-new"
    assert google.renewals == [
        {
            "grant_type": "refresh_token",
            "refresh_token": "refresh-1",
            "client_id": "client-1",
            "client_secret": "secret-1",
        }
    ]


@pytest.mark.asyncio
async def test_an_access_about_to_expire_is_renewed_early():
    stored, google = _connected(timedelta(minutes=2)), Google()

    token = await _connector(stored, google).access_token()

    assert token == "access-new"


@pytest.mark.asyncio
async def test_a_renewed_access_is_saved_encrypted_and_keeps_the_rest_of_the_connection():
    stored, google = _connected(timedelta(minutes=-1)), Google()
    refresh_token_as_stored = stored.row.connection_data["refresh_token"]

    await _connector(stored, google).access_token()

    saved = stored.saves[0]["connection_data"]
    assert saved["access_token"] != "access-new"
    assert decrypt_key(saved["access_token"]) == "access-new"
    assert saved["refresh_token"] == refresh_token_as_stored
    assert saved["app_settings_id"] == APP_SETTINGS_ID
    assert saved["user_email"] == "user@example.com"
    assert datetime.fromisoformat(saved["expires_at"]) > datetime.now() + timedelta(minutes=50)
    assert set(stored.saves[0]) <= {"connection_data", "connection_status"}


@pytest.mark.asyncio
async def test_the_next_call_after_a_renewal_uses_the_saved_access():
    stored, google = _connected(timedelta(minutes=-1)), Google()
    connector = _connector(stored, google)

    await connector.access_token()
    token = await connector.access_token()

    assert token == "access-new"
    assert len(google.renewals) == 1


@pytest.mark.asyncio
async def test_a_sign_in_google_no_longer_accepts_asks_the_user_to_connect_again():
    stored, google = _connected(timedelta(minutes=-1)), Google(renewal_status=400)

    with pytest.raises(GoogleDriveConnectionError) as refused:
        await _connector(stored, google).access_token()

    assert str(refused.value) == RECONNECT_MESSAGE
    assert stored.saves == []


@pytest.mark.asyncio
async def test_a_drive_call_google_rejects_is_repeated_once_with_a_renewed_access():
    stored, google = _connected(timedelta(minutes=30)), Google(rejected_tokens={"access-old"})

    response = await _connector(stored, google).request("GET", DRIVE_FILES_URL)

    assert response.status_code == 200
    assert google.drive_calls == ["access-old", "access-new"]
    assert len(google.renewals) == 1


@pytest.mark.asyncio
async def test_a_data_source_of_another_type_is_refused():
    stored, google = _connected(timedelta(minutes=30), source_type="gmail"), Google()

    with pytest.raises(GoogleDriveConnectionError) as refused:
        await _connector(stored, google).access_token()

    assert str(refused.value) == NOT_A_DRIVE_SOURCE_MESSAGE


@pytest.mark.asyncio
async def test_a_data_source_that_never_finished_signing_in_is_refused():
    stored = StoredDataSources("google_drive", {"app_settings_id": APP_SETTINGS_ID})

    with pytest.raises(GoogleDriveConnectionError) as refused:
        await _connector(stored, Google()).access_token()

    assert str(refused.value) == NOT_CONNECTED_MESSAGE


@pytest.mark.asyncio
async def test_no_token_or_secret_is_written_to_the_logs(caplog):
    stored, google = _connected(timedelta(minutes=-1)), Google()

    with caplog.at_level(logging.DEBUG):
        await _connector(stored, google).request("GET", DRIVE_FILES_URL)

    logged = caplog.text
    for secret in ("access-old", "access-new", "refresh-1", "secret-1"):
        assert secret not in logged


@pytest.mark.asyncio
async def test_a_renewal_raises_no_warning(caplog):
    stored, google = _connected(timedelta(minutes=-1)), Google()

    with caplog.at_level(logging.WARNING):
        await _connector(stored, google).access_token()

    assert caplog.records == []
