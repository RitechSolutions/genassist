import asyncio
import base64
import logging
import os
import re
import tempfile
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Optional
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import UploadFile
from injector import inject

from app.core.config.settings import file_storage_settings, settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.tenant_scope import get_tenant_context
from app.core.utils.cache_headers import no_store_headers
from app.core.utils.file_manager_url_utils import first_file_manager_uuid_from_url
from app.core.utils.file_system_utils import get_safe_file_path
from app.core.utils.storage_path import configured_base_path, tenant_scoped_storage_prefix
from app.core.utils.upload_streaming import async_stream_uploadfile_to_path
from app.core.utils.web_scraping_utils import _validate_url
from app.db.models.file import FileModel
from app.db.transaction_manager import run_after_commit
from app.modules.filemanager.providers import init_by_name
from app.modules.filemanager.providers.base import BaseStorageProvider
from app.modules.filemanager.providers.local.provider import LocalFileSystemProvider
from app.repositories.file_manager import FileManagerRepository
from app.schemas.app_settings import AppSettingsRead
from app.schemas.file import FileBase

logger = logging.getLogger(__name__)

_UNSET = object()


@inject
class FileManagerService:
    """Service layer for file and folder management operations."""

    def __init__(self, repository: FileManagerRepository):
        self.repository = repository
        # Storage provider will be injected via manager or configuration
        self.storage_provider = None

    async def initialize(self, base_url: str, base_path: str, app_settings: Optional[AppSettingsRead] = None) -> BaseStorageProvider:
        """Initialize the file manager service with the default storage provider and return the storage provider."""
        default_provider_name = file_storage_settings.default_provider_name
        try:
            # get the storage provider configuration for the file storage provider
            config = file_storage_settings.model_dump()
            config["base_url"] = base_url
            config["base_path"] = base_path

            # get the file manager settings
            if app_settings:
                provider_name = app_settings.values.get("file_manager_provider", default_provider_name)
                config["base_path"] = configured_base_path(app_settings.values) or base_path
                config["AWS_BUCKET_NAME"] = app_settings.values.get("aws_bucket_name", file_storage_settings.AWS_BUCKET_NAME)
            else:
                # fallback to the default provider name
                provider_name = default_provider_name
                config["base_path"] = base_path
                config["AWS_BUCKET_NAME"] = file_storage_settings.AWS_BUCKET_NAME

            # get the storage provider by name
            self.storage_provider = self.get_storage_provider_by_name(provider_name, config=config)
            await self.storage_provider.initialize()

            # return the storage provider
            return self.storage_provider
        except Exception as e:
            logger.error(f"Failed to initialize file manager service: {e}")
            raise AppException(error_key=ErrorKey.FILE_MANAGER_INITIALIZATION_FAILED, error_detail=str(e))


    async def set_storage_provider(self, provider: BaseStorageProvider):
        """Set the storage provider for this service instance."""
        self.storage_provider = provider
        await self.storage_provider.initialize()

    def get_storage_provider_by_name(self, name: str, config: Optional[dict] = None) -> BaseStorageProvider:
        """Get storage provider by name."""
        storage_provider_class = init_by_name(name, config=config)
        if not storage_provider_class:
            raise ValueError(f"Storage provider {name} not found")

        return storage_provider_class

    def build_file_headers(self, file: FileModel, content: Optional[bytes] = None, disposition_type: str = "inline") -> tuple[dict, str]:
        """Build HTTP headers for file responses."""
        media_type = file.mime_type or "application/octet-stream"

        # Properly encode filename for Content-Disposition header
        filename_encoded = quote(file.name, safe='')

        # For UTF-8 version (RFC 5987), percent-encode UTF-8 bytes
        filename_utf8_bytes = file.name.encode('utf-8')
        filename_utf8_encoded = ''.join(f'%{b:02X}' for b in filename_utf8_bytes)

        # Build Content-Disposition header with both ASCII fallback and UTF-8 version
        content_disposition = f'{disposition_type};filename="{filename_encoded}";filename*=UTF-8\'\'{filename_utf8_encoded}'

        # NOTE: Do not set CORS headers here; they should be handled centrally by CORSMiddleware.
        # Also, never mark these responses as publicly cacheable: file bytes can be user/tenant scoped.
        headers: dict[str, str] = {
            "content-type": media_type,
            "content-disposition": content_disposition,
            "x-content-type-options": "nosniff",
            **no_store_headers(),
        }

        # Add Content-Length if content is provided
        if content is not None:
            headers["content-length"] = str(len(content))
        elif hasattr(file, 'size') and file.size:
            headers["content-length"] = str(file.size)

        return headers, media_type

    @staticmethod
    def _clean_file_extension(filename: Optional[str]) -> str:
        """Lowercase extension of the file's base name, letters and digits only ("txt" if none)."""
        base_name = re.split(r"[\\/]", filename or "")[-1]
        extension = base_name.rsplit(".", 1)[-1] if "." in base_name else ""
        return re.sub(r"[^a-z0-9]", "", extension.lower()) or "txt"

    @staticmethod
    def _storage_folder(storage_provider: Optional[str], folder: Optional[str]) -> Optional[str]:
        """S3 keys go under the tenant's root (tenants/<slug>/...); other providers are unchanged."""
        if storage_provider == "s3":
            return tenant_scoped_storage_prefix(folder)
        return folder

    @staticmethod
    def _build_file_path(folder: Optional[str], file_extension: str) -> str:
        """
        Storage path for a new file: the cleaned folder plus a uuid file name.

        The folder comes from the request, so empty and "." parts are dropped and ".." is
        rejected; the file name is never taken from the request.
        """
        parts = []
        for part in re.split(r"[\\/]+", folder or ""):
            if part in ("", "."):
                continue
            if part == "..":
                raise AppException(ErrorKey.INVALID_FILE_PATH, 400)
            parts.append(part)
        # A pipeline run's folders hold only what the run saved (GEN-88): its
        # file list and its stored training data are read from them.
        from app.services.ml_pipeline_run_files import has_run_folder

        if has_run_folder("/".join(parts)):
            raise AppException(ErrorKey.INVALID_FILE_PATH, 400, "Files can't be added to a pipeline run's folder.")
        return "/".join([*parts, f"{uuid.uuid4()}.{file_extension}"])

    # ==================== File Methods ====================

    async def create_file(
        self,
        file: UploadFile,
        file_base: FileBase,
        allowed_extensions: Optional[list[str]] = None,
        max_file_size: Optional[int] = None,
    ) -> FileModel:
        """
        Create a file metadata record and upload file content to storage.

        Args:
            file: File to upload
            allowed_extensions: Optional list of allowed file extensions
        """
        file_path = "unknown"
        file_name = file.filename or "unnamed"
        try:
            file_extension = self._clean_file_extension(file.filename)

            if allowed_extensions is not None:
                self._validate_file_extension(file_extension, allowed_extensions)

            file_storage_provider = (
                file_base.storage_provider
                or (self.storage_provider.name if self.storage_provider else None)
                or "local"
            )

            folder = self._storage_folder(file_storage_provider, file_base.path)
            file_path = self._build_file_path(folder, file_extension)

            provider_name = file_storage_provider or "local"
            await self._initialize_storage_provider(provider_name)
            if not self.storage_provider or not self.storage_provider.is_initialized():
                raise ValueError("Storage provider not initialized")

            storage_path = self._recorded_storage_path(file_base)

            # Stream bytes to storage (avoid loading entire file into memory).
            if self.storage_provider.name == "local":
                dest = get_safe_file_path(
                    file_path, self.storage_provider.get_base_path(), must_exist=False
                )
                file_size, streamed_mime = await async_stream_uploadfile_to_path(
                    file, dest, max_file_size
                )
                upload_ok = True
            else:
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".upload")
                tmp_path = tmp.name
                tmp.close()
                upload_ok = False
                try:
                    file_size, streamed_mime = await async_stream_uploadfile_to_path(
                        file, tmp_path, max_file_size
                    )
                    upload_ok = await self.storage_provider.upload_file_from_local_path(
                        tmp_path,
                        file_path,
                        file_metadata={
                            "name": file_base.name or file_name,
                            "mime_type": streamed_mime or file.content_type or "application/octet-stream",
                        },
                    )
                finally:
                    if os.path.exists(tmp_path):
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass

            if not upload_ok:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                )

            file_mime_type = streamed_mime or file.content_type or "application/octet-stream"

            file_data = FileBase(
                name=file_base.name or file_name,
                original_filename=file_base.original_filename or file_name,
                mime_type=file_mime_type,
                size=file_size,
                file_extension=file_extension,
                storage_provider=file_storage_provider,
                storage_path=storage_path,
                path=file_path,
                description=file_base.description,
                file_metadata=file_base.file_metadata,
                tags=file_base.tags,
                permissions=file_base.permissions,
            )

            return await self.repository.create_file(file_data)
        except AppException:
            raise
        except Exception as e:
            logger.error(f"Failed to create file: {e}")
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=(
                    f"Failed to create file {file_path} on storage provider "
                    f"{getattr(self.storage_provider, 'name', 'unknown')}: {str(e)}"
                ),
            )

    async def create_file_from_local_path(
        self,
        local_path: str,
        file_base: FileBase,
        *,
        original_filename: str,
        mime_type: Optional[str] = None,
        allowed_extensions: Optional[list[str]] = None,
        max_file_size: Optional[int] = None,
        delete_source: bool = True,
    ) -> FileModel:
        """
        Register a file that already exists on disk (e.g. after a chunked upload) in storage + DB.
        """
        file_path = "unknown"
        file_name = original_filename or "unnamed"
        try:
            if not os.path.isfile(local_path):
                raise ValueError(f"Local path does not exist or is not a file: {local_path}")

            file_size = os.path.getsize(local_path)
            if max_file_size is not None:
                self._validate_file_size(file_size, max_file_size)

            file_extension = self._clean_file_extension(original_filename)
            if allowed_extensions is not None:
                self._validate_file_extension(file_extension, allowed_extensions)

            file_storage_provider = (
                file_base.storage_provider
                or (self.storage_provider.name if self.storage_provider else None)
                or "local"
            )

            folder = self._storage_folder(file_storage_provider, file_base.path)
            file_path = self._build_file_path(folder, file_extension)

            provider_name = file_storage_provider or "local"
            await self._initialize_storage_provider(provider_name)
            if not self.storage_provider or not self.storage_provider.is_initialized():
                raise ValueError("Storage provider not initialized")

            storage_path = self._recorded_storage_path(file_base)

            if self.storage_provider.name == "local":
                dest = get_safe_file_path(
                    file_path, self.storage_provider.get_base_path(), must_exist=False
                )
                import shutil

                def _copy() -> None:
                    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
                    shutil.copy2(local_path, dest)

                await asyncio.to_thread(_copy)
            else:
                upload_ok = await self.storage_provider.upload_file_from_local_path(
                    local_path,
                    file_path,
                    file_metadata={
                        "name": file_base.name or file_name,
                        "mime_type": mime_type or "application/octet-stream",
                    },
                )
                if not upload_ok:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=(
                            f"Failed to upload file {file_path} on storage provider "
                            f"{self.storage_provider.name}"
                        ),
                    )

            file_mime_type = mime_type or "application/octet-stream"

            file_data = FileBase(
                name=file_base.name or file_name,
                original_filename=file_base.original_filename or file_name,
                mime_type=file_mime_type,
                size=file_size,
                file_extension=file_extension,
                storage_provider=file_storage_provider,
                storage_path=storage_path,
                path=file_path,
                description=file_base.description,
                file_metadata=file_base.file_metadata,
                tags=file_base.tags,
                permissions=file_base.permissions,
            )

            db_file = await self.repository.create_file(file_data)

            if delete_source:
                try:
                    os.unlink(local_path)
                except OSError:
                    pass

            return db_file
        except AppException:
            raise
        except Exception as e:
            logger.error(f"Failed to create file from local path: {e}")
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=(
                    f"Failed to create file {file_path} on storage provider "
                    f"{getattr(self.storage_provider, 'name', 'unknown')}: {str(e)}"
                ),
            )

    async def get_file_by_id(self, file_id: UUID) -> FileModel:
        """Get file metadata by ID."""
        file = await self.repository.get_file_by_id(file_id)
        return file

    async def get_file_content(self, file: FileModel) -> bytes:
        """Get file content from storage provider."""
        provider = await self._provider_for_stored_file(file)

        # make sure the storage provider is initialized
        if not provider or not provider.is_initialized():
            raise ValueError("Storage provider not initialized")

        # get the storage path to download the file from
        download_path = self._storage_key(file) if file.storage_provider in ("s3", "local") else f"{provider.get_base_path()}/{file.path}"
        return await provider.download_file(download_path)

    async def get_file_base64(self, file_id: UUID) -> str:
        """Get file content as base64 encoded string."""
        file = await self.get_file_by_id(file_id)
        content = await self.get_file_content(file)
        return base64.standard_b64encode(content).decode('utf-8')

    async def download_file(self, file_id: UUID) -> tuple[FileModel, bytes]:
        """Get both file metadata and content."""
        file = await self.get_file_by_id(file_id)
        content = await self.get_file_content(file)
        return file, content

    async def download_file_to_path(self, file_id: UUID, path: str) -> None:
        """Download a File Manager file to disk without buffering it here."""
        partial_path: Optional[str] = None
        try:
            # create the directory if it doesn't exist
            destination_dir = os.path.dirname(path) or "."
            os.makedirs(destination_dir, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=destination_dir,
                prefix=f".{os.path.basename(path)}.",
                suffix=".part",
                delete=False,
            ) as partial_file:
                partial_path = partial_file.name

            file = await self.get_file_by_id(file_id)
            provider = await self._provider_for_stored_file(file)
            if not provider or not provider.is_initialized():
                raise ValueError("Storage provider not initialized")

            download_path = (
                self._storage_key(file)
                if file.storage_provider in ("s3", "local")
                else f"{provider.get_base_path()}/{file.path}"
            )
            downloaded = await provider.download_file_to_path(
                download_path,
                partial_path,
            )
            if not downloaded:
                raise OSError("Storage provider did not download the file")
            os.replace(partial_path, path)
            partial_path = None
        except Exception as e:
            if partial_path is not None:
                try:
                    os.unlink(partial_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning(
                        "Failed to remove partial downloaded file",
                        exc_info=True,
                    )
            logger.error(f"Failed to download file to path {path}: {e}")
            raise AppException(error_key=ErrorKey.INTERNAL_ERROR, error_detail=str(e))

    @staticmethod
    def _own_file_id(file_url: str) -> Optional[UUID]:
        if "/file-manager/files/" not in file_url:
            return None
        return first_file_manager_uuid_from_url(file_url)

    @staticmethod
    def _download_error_message(error: Exception) -> str:
        """Describe a failed download without server paths; only web errors and the size limit are specific."""
        if isinstance(error, (httpx.HTTPError, ValueError)):
            first_line = (str(error).strip().splitlines() or [type(error).__name__])[0]
            return f"Could not download the file: {first_line}"
        return "Could not download the file."

    async def _copy_own_file_to_path(self, file_id: UUID, path: str) -> None:
        try:
            file = await self.get_file_by_id(file_id)
            content = await self.get_file_content(file)
        except AppException as e:
            if e.error_key == ErrorKey.DATASOURCE_NOT_FOUND:
                raise AppException(ErrorKey.FILE_NOT_FOUND, 404, "File not found.")
            raise
        except Exception as e:
            logger.error(f"Failed to read file {file_id} from storage: {e}")
            raise AppException(ErrorKey.FILE_NOT_FOUND, 404, "The file could not be read from storage.")

        file_created = False
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                file_created = True
                f.write(content)
        except OSError as e:
            logger.error(f"Failed to write file {file_id} to path {path}: {e}")
            if file_created:
                with suppress(OSError):
                    os.remove(path)
            raise AppException(ErrorKey.INVALID_FILE_PATH, 400, "Could not download the file.")

    async def download_file_from_url_to_path(self, file_url: str, path: str) -> bool:
        """Download a file from a URL to a path. Our own file links are read from storage; other URLs are checked first."""
        own_file_id = self._own_file_id(file_url)
        if own_file_id is not None:
            await self._copy_own_file_to_path(own_file_id, path)
            return True

        try:
            await _validate_url(file_url)
        except ValueError as e:
            logger.error(f"Refused to download from URL {file_url}: {e}")
            raise AppException(ErrorKey.INVALID_FILE_PATH, 400, "URL is not allowed or cannot be reached.")

        file_created = False
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            async with httpx.AsyncClient(timeout=30.0) as client:
                async with client.stream("GET", file_url) as response:
                    response.raise_for_status()

                    downloaded_size = 0
                    with open(path, "wb") as f:
                        file_created = True
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            downloaded_size += len(chunk)
                            if downloaded_size > settings.MAX_CONTENT_LENGTH:
                                raise ValueError("File is larger than the allowed upload size")
                            f.write(chunk)
            return True
        except Exception as e:
            logger.error(f"Failed to download file from URL {file_url} to path {path}: {e}")
            if file_created:
                with suppress(OSError):
                    os.remove(path)
            raise AppException(ErrorKey.INVALID_FILE_PATH, 400, self._download_error_message(e))

    async def get_file_content_from_url(self, file_url: str) -> bytes:
        """Get file content from URL."""
        # use regex to extract the file id from the url
        file_id = re.search(r"/files/([a-f0-9-]+)/source", file_url)
        if file_id:
            file_id = file_id.group(1)
        else:
            raise ValueError("Invalid file URL: {file_url}")
        file = await self.get_file_by_id(file_id)
        try:
            return await self.get_file_content(file)
        except Exception as e:
            logger.error(f"Failed to get file content from URL {file_url}: {e}")
            raise AppException(error_key=ErrorKey.INTERNAL_ERROR, error_detail=str(e))

    async def list_files(
        self,
        user_id: Optional[UUID] = None,
        storage_provider: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        tag: Optional[str] = None,
    ) -> list[FileModel]:
        """List files with optional filtering."""
        return await self.repository.list_files(
            storage_provider=storage_provider,
            user_id=user_id,
            limit=limit,
            offset=offset,
            tag=tag,
        )

    async def update_file(self, file_id: UUID, file: UploadFile, file_base: FileBase) -> FileModel:
        """Update file metadata."""
        # update the file
        file = await self.repository.update_file(file_id, file, **file_base)
        return file_base

    async def delete_file(
        self, file_id: UUID, delete_from_storage: bool = True, storage_after_commit: bool = False
    ) -> None:
        """
        Delete a file (soft delete in DB, optionally delete from storage).

        Args:
            file_id: File ID to delete
            delete_from_storage: Whether to delete from storage provider as well
            storage_after_commit: Remove the stored object only once the session
                commits, so a delete that rolls back keeps the file whole
        """
        file = await self.repository.get_file_by_id(file_id)
        # Before uuid names, uploads with the same folder and name shared one stored
        # object; keep it while another live record still points at it.
        if delete_from_storage and await self._path_is_shared(file_id, file):
            logger.info(f"Keeping stored object for file {file_id}: its path is shared by another file")
            delete_from_storage = False
        remove = await self._storage_removal(file) if delete_from_storage else None
        if remove is not None and not storage_after_commit:
            await remove()

        await self.repository.delete_file(file_id)
        # Queued only once the record is deleted, so a failed delete removes nothing.
        if remove is not None and storage_after_commit:
            run_after_commit(self.repository.db, remove)

    async def _storage_removal(self, file: FileModel):
        """The call that removes `file`'s stored object, with its provider resolved now.

        The folder is found outside the try below, so a failed File Manager Settings
        lookup stops the delete; provider and storage errors are logged.
        """
        local_folder = await self._local_folder(file) if file.storage_provider == "local" else None
        try:
            if local_folder is not None:
                provider = await self._local_provider_at(local_folder)
            else:
                await self._initialize_storage_provider(file.storage_provider)
                provider = self.storage_provider
        except Exception as e:
            logger.warning(f"Failed to delete file from storage: {e}")
            return None
        if not provider or not provider.is_initialized():
            return None
        # storage_path is the provider's base folder; path is the file's key inside it
        key = self._storage_key(file)

        async def remove() -> None:
            try:
                await provider.delete_file(key)
            except Exception as e:
                logger.warning(f"Failed to delete file from storage: {e}")

        return remove

    # ==================== File URL Methods ====================
    async def get_file_url(self, file: FileModel, base_url: Optional[str] = None) -> str:
        """Get the URL of a file.

        ``base_url`` is this server's address, used for local files when the storage
        provider was set up without one (it is only set by ``initialize``).
        """
        # initialize the storage provider
        await self._initialize_storage_provider(file.storage_provider)

        # make sure the storage provider is initialized
        if not self.storage_provider.is_initialized():
            raise ValueError("Storage provider not initialized")

        # when used the local file storage provider, use the source url
        if file.storage_provider == "local":
            return await self.get_file_source_url(file.id, base_url=base_url)

        # get the file url from the storage provider
        return await self.storage_provider.get_file_url(file.storage_path, file.path)


    # ==================== File Source URL Methods ====================
    async def get_file_source_url(self, file_id: UUID, base_url: Optional[str] = None) -> str:
        """Get the source URL of a file, on the provider's base URL or else ``base_url``."""
        config_base_url = (self.storage_provider.config.get("base_url") or base_url or "").rstrip("/")

        if not config_base_url:
            raise ValueError("Storage provider base URL not set")

        tenant_id = get_tenant_context()
        str_file_id = str(file_id)

        if tenant_id:
            return f"{config_base_url}/api/file-manager/files/{str_file_id}/source?X-Tenant-Id={tenant_id}"

        return f"{config_base_url}/api/file-manager/files/{str_file_id}/source"


    async def extract_file_id_from_url(self, file_url: str) -> Optional[UUID]:
        """Extract the file ID from a File Manager ``/files/<uuid>/`` URL (ignores query string)."""
        return first_file_manager_uuid_from_url(file_url)

    async def get_file_from_url(self, file_url: str) -> Optional[FileModel]:
        """Get the file from the URL."""
        file_id = await self.extract_file_id_from_url(file_url)
        if file_id is None:
            return None
        return await self.get_file_by_id(file_id)


    # ==================== Helper Methods ====================
    def _recorded_storage_path(self, file_base: FileBase) -> str:
        """The location to record for a new file: for local storage, the folder the bytes are written to."""
        if self.storage_provider.name == "local":
            # The request's storage_path is not where a local file is written,
            # so it is not recorded.
            return self.storage_provider.get_base_path()
        return file_base.storage_path or self.storage_provider.get_base_path()

    async def _path_is_shared(self, file_id: UUID, file: FileModel) -> bool:
        """True when another live record points at the same stored object.

        Older local records can spell the same object with or without a leading '/'.
        """
        paths = [file.path]
        key = self._storage_key(file)
        if file.storage_provider == "local" and key:
            paths += [p for p in (key, f"/{key}") if p != file.path]
        for path in paths:
            if path and await self.repository.is_path_shared(file_id, file.storage_provider, path):
                return True
        return False

    async def _settings_base_path(self) -> Optional[str]:
        """The local folder chosen in File Manager Settings, if any (looked up once per service)."""
        cached = getattr(self, "_cached_settings_base_path", _UNSET)
        if cached is not _UNSET:
            return cached
        self._cached_settings_base_path = await self._read_settings_base_path()
        return self._cached_settings_base_path

    async def _read_settings_base_path(self) -> Optional[str]:
        from app.dependencies.injector import injector
        from app.services.app_settings import AppSettingsService

        try:
            app_settings_service = injector.get(AppSettingsService)
        except Exception as e:
            # No settings service outside a request scope (scripts, some jobs).
            logger.info(f"File Manager Settings are not available here: {e}")
            return None
        # A failed query is not swallowed: it would leave the session unusable.
        app_settings = await app_settings_service.get_by_type_and_name(
            "FileManagerSettings", "File Manager Settings"
        )
        return configured_base_path(getattr(app_settings, "values", None))

    @staticmethod
    def _storage_key(file: FileModel) -> Optional[str]:
        """The record's path as the provider expects it.

        Older local records can start with '/' (the File Manager page once sent
        the folder as typed); those were written relative to the base folder.
        """
        if file.storage_provider == "local" and file.path:
            return file.path.lstrip("/")
        return file.path

    @staticmethod
    def _resolved(folder: Optional[str]) -> Optional[Path]:
        if not folder:
            return None
        try:
            return Path(folder).resolve()
        except (OSError, RuntimeError, ValueError):
            return None

    async def _local_folder(self, file: FileModel) -> str:
        """The folder a local File Manager file is read from or deleted in.

        Only known storage folders are used: the default folder, the folder
        this request already uses and the File Manager Settings folder. A
        record may name one of them; records can also carry folders that a
        browser sent before the folder was recorded server-side, and those are
        never trusted. The record's folder is used when it is known and holds
        the file; otherwise the request's folder, then the default folder, the
        order reads used before.
        """
        default = LocalFileSystemProvider.tmp_folder
        current = (
            self.storage_provider.get_base_path()
            if self.storage_provider and getattr(self.storage_provider, "name", None) == "local"
            else None
        )
        record = self._resolved(file.storage_path)
        known = {folder for folder in (self._resolved(default), self._resolved(current)) if folder}
        if record is not None and record not in known:
            # Only looked up when the record names some other folder.
            if record == self._resolved(await self._settings_base_path()):
                known.add(record)

        candidates = [file.storage_path] if record is not None and record in known else []
        candidates += [folder for folder in (current, default) if folder]
        checked = set()
        for folder in candidates:
            resolved = self._resolved(folder)
            if resolved in checked:
                continue
            checked.add(resolved)
            if await self._holds_file(folder, self._storage_key(file)):
                return folder
        return current or default

    @staticmethod
    async def _holds_file(folder: str, file_path: Optional[str]) -> bool:
        """True when the file is inside folder; the provider keeps the path inside it."""
        if not file_path or not os.path.isdir(folder):
            return False
        try:
            return await LocalFileSystemProvider({"base_path": folder}).file_exists(file_path)
        except Exception:
            return False

    async def _provider_for_stored_file(self, file: FileModel) -> BaseStorageProvider:
        """A provider that reads this file where it is stored.

        For local files it is a separate provider, so a read never changes the
        folder later writes in the same request go to.
        """
        if file.storage_provider != "local":
            await self._initialize_storage_provider(file.storage_provider, file.storage_path)
            return self.storage_provider
        return await self._local_provider_at(await self._local_folder(file))

    async def _local_provider_at(self, folder: str) -> BaseStorageProvider:
        """The request's local provider when it uses folder, else a separate one for folder."""
        current = self.storage_provider
        if (
            current
            and current.is_initialized()
            and getattr(current, "name", None) == "local"
            and self._resolved(current.get_base_path()) is not None
            and self._resolved(current.get_base_path()) == self._resolved(folder)
        ):
            return current
        config = file_storage_settings.model_dump()
        config["base_path"] = folder
        provider = self.get_storage_provider_by_name("local", config=config)
        await provider.initialize()
        return provider

    async def _initialize_storage_provider(
        self,
        storage_provider_name: str,
        storage_path: Optional[str] = None,
    ) -> BaseStorageProvider:
        """Initialize the storage provider."""
        current_name = getattr(self.storage_provider, "name", None) if self.storage_provider else None
        expected_s3_bucket = (
            storage_path if storage_provider_name == "s3" and storage_path else None
        )
        current_base_path = (
            self.storage_provider.get_base_path()
            if self.storage_provider and expected_s3_bucket is not None
            else None
        )
        if (
            self.storage_provider
            and self.storage_provider.is_initialized()
            and current_name == storage_provider_name
            and (
                expected_s3_bucket is None
                or current_base_path == expected_s3_bucket
            )
        ):
            return self.storage_provider

        # make sure the file has a storage provider
        if not storage_provider_name:
            raise ValueError("File has no storage provider")


        # get the storage provider configuration for the file storage provider
        # convert pydantic settings object to a plain dict for providers
        config = file_storage_settings.model_dump()
        if expected_s3_bucket is not None:
            # The File Manager record captures the bucket selected in File
            # Manager Settings when the file was created. Use it for reads so
            # downloads do not silently fall back to the environment bucket.
            config["AWS_BUCKET_NAME"] = expected_s3_bucket

        # initialize the storage provider with the resolved configuration
        await self.set_storage_provider(
            self.get_storage_provider_by_name(storage_provider_name, config=config)
        )

    def _generate_file_path(self, name: str, user_id: Optional[UUID] = None) -> str:
        """Generate a file path based on name and user for file metadata record."""
        # Simple path generation - can be enhanced
        tenant_id = get_tenant_context() or "master"
        user_prefix = f"user_{user_id}" if user_id else "shared"
        return f"{tenant_id}/{user_prefix}/{name}"

    def _validate_file_extension(self, file_extension: str, allowed_extensions: list[str]) -> None:
        """Validate the file extension."""
        if file_extension not in allowed_extensions:
            raise ValueError(f"File extension {file_extension} not allowed")

    def _validate_file_size(self, file_size: int, max_file_size: int) -> None:
        """Validate the file size."""
        if file_size > max_file_size:
            raise ValueError(f"File size {file_size} is greater than the maximum allowed size {max_file_size}")
