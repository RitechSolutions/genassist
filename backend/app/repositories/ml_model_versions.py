from typing import Iterable, List, Optional
from uuid import UUID

from injector import inject
from sqlalchemy import func, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.models.file import FileModel
from app.db.models.ml_model import MLModel, MLModelPromotion, MLModelVersion
from app.db.models.ml_model_pipeline import MLModelPipelineRun
from app.db.models.workflow import WorkflowModel
from app.repositories.db_repository import DbRepository


@inject
class MLModelVersionsRepository(DbRepository[MLModelVersion]):
    """Database access for model versions. Only MLModelVersionsService writes through it."""

    def __init__(self, db: AsyncSession):
        super().__init__(MLModelVersion, db)

    async def lock_model(self, model_id: UUID) -> MLModel:
        """Lock the live model row until the transaction ends, so only one caller
        at a time allocates a version number or moves the Active pointer."""
        result = await self.db.execute(
            select(MLModel)
            .where(MLModel.id == model_id, MLModel.is_deleted == 0)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        model = result.scalars().first()
        if model is None:
            raise AppException(error_key=ErrorKey.ML_MODEL_NOT_FOUND, status_code=404)
        return model

    async def next_version_number(self, model_id: UUID) -> int:
        """The number after the model's highest. Call with the model row locked;
        the unique constraint backs it up."""
        result = await self.db.execute(
            select(func.coalesce(func.max(MLModelVersion.version_number), 0)).where(
                MLModelVersion.model_id == model_id
            )
        )
        return int(result.scalar_one()) + 1

    async def add(self, version: MLModelVersion) -> MLModelVersion:
        async with self.db.begin_nested():
            self.db.add(version)
            await self.db.flush()
        return version

    async def flush(self) -> None:
        async with self.db.begin_nested():
            await self.db.flush()

    async def get_for_model(self, model_id: UUID, version_id: UUID) -> MLModelVersion:
        result = await self.db.execute(
            select(MLModelVersion).where(
                MLModelVersion.id == version_id,
                MLModelVersion.model_id == model_id,
                MLModelVersion.is_deleted == 0,
            )
        )
        version = result.scalars().first()
        if version is None:
            raise AppException(error_key=ErrorKey.ML_MODEL_VERSION_NOT_FOUND, status_code=404)
        return version

    async def list_for_model(self, model_id: UUID) -> List[MLModelVersion]:
        """The model's versions, newest first."""
        result = await self.db.execute(
            select(MLModelVersion)
            .where(MLModelVersion.model_id == model_id, MLModelVersion.is_deleted == 0)
            .order_by(MLModelVersion.version_number.desc())
        )
        return list(result.scalars().all())

    async def uploaded_file_names(self, file_ids: Iterable[UUID]) -> dict[UUID, str]:
        """File Manager names by file id, in one query. A deleted file keeps its
        name here: the version was still made from it."""
        ids = list(file_ids)
        if not ids:
            return {}
        result = await self.db.execute(
            select(FileModel.id, FileModel.name)
            .where(FileModel.id.in_(ids))
            .execution_options(include_deleted=True)
        )
        return {file_id: name for file_id, name in result.all()}

    async def workflow_version_label(self, workflow_id: Optional[UUID]) -> Optional[str]:
        """The version label of the saved workflow that trained a version, if it still exists."""
        if workflow_id is None:
            return None
        result = await self.db.execute(select(WorkflowModel.version).where(WorkflowModel.id == workflow_id))
        return result.scalar_one_or_none()

    async def first_version_of_run(self, model_id: UUID, run_id: UUID) -> Optional[MLModelVersion]:
        """The version a pipeline run recorded when it trained the model, if any."""
        result = await self.db.execute(
            select(MLModelVersion)
            .where(
                MLModelVersion.model_id == model_id,
                MLModelVersion.pipeline_run_id == run_id,
                MLModelVersion.is_deleted == 0,
            )
            .order_by(MLModelVersion.version_number.asc())
            .limit(1)
        )
        return result.scalars().first()

    async def is_run_of_model(self, run_id: UUID, model_id: UUID) -> bool:
        """True when the pipeline run exists and belongs to this model."""
        result = await self.db.execute(
            select(MLModelPipelineRun.id).where(
                MLModelPipelineRun.id == run_id, MLModelPipelineRun.model_id == model_id
            )
        )
        return result.first() is not None

    async def get_for_run(
        self, model_id: UUID, pipeline_run_id: UUID, pkl_file_id: Optional[str] = None
    ) -> Optional[MLModelVersion]:
        """The newest version a pipeline run registered for this model, if any.

        With ``pkl_file_id``, the version holding that file: a run with two Train
        Model nodes for the same model registers a version for each.
        """
        query = select(MLModelVersion).where(
            MLModelVersion.model_id == model_id,
            MLModelVersion.pipeline_run_id == pipeline_run_id,
            MLModelVersion.is_deleted == 0,
        )
        if pkl_file_id is not None:
            query = query.where(MLModelVersion.pkl_file_id == str(pkl_file_id))
        result = await self.db.execute(query.order_by(MLModelVersion.version_number.desc()).limit(1))
        return result.scalars().first()

    async def retire_candidates_before(self, model_id: UUID, version_number: int) -> int:
        """Retire the model's candidates older than ``version_number``, leaving
        the Active version."""
        return await self._retire_candidates(
            model_id, MLModelVersion.version_number < version_number
        )

    async def retire_candidates_beyond(self, model_id: UUID, keep: int) -> int:
        """Retire the model's candidates beyond its ``keep`` newest ones, leaving
        the Active version."""
        newest = (
            select(MLModelVersion.id)
            .where(
                MLModelVersion.model_id == model_id,
                MLModelVersion.stage == "candidate",
                MLModelVersion.is_deleted == 0,
            )
            .order_by(MLModelVersion.version_number.desc())
            .limit(keep)
        )
        return await self._retire_candidates(model_id, MLModelVersion.id.not_in(newest))

    async def _retire_candidates(self, model_id: UUID, condition) -> int:
        active_id = select(MLModel.active_version_id).where(MLModel.id == model_id).scalar_subquery()
        result = await self.db.execute(
            update(MLModelVersion)
            .where(
                MLModelVersion.model_id == model_id,
                MLModelVersion.stage == "candidate",
                MLModelVersion.is_deleted == 0,
                MLModelVersion.id.is_distinct_from(active_id),
                condition,
            )
            .values(stage="retired")
            .execution_options(synchronize_session="fetch")
        )
        return result.rowcount or 0

    async def retire_run_candidates(self, pipeline_run_id: UUID) -> int:
        """Retire a run's candidates, leaving any version that is Active."""
        active_ids = select(MLModel.active_version_id).where(MLModel.active_version_id.is_not(None))
        result = await self.db.execute(
            update(MLModelVersion)
            .where(
                MLModelVersion.pipeline_run_id == pipeline_run_id,
                MLModelVersion.stage == "candidate",
                MLModelVersion.id.not_in(active_ids),
            )
            .values(stage="retired")
            .execution_options(synchronize_session="fetch")
        )
        return result.rowcount or 0

    async def add_promotion(self, promotion: MLModelPromotion) -> MLModelPromotion:
        async with self.db.begin_nested():
            self.db.add(promotion)
            await self.db.flush()
        return promotion

    async def has_been_active(self, model_id: UUID, version_id: UUID) -> bool:
        """True when the history shows the version Active at some point: an entry
        made it Active, or one replaced it."""
        result = await self.db.execute(
            select(MLModelPromotion.id)
            .where(
                MLModelPromotion.model_id == model_id,
                or_(MLModelPromotion.to_version_id == version_id, MLModelPromotion.from_version_id == version_id),
            )
            .limit(1)
        )
        return result.first() is not None

    async def list_promotions(self, model_id: UUID) -> List[MLModelPromotion]:
        """The model's promotions and roll backs, newest first."""
        result = await self.db.execute(
            select(MLModelPromotion)
            .where(MLModelPromotion.model_id == model_id)
            .order_by(MLModelPromotion.created_at.desc(), MLModelPromotion.id.desc())
        )
        return list(result.scalars().all())

    async def is_failed_run_version(self, version: MLModelVersion) -> bool:
        """True when the version was trained by a pipeline run that didn't complete."""
        if version.pipeline_run_id is None:
            return False
        result = await self.db.execute(
            select(MLModelPipelineRun.status).where(MLModelPipelineRun.id == version.pipeline_run_id)
        )
        status = result.scalar_one_or_none()
        return status is not None and getattr(status, "value", status) != "completed"
