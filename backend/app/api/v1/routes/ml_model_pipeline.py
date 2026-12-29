import os
import logging
from pathlib import Path
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from fastapi_injector import Injected

from app.auth.dependencies import auth, permissions
from app.auth.ml_promote import require_promote_permission
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.permissions.constants import Permissions as P
from app.core.utils.cache_headers import no_store_headers
from app.schemas.ml_model_pipeline import (
    MLModelPipelineArtifactRead,
    MLModelPipelineConfigCreate,
    MLModelPipelineConfigRead,
    MLModelPipelineConfigUpdate,
    MLModelPipelineRunCreate,
    MLModelPipelineRunPromote,
    MLModelPipelineRunRead,
    PipelineRunPromoteResponse,
    PipelineRunStatus,
)
from app.services.ml_model_pipeline import (
    MLModelPipelineArtifactService,
    MLModelPipelineConfigService,
    MLModelPipelineRunService,
)
from app.services.ml_pipeline_access import MLPipelineAccess, pipeline_access

logger = logging.getLogger(__name__)

router = APIRouter()


# ==================== Pipeline Configuration Endpoints ====================

@router.get(
    "/{model_id}/pipeline-configs",
    response_model=List[MLModelPipelineConfigRead],
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.READ))]
)
async def get_pipeline_configs(
    model_id: UUID,
    service: MLModelPipelineConfigService = Injected(MLModelPipelineConfigService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Get all pipeline configurations for a model."""
    try:
        configs = await service.get_by_model_id(model_id)
        return await access.limit(configs)
    except AppException as e:
        if e.error_key == ErrorKey.ML_MODEL_NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/{model_id}/pipeline-configs/{config_id}",
    response_model=MLModelPipelineConfigRead,
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.READ))]
)
async def get_pipeline_config(
    model_id: UUID,
    config_id: UUID,
    service: MLModelPipelineConfigService = Injected(MLModelPipelineConfigService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Get a single pipeline configuration."""
    try:
        config = await service.get_by_id(config_id)
        return await access.limit_one(config)
    except AppException as e:
        if e.error_key == ErrorKey.NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/{model_id}/pipeline-configs",
    response_model=MLModelPipelineConfigRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.CREATE))]
)
async def create_pipeline_config(
    model_id: UUID,
    config_data: MLModelPipelineConfigCreate,
    service: MLModelPipelineConfigService = Injected(MLModelPipelineConfigService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Create a new pipeline configuration."""
    # Ensure model_id matches
    config_data.model_id = model_id

    try:
        config = await service.create(config_data)
        return await access.limit_one(config)
    except AppException as e:
        if e.error_key in (ErrorKey.ML_MODEL_NOT_FOUND, ErrorKey.WORKFLOW_NOT_FOUND):
            raise HTTPException(status_code=404, detail=str(e))
        if e.error_key == ErrorKey.INTERNAL_ERROR and "cron" in str(e).lower():
            raise HTTPException(status_code=409, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.put(
    "/{model_id}/pipeline-configs/{config_id}",
    response_model=MLModelPipelineConfigRead,
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.UPDATE))]
)
async def update_pipeline_config(
    model_id: UUID,
    config_id: UUID,
    config_update: MLModelPipelineConfigUpdate,
    service: MLModelPipelineConfigService = Injected(MLModelPipelineConfigService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Update a pipeline configuration."""
    try:
        config = await service.update(model_id, config_id, config_update)
        return await access.limit_one(config)
    except AppException as e:
        if e.error_key in (ErrorKey.NOT_FOUND, ErrorKey.WORKFLOW_NOT_FOUND):
            raise HTTPException(status_code=404, detail=str(e))
        if e.error_key == ErrorKey.INTERNAL_ERROR and "cron" in str(e).lower():
            raise HTTPException(status_code=409, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.delete(
    "/{model_id}/pipeline-configs/{config_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.DELETE))]
)
async def delete_pipeline_config(
    model_id: UUID,
    config_id: UUID,
    service: MLModelPipelineConfigService = Injected(MLModelPipelineConfigService)
):
    """Delete a pipeline configuration."""
    try:
        await service.delete(model_id, config_id)
        return None
    except AppException as e:
        if e.error_key == ErrorKey.NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


# ==================== Pipeline Run Endpoints ====================

@router.get(
    "/{model_id}/pipeline-runs",
    response_model=List[MLModelPipelineRunRead],
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.READ))]
)
async def get_pipeline_runs(
    model_id: UUID,
    status: Optional[PipelineRunStatus] = Query(None, description="Filter by status"),
    limit: int = Query(50, ge=1, le=100, description="Number of results"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
    service: MLModelPipelineRunService = Injected(MLModelPipelineRunService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Get all pipeline runs for a model."""
    try:
        runs = await service.get_by_model_id(model_id, status=status, limit=limit, offset=offset)
        return await access.limit(runs)
    except AppException as e:
        if e.error_key == ErrorKey.ML_MODEL_NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/{model_id}/pipeline-runs/{run_id}",
    response_model=MLModelPipelineRunRead,
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.READ))]
)
async def get_pipeline_run(
    model_id: UUID,
    run_id: UUID,
    service: MLModelPipelineRunService = Injected(MLModelPipelineRunService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Get a single pipeline run."""
    try:
        run = await service.get_by_id(model_id, run_id)
        return await access.limit_one(run)
    except AppException as e:
        if e.error_key == ErrorKey.NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/{model_id}/pipeline-runs",
    response_model=MLModelPipelineRunRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.CREATE))]
)
async def create_pipeline_run(
    model_id: UUID,
    run_data: MLModelPipelineRunCreate,
    request: Request,
    service: MLModelPipelineRunService = Injected(MLModelPipelineRunService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Create and execute a new pipeline run."""
    try:
        run = await service.create(model_id, run_data)

        # Queue async execution using Celery app from request
        try:
            celery_app = request.app.celery_app
            # Use send_task with the task name string (more reliable)
            result = celery_app.send_task(
                "execute_pipeline_run",
                args=[str(run.id)],
                queue=None  # Use default queue
            )
            logger.info(f"Queued pipeline run execution: {run.id}, task_id: {result.id}")
        except Exception as task_error:
            logger.error(f"Error queueing pipeline run task: {str(task_error)}", exc_info=True)
            # Fallback: try importing and calling directly
            try:
                from app.tasks.ml_model_pipeline_tasks import execute_pipeline_run_task
                execute_pipeline_run_task.delay(str(run.id))
                logger.info(f"Queued pipeline run execution (fallback): {run.id}")
            except Exception as fallback_error:
                logger.error(f"Error in fallback task queueing: {str(fallback_error)}", exc_info=True)
                # Don't fail the request, but log the error
                # The run is created, it just won't execute automatically

        return await access.limit_one(run)
    except AppException as e:
        if e.error_key == ErrorKey.ML_MODEL_NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/{model_id}/pipeline-runs/{run_id}/promote",
    response_model=PipelineRunPromoteResponse,
    dependencies=[Depends(auth), Depends(require_promote_permission)]
)
async def promote_pipeline_run(
    model_id: UUID,
    run_id: UUID,
    promote_data: MLModelPipelineRunPromote = MLModelPipelineRunPromote(),
    service: MLModelPipelineRunService = Injected(MLModelPipelineRunService)
):
    """Promote a completed pipeline run to update the model."""
    try:
        result = await service.promote_run(model_id, run_id, promote_data)
    except AppException as e:
        # Repositories raise "not found" with the default 400; keep the 404 and
        # let the global handler decide which details the client may see.
        if e.error_key in (ErrorKey.NOT_FOUND, ErrorKey.ML_MODEL_NOT_FOUND):
            e.status_code = 404
        raise
    return PipelineRunPromoteResponse(**result)


# ==================== Pipeline Artifact Endpoints ====================

@router.get(
    "/{model_id}/pipeline-runs/{run_id}/artifacts",
    response_model=List[MLModelPipelineArtifactRead],
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.READ))]
)
async def get_pipeline_artifacts(
    model_id: UUID,
    run_id: UUID,
    scan_missing: bool = Query(
        False,
        description=(
            "Scan a finished run's folders and record its files when it has none recorded "
            "(runs from before the run files fix, GEN-88)."
        ),
    ),
    service: MLModelPipelineArtifactService = Injected(MLModelPipelineArtifactService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Get all artifacts for a pipeline run."""
    try:
        files = await service.get_by_run_id(model_id, run_id, scan_missing=scan_missing)
        return await access.limit_files(run_id, files)
    except AppException as e:
        if e.error_key == ErrorKey.NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/{model_id}/pipeline-runs/{run_id}/artifacts/{artifact_id}/download",
    dependencies=[Depends(auth), Depends(permissions(P.MlModel.READ))]
)
async def download_artifact(
    model_id: UUID,
    run_id: UUID,
    artifact_id: UUID,
    service: MLModelPipelineArtifactService = Injected(MLModelPipelineArtifactService),
    access: MLPipelineAccess = Depends(pipeline_access),
):
    """Download an artifact file."""
    try:
        artifact = await service.get_by_id(model_id, run_id, artifact_id)
        shown = await access.limit_files(run_id, [artifact])
        if not shown:
            raise AppException(error_key=ErrorKey.NOT_FOUND)

        # Only a file inside the run's own folders (GEN-88). That check follows
        # the run's folders wherever they are, so a run's file downloads when
        # train/ or ml_models/ is a mounted (linked) volume, which the general
        # data-volume path check refuses; a path later turned into a link
        # elsewhere isn't served.
        from app.services.ml_pipeline_run_files import is_run_file

        if ".." in str(artifact.artifact_path).replace("\\", "/").split("/"):
            raise HTTPException(status_code=400, detail="Invalid file path")
        if not Path(artifact.artifact_path).exists():
            raise HTTPException(
                status_code=404,
                detail="Artifact file not found on disk"
            )
        if not is_run_file(str(artifact.artifact_path), run_id):
            raise HTTPException(status_code=404, detail="Artifact file not found in the run's folders")
        # Serve the file that was checked, not a path that could be relinked since.
        safe_serving_path = os.path.realpath(str(artifact.artifact_path))

        # Determine media type based on artifact type
        media_type = "application/octet-stream"
        if artifact.artifact_type.value == "metrics":
            media_type = "application/json"
        elif artifact.artifact_type.value == "logs":
            media_type = "text/plain"

        response = FileResponse(
            path=safe_serving_path,
            filename=shown[0].artifact_name,
            media_type=media_type,
            headers=no_store_headers(),
        )
        return response
    except HTTPException:
        raise
    except AppException as e:
        if e.error_key == ErrorKey.NOT_FOUND:
            raise HTTPException(status_code=404, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error downloading artifact: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error downloading artifact: {str(e)}")

