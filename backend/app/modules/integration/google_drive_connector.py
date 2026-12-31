"""Google Drive connection: keeps a data source's Google sign-in usable."""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple
from uuid import UUID

import httpx

from app.core.utils.encryption_utils import decrypt_key
from app.core.utils.google_drive import is_google_drive_source
from app.schemas.datasource import DataSourceUpdate
from app.services.app_settings import AppSettingsService
from app.services.datasources import DataSourceService

logger = logging.getLogger(__name__)

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
RENEW_BEFORE_EXPIRY = timedelta(minutes=5)
DEFAULT_ACCESS_LIFETIME_SECONDS = 3600
REQUEST_TIMEOUT_SECONDS = 30

NOT_A_DRIVE_SOURCE_MESSAGE = "The selected data source is not a Google Drive connection."
NOT_CONNECTED_MESSAGE = "The Google Drive data source is not connected. Connect it first."
RECONNECT_MESSAGE = "Google Drive access has expired or was removed. Connect the data source again."
MISSING_CLIENT_MESSAGE = "The Google configuration of this data source has no client ID or client secret."
RENEWAL_FAILED_MESSAGE = "Google could not renew the Drive access. Try again."


class GoogleDriveConnectionError(Exception):
    """The Google Drive data source cannot be used; the message is safe to show."""


def needs_renewal(expires_at: Optional[str]) -> bool:
    """True when the saved access is missing its expiry time or is about to expire."""
    try:
        expiry_time = datetime.fromisoformat(expires_at or "")
    except ValueError:
        return True
    return datetime.now() >= expiry_time - RENEW_BEFORE_EXPIRY


def expiry_time_after(lifetime_seconds: Optional[int]) -> str:
    """The time a newly issued access expires, in the format the sign-in saves."""
    lifetime = timedelta(seconds=lifetime_seconds or DEFAULT_ACCESS_LIFETIME_SECONDS)
    return (datetime.now() + lifetime).isoformat()


class GoogleDriveConnector:
    """Gives a valid Google access token for one Google Drive data source."""

    def __init__(
        self,
        data_source_id: UUID,
        data_sources: Optional[DataSourceService] = None,
        app_settings: Optional[AppSettingsService] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.data_source_id = data_source_id
        self._data_sources = data_sources
        self._app_settings = app_settings
        self._transport = transport

    async def access_token(self) -> str:
        """A valid access token, renewed first when the saved one is about to expire."""
        connection = await self._stored_connection()
        saved_token = decrypt_key(connection.get("access_token"))
        can_use_saved_token = bool(saved_token) and not needs_renewal(connection.get("expires_at"))
        if can_use_saved_token:
            return saved_token
        return await self._renew(connection)

    async def request(self, method: str, url: str, **options: Any) -> httpx.Response:
        """Call a Google API with this connection's access, renewing once when Google rejects it."""
        response = await self._send(method, url, await self.access_token(), options)
        if response.status_code != httpx.codes.UNAUTHORIZED:
            return response
        renewed_token = await self._renew(await self._stored_connection())
        return await self._send(method, url, renewed_token, options)

    async def _send(self, method: str, url: str, token: str, options: Dict[str, Any]) -> httpx.Response:
        headers = {**options.get("headers", {}), "Authorization": f"Bearer {token}"}
        async with self._http_client() as client:
            return await client.request(method, url, **{**options, "headers": headers})

    async def _stored_connection(self) -> Dict[str, Any]:
        """The saved connection values, still encrypted as stored."""
        data_source = await self._data_source_service().get_by_id(self.data_source_id)
        if not data_source or not is_google_drive_source(data_source.source_type):
            raise GoogleDriveConnectionError(NOT_A_DRIVE_SOURCE_MESSAGE)
        connection = dict(data_source.connection_data or {})
        if not connection.get("refresh_token"):
            raise GoogleDriveConnectionError(NOT_CONNECTED_MESSAGE)
        return connection

    async def _renew(self, connection: Dict[str, Any]) -> str:
        """Ask Google for a new access token and save it on the data source."""
        client_id, client_secret = await self._google_client(connection.get("app_settings_id"))
        renewal = {
            "grant_type": "refresh_token",
            "refresh_token": decrypt_key(connection["refresh_token"]),
            "client_id": client_id,
            "client_secret": client_secret,
        }
        issued = await self._ask_google_for_access(renewal)
        await self._save_renewed_access(connection, issued)
        return issued["access_token"]

    async def _ask_google_for_access(self, renewal: Dict[str, str]) -> Dict[str, Any]:
        try:
            async with self._http_client() as client:
                response = await client.post(GOOGLE_TOKEN_URL, data=renewal)
        except httpx.HTTPError as error:
            logger.error("Google Drive access renewal did not reach Google: %s", type(error).__name__)
            raise GoogleDriveConnectionError(RENEWAL_FAILED_MESSAGE) from error

        was_refused = response.status_code in (httpx.codes.BAD_REQUEST, httpx.codes.UNAUTHORIZED)
        if was_refused:
            logger.warning("Google refused the Drive access renewal for data source %s", self.data_source_id)
            raise GoogleDriveConnectionError(RECONNECT_MESSAGE)
        if response.is_error:
            logger.error("Google Drive access renewal failed with status %s", response.status_code)
            raise GoogleDriveConnectionError(RENEWAL_FAILED_MESSAGE)

        issued = response.json()
        if not issued.get("access_token"):
            raise GoogleDriveConnectionError(RENEWAL_FAILED_MESSAGE)
        return issued

    async def _save_renewed_access(self, connection: Dict[str, Any], issued: Dict[str, Any]) -> None:
        """Save the new access; values left as stored stay encrypted as they are."""
        renewed = {
            **connection,
            "access_token": issued["access_token"],
            "expires_at": expiry_time_after(issued.get("expires_in")),
        }
        if issued.get("refresh_token"):
            renewed["refresh_token"] = issued["refresh_token"]
        await self._data_source_service().update(
            self.data_source_id, DataSourceUpdate(connection_data=renewed)
        )

    async def _google_client(self, app_settings_id: Optional[str]) -> Tuple[str, str]:
        """The Google client ID and secret this data source signs in with."""
        if not app_settings_id:
            raise GoogleDriveConnectionError(MISSING_CLIENT_MESSAGE)
        app_setting = await self._app_settings_service().get_by_id(UUID(str(app_settings_id)))
        values = app_setting.values if isinstance(app_setting.values, dict) else {}
        client_id = values.get("gmail_client_id")
        client_secret = values.get("gmail_client_secret")
        if not client_id or not client_secret:
            raise GoogleDriveConnectionError(MISSING_CLIENT_MESSAGE)
        return client_id, client_secret

    def _http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, transport=self._transport)

    def _data_source_service(self) -> DataSourceService:
        if self._data_sources is None:
            from app.dependencies.injector import injector

            self._data_sources = injector.get(DataSourceService)
        return self._data_sources

    def _app_settings_service(self) -> AppSettingsService:
        if self._app_settings is None:
            from app.dependencies.injector import injector

            self._app_settings = injector.get(AppSettingsService)
        return self._app_settings
