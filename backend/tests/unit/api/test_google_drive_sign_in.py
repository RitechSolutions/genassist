"""The Google sign-in callback saves a Google Drive connection only when Drive access was granted."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.v1.routes import gmail as gmail_route
from app.core.utils.google_drive import GOOGLE_DRIVE_FILE_SCOPE, has_drive_file_access, is_google_drive_source
from app.schemas.dynamic_form_schemas import DATA_SOURCE_SCHEMAS_DICT

EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
APP_SETTINGS_ID = str(uuid.uuid4())


def _data_sources(source_type: str):
    service = AsyncMock()
    service.get_by_id.side_effect = lambda data_source_id, *args, **kwargs: SimpleNamespace(
        id=data_source_id,
        name="Team files",
        source_type=source_type,
        is_active=0,
        connection_data={"app_settings_id": APP_SETTINGS_ID},
    )
    return service


def _google_answers(monkeypatch, granted_scope: str):
    async def fake_access_token(**kwargs):
        return {
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "expires_at": "2030-01-01T00:00:00",
            "scope": granted_scope,
            "app_settings_id": kwargs["app_settings_id"],
        }

    async def fake_user_email(access_token):
        return "user@example.com"

    monkeypatch.setattr(gmail_route, "get_access_token", fake_access_token)
    monkeypatch.setattr(gmail_route, "get_user_email", fake_user_email)


async def _sign_in(service):
    request = gmail_route.GmailAuthRequest(
        code="code-1", state=str(uuid.uuid4()), redirect_uri="http://localhost/gauth/callback"
    )
    return await gmail_route.store_oauth_code(
        request, data_source_service=service, app_settings_service=AsyncMock()
    )


def test_google_drive_is_offered_as_a_data_source_type():
    assert DATA_SOURCE_SCHEMAS_DICT["google_drive"]["name"] == "Google Drive"


def test_only_the_google_drive_type_counts_as_a_drive_connection():
    assert is_google_drive_source("google_drive")
    assert is_google_drive_source("Google_Drive")
    assert not is_google_drive_source("gmail")
    assert not is_google_drive_source(None)


def test_drive_access_is_found_only_as_a_whole_scope():
    assert has_drive_file_access(f"{EMAIL_SCOPE} {GOOGLE_DRIVE_FILE_SCOPE}")
    assert not has_drive_file_access(EMAIL_SCOPE)
    assert not has_drive_file_access(f"{GOOGLE_DRIVE_FILE_SCOPE}.extra")
    assert not has_drive_file_access(None)


@pytest.mark.asyncio
async def test_a_drive_sign_in_with_drive_access_is_saved_as_connected(monkeypatch):
    service = _data_sources("google_drive")
    _google_answers(monkeypatch, f"{EMAIL_SCOPE} {GOOGLE_DRIVE_FILE_SCOPE}")

    response = await _sign_in(service)

    assert response.status == "success"
    saved = service.update.await_args.kwargs["datasource_update"]
    assert saved.source_type == "google_drive"
    assert saved.is_active == 1
    assert saved.connection_data["app_settings_id"] == APP_SETTINGS_ID
    assert saved.connection_data["user_email"] == "user@example.com"


@pytest.mark.asyncio
async def test_a_drive_sign_in_without_drive_access_is_refused_and_not_saved(monkeypatch):
    service = _data_sources("google_drive")
    _google_answers(monkeypatch, EMAIL_SCOPE)

    with pytest.raises(HTTPException) as refused:
        await _sign_in(service)

    assert refused.value.status_code == 400
    assert "Google Drive access was not granted" in refused.value.detail
    service.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_gmail_sign_in_is_saved_as_before(monkeypatch):
    service = _data_sources("gmail")
    _google_answers(monkeypatch, EMAIL_SCOPE)

    response = await _sign_in(service)

    assert response.status == "success"
    saved = service.update.await_args.kwargs["datasource_update"]
    assert saved.source_type == "gmail"
    assert saved.is_active == 1
