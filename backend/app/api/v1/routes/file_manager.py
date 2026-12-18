import base64
import os
import logging
import uuid
from typing import Dict, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from fastapi.responses import Response
from fastapi_injector import Injected

from app.auth.dependencies import auth, permissions
from app.core.config.settings import file_storage_settings, settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException

# permissions
from app.core.permissions.constants import Permissions as P
from app.core.project_path import DATA_VOLUME
from app.core.utils.redirect_utils import validate_s3_download_redirect_url
from app.core.utils.training_upload import (
    check_training_upload_name,
    check_training_upload_size,
    is_training_upload,
    training_upload_max_bytes,
    training_upload_metadata,
)
from app.schemas.app_settings import AppSettingsCreate
from app.schemas.file import FileBase, FileResponse
from app.schemas.files_upload import (
    FilesUploadSessionCreate,
    FilesUploadSessionCreateResponse,
    FilesUploadSessionStatusResponse,
)
from app.schemas.files_upload_direct import (
    FinalizeDirectUploadRequest,
    FinalizeDirectUploadResponse,
    PresignDirectUploadCreate,
    PresignDirectUploadResponse,
)
from app.services.app_settings import AppSettingsService
from app.services.file_manager import FileManagerService
from app.services.ml_models import MLModelsService
from app.services.file_upload_session import FileUploadSessionService

router = APIRouter()
logger = logging.getLogger(__name__)


# ==================== Settings Endpoints ====================

@router.get("/settings", dependencies=[Depends(auth), Depends(permissions(P.FileManager.READ))])
async def get_file_manager_settings(svc: AppSettingsService = Injected(AppSettingsService)):
    # read from app settings
    app_settings = await svc.get_by_type_and_name("FileManagerSettings", "File Manager Settings")
    if not app_settings:
        app_settings = await svc.create(AppSettingsCreate(
            name="File Manager Settings",
            type="FileManagerSettings",
            values={
                "file_manager_enabled": True,
                "file_manager_provider": file_storage_settings.FILE_MANAGER_PROVIDER or "local",
                "base_path": str(DATA_VOLUME),
                "aws_bucket_name": file_storage_settings.AWS_BUCKET_NAME or "",
                "azure_container_name": file_storage_settings.AZURE_CONTAINER_NAME or "",
                # "gcs_bucket_name": file_storage_settings.GOOGLE_STORAGE_BUCKET or "",
                # "sharepoint_site_url": file_storage_settings.SHAREPOINT_SITE_URL or "",
            },
            is_active=1 if file_storage_settings.FILE_MANAGER_ENABLED else 0 # default to 1 if enabled, 0 if disabled
        ))

    # check if the file manager is not enabled from the environment variables
    app_settings.is_active = 1 if file_storage_settings.FILE_MANAGER_ENABLED and app_settings.is_active == 1 else 0

    # Surface the direct browser -> S3 presigned upload capability so the frontend
    # can pick the right upload path without round-tripping the /env. Read-only:
    # always derived from server config, never persisted in app_settings.values.
    active_provider = (
        (app_settings.values or {}).get("file_manager_provider")
        or (file_storage_settings.FILE_MANAGER_PROVIDER or "local")
    )
    direct_s3_capability = bool(
        file_storage_settings.FILE_MANAGER_ENABLED
        and active_provider == "s3"
        and getattr(settings, "FILES_DIRECT_S3_UPLOAD_ENABLED", False)
        and app_settings.is_active == 1
    )
    if app_settings.values is None:
        app_settings.values = {}
    app_settings.values["direct_s3_upload_enabled"] = direct_s3_capability

    return app_settings


# ==================== File Endpoints ====================

@router.post("/files", response_model=FileResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))])
async def create_file(
    file: UploadFile = File(...),
    file_base: FileBase = Depends(FileBase.as_form),
    service: FileManagerService = Injected(FileManagerService),
):
    """Upload and create a new file."""
    try:
        # Create file and return the file response
        return await service.create_file(
            file,
            file_base=file_base,
        )
    except AppException:
        raise
    except Exception as e:
        raise AppException(ErrorKey.INTERNAL_ERROR,500,f"Failed to create file: {str(e)}")


@router.get("/files/{file_id}", response_model=FileResponse, dependencies=[Depends(auth), Depends(permissions(P.FileManager.READ))])
async def get_file(
    file_id: UUID,
    service: FileManagerService = Injected(FileManagerService),
):
    """Get file metadata by ID."""
    try:
        file = await service.get_file_by_id(file_id)
        return file
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")


@router.get("/files/{file_id}/download", response_model=FileResponse)
async def download_file(
    file_id: UUID,
    service: FileManagerService = Injected(FileManagerService),
):
    """Download a file by ID."""
    try:
        file = await service.get_file_by_id(file_id)

        # For S3-backed files, redirect to a presigned URL to avoid proxying large payloads
        # through the API process (CPU/memory bottleneck).
        if file.storage_provider == "s3":
            file_url = await service.get_file_url(file)
            safe_url = validate_s3_download_redirect_url(
                file_url, file_storage_settings.AWS_S3_ENDPOINT_URL
            )
            return Response(
                status_code=status.HTTP_302_FOUND,
                headers={"Location": safe_url},
            )

        _file, content = await service.download_file(file_id)
        headers, media_type = service.build_file_headers(
            file, content=content, disposition_type="attachment"
        )

        return Response(
            content=content,
            media_type=media_type,
            headers=headers
        )
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")

# @router.get("/files/{file_id}/source", response_model=FileResponse, dependencies=[Depends(auth), Depends(permissions(P.FileManager.READ))])
@router.get("/files/{file_id}/source", response_model=FileResponse)
async def get_file_source(
    file_id: UUID,
    request: Request,
    service: FileManagerService = Injected(FileManagerService),
    force_proxy: bool = False,
):
    """Get file source content for inline display."""
    try:
        # get the file by id
        file = await service.get_file_by_id(file_id)

        # For HEAD requests, only get metadata (no content download)
        if request.method == "HEAD":
            headers, media_type = service.build_file_headers(file, disposition_type="inline")
            return Response(
                content=b"",
                media_type=media_type,
                headers=headers
            )

        # Default behavior: for S3-backed files, redirect to presigned URL instead of
        # proxying bytes through the API process. `force_proxy=true` keeps legacy behavior.
        if file.storage_provider == "s3" and not force_proxy:
            file_url = await service.get_file_url(file)
            safe_url = validate_s3_download_redirect_url(
                file_url, file_storage_settings.AWS_S3_ENDPOINT_URL
            )
            return Response(
                status_code=status.HTTP_302_FOUND,
                headers={"Location": safe_url},
            )

        # Legacy / non-S3 behavior: download and return bytes inline.
        _file, content = await service.download_file(file_id)
        headers, media_type = service.build_file_headers(file, content=content, disposition_type="inline")

        return Response(
            content=content,
            media_type=media_type,
            headers=headers
        )
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")


@router.get("/files/{file_id}/base64", dependencies=[Depends(auth), Depends(permissions(P.FileManager.READ))])
async def get_file_base64(
    file_id: UUID,
    service: FileManagerService = Injected(FileManagerService),
):
    """Get file content as base64 encoded string (public endpoint)."""
    try:
        file, content = await service.download_file(file_id)

        # Encode content to base64
        base64_content = base64.standard_b64encode(content).decode('utf-8')

        return {
            "file_id": str(file_id),
            "name": file.name,
            "mime_type": file.mime_type,
            "size": file.size,
            "content": base64_content
        }
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")


@router.get("/files", response_model=List[FileResponse], dependencies=[Depends(auth), Depends(permissions(P.FileManager.READ))])
async def list_files(
    storage_provider: Optional[str] = None,
    limit: Optional[int] = None,
    offset: Optional[int] = None,
    tag: Optional[str] = Query(
        None,
        description=(
            "If set, only files whose `tags` (JSON array of strings, see FileBase.tags) "
            "include this value (exact string match)."
        ),
    ),
    service: FileManagerService = Injected(FileManagerService),
):
    """List files with optional filtering."""
    try:
        files = await service.list_files(
            storage_provider=storage_provider,
            limit=limit,
            offset=offset,
            tag=tag,
        )
        return files
    except Exception as e:
        raise AppException(ErrorKey.INTERNAL_ERROR,500,f"Failed to list files: {str(e)}")


@router.put("/files/{file_id}", response_model=FileResponse, dependencies=[Depends(auth), Depends(permissions(P.FileManager.UPDATE))])
async def update_file(
    file_id: UUID,
    file: UploadFile = File(...),
    file_base: FileBase = Depends(FileBase.as_form),
    service: FileManagerService = Injected(FileManagerService),
):
    """Update file metadata."""
    try:
        # update the file
        file = await service.update_file(file_id, file, file_base)
        return file
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")


@router.delete("/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(auth), Depends(permissions(P.FileManager.DELETE))])
async def delete_file(
    file_id: UUID,
    delete_from_storage: bool = True,
    service: FileManagerService = Injected(FileManagerService),
    ml_models: MLModelsService = Injected(MLModelsService),
):
    """Delete a file. Refused (409) while an ML model or model version uses it."""
    try:
        file = await service.get_file_by_id(file_id)
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")
    await ml_models.ensure_file_not_used(file)
    try:
        await service.delete_file(file_id, delete_from_storage=delete_from_storage)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND,404,f"File not found: {str(e)}")


# ==================== Upload convenience endpoints ====================


@router.post(
    "/upload",
    response_model=List[Dict[str, str]],
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))],
)
async def upload_files(
    request: Request,
    files: List[UploadFile] = File(...),
    purpose: Optional[Literal["training_data"]] = Query(
        None,
        description=(
            "'training_data' for Train Data Source uploads: they may be up to "
            "ML_TRAINING_UPLOAD_MAX_BYTES and must be a supported training file type."
        ),
    ),
    file_manager_service: FileManagerService = Injected(FileManagerService),
    app_settings_svc: AppSettingsService = Injected(AppSettingsService),
):
    """
    Upload multiple files and return UploadFileResponse-compatible dicts.

    This endpoint mirrors the legacy `genagent/knowledge/upload` response shape,
    but is owned by file-manager.
    """
    training_upload = is_training_upload(purpose)
    if training_upload:
        # Checked before anything is stored, so a too-large or wrong-type
        # training file is rejected up front with a clear message.
        for f in files:
            check_training_upload_name(f.filename)
            check_training_upload_size(f.size)
    try:
        app_settings_config = await app_settings_svc.get_by_type_and_name(
            "FileManagerSettings", "File Manager Settings"
        )
        storage_provider = await file_manager_service.initialize(
            base_url=str(request.base_url).rstrip("/"),
            base_path=str(DATA_VOLUME),
            app_settings=app_settings_config,
        )
    except Exception:
        storage_provider = None

    results: list[dict] = []
    max_file_size = training_upload_max_bytes() if training_upload else settings.MAX_CONTENT_LENGTH

    for f in files:
        if max_file_size is not None and f.size is not None and f.size > max_file_size:
            raise AppException(
                ErrorKey.FILE_SIZE_TOO_LARGE,
                400,
                f"File exceeds maximum allowed size ({max_file_size} bytes).",
            )
        ext = f.filename.split(".")[-1] if f.filename and "." in f.filename else ""
        unique_name = f"{uuid.uuid4()}.{ext}" if ext else f"{uuid.uuid4()}"
        sub_folder = "uploads"
        file_base = FileBase(
            name=unique_name,
            storage_path=storage_provider.get_base_path() if storage_provider else str(DATA_VOLUME),
            path=sub_folder,
            storage_provider=(storage_provider.name if storage_provider else "local"),
            file_extension=ext,
            file_metadata=training_upload_metadata(purpose),
        )
        created = await file_manager_service.create_file(
            file=f,
            file_base=file_base,
            max_file_size=max_file_size,
        )
        # The file itself is already saved at this point - a failure to build
        # its source URL (e.g. storage provider misconfigured/uninitialized)
        # shouldn't throw away an otherwise-successful upload, especially
        # since local storage callers prefer `file_path` over `file_url` anyway.
        try:
            file_url = await file_manager_service.get_file_source_url(created.id)
        except Exception as e:
            logger.error(
                f"Could not build source URL for uploaded file {created.id}; "
                f"file was saved but file_url will be empty in the response: {e}"
            )
            file_url = ""
        result = {
            "filename": os.path.basename(created.path),
            "original_filename": f.filename or unique_name,
            "file_type": "url",
            "file_url": file_url,
            "file_id": str(created.id),
        }
        if created.storage_provider == "local":
            result["file_path"] = f"{created.storage_path}/{created.path}"
        results.append(result)

    return results


@router.post(
    "/upload-session",
    response_model=FilesUploadSessionCreateResponse,
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))],
)
async def create_files_upload_session(
    payload: FilesUploadSessionCreate,
    svc: FileUploadSessionService = Injected(FileUploadSessionService),
):
    try:
        return await svc.create_session(
            payload.original_filename,
            payload.expected_size,
            payload.content_type,
            purpose=payload.purpose,
        )
    except ValueError as e:
        raise AppException(ErrorKey.MISSING_PARAMETER, 400, str(e))


@router.post(
    "/upload-session/{session_id}/chunk",
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))],
)
async def files_upload_session_chunk(
    session_id: UUID,
    chunk: UploadFile = File(...),
    chunk_index: int = 0,
    svc: FileUploadSessionService = Injected(FileUploadSessionService),
):
    try:
        data = await chunk.read()
        total = await svc.append_chunk(session_id, data, chunk_index)
        return {"status": "ok", "bytes_received": total}
    except ValueError as e:
        raise AppException(ErrorKey.MISSING_PARAMETER, 400, str(e))


@router.post(
    "/upload-session/{session_id}/complete",
    response_model=Dict[str, str],
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))],
)
async def files_upload_session_complete(
    session_id: UUID,
    request: Request,
    svc: FileUploadSessionService = Injected(FileUploadSessionService),
    file_manager_service: FileManagerService = Injected(FileManagerService),
    app_settings_svc: AppSettingsService = Injected(AppSettingsService),
):
    try:
        return await svc.complete_session(
            session_id,
            request,
            file_manager_service,
            app_settings_svc,
            sub_folder="uploads",
        )
    except ValueError as e:
        raise AppException(ErrorKey.MISSING_PARAMETER, 400, str(e))


@router.get(
    "/upload-session/{session_id}",
    response_model=FilesUploadSessionStatusResponse,
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.READ))],
)
async def files_upload_session_status(
    session_id: UUID,
    svc: FileUploadSessionService = Injected(FileUploadSessionService),
):
    try:
        return await svc.get_status(session_id)
    except ValueError as e:
        raise AppException(ErrorKey.FILE_NOT_FOUND, 404, str(e))


# ==================== Direct S3 (presigned PUT) upload flow ====================
#
# Opt-in flow gated by ``FILES_DIRECT_S3_UPLOAD_ENABLED`` + ``FILE_MANAGER_PROVIDER=s3``.
# When the flag is off these endpoints return 501 and clients fall back to
# ``/file-manager/upload`` and ``/file-manager/upload-session/*`` (legacy).


@router.post(
    "/upload-session/presign",
    response_model=PresignDirectUploadResponse,
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))],
)
async def files_upload_session_presign(
    payload: PresignDirectUploadCreate,
    request: Request,
    svc: FileUploadSessionService = Injected(FileUploadSessionService),
    file_manager_service: FileManagerService = Injected(FileManagerService),
    app_settings_svc: AppSettingsService = Injected(AppSettingsService),
):
    """Allocate an S3 object key, pre-create a pending files row and return a
    presigned PUT URL the client can use to upload the bytes directly to S3.

    Once the PUT succeeds the client must call ``/upload-session/{session_id}/finalize``.
    """
    try:
        return await svc.create_direct_upload_session(
            payload,
            request,
            file_manager_service,
            app_settings_svc,
            sub_folder="uploads",
        )
    except AppException:
        raise
    except ValueError as e:
        raise AppException(ErrorKey.MISSING_PARAMETER, 400, str(e))


@router.post(
    "/upload-session/{session_id}/finalize",
    response_model=FinalizeDirectUploadResponse,
    dependencies=[Depends(auth), Depends(permissions(P.FileManager.CREATE))],
)
async def files_upload_session_finalize(
    session_id: UUID,
    body: FinalizeDirectUploadRequest,
    request: Request,
    svc: FileUploadSessionService = Injected(FileUploadSessionService),
    file_manager_service: FileManagerService = Injected(FileManagerService),
    app_settings_svc: AppSettingsService = Injected(AppSettingsService),
):
    """Confirm a direct-S3 upload and register the file in the catalog.

    Send ``{"success": true, "etag": "..."}`` after a successful PUT to S3, or
    ``{"success": false, "error_message": "..."}`` on failure so the server can
    clean up the placeholder row and the partial S3 object (best effort).
    """
    try:
        return await svc.finalize_direct_upload_session(
            session_id,
            body,
            request,
            file_manager_service,
            app_settings_svc,
        )
    except AppException:
        raise
    except ValueError as e:
        raise AppException(ErrorKey.MISSING_PARAMETER, 400, str(e))
