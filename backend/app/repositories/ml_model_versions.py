from datetime import datetime
from typing import Iterable, List, Optional
from uuid import UUID

from injector import inject
from sqlalchemy import and_, delete, func, insert, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.models.file import FileModel
from app.db.models.ml_model import MLModel, MLModelPromotion, MLModelValidationRows, MLModelVersion
from app.db.models.ml_model_pipeline import MLModelPipelineRun, PipelineRunStatus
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

    async def add_validation_rows(self, version_id: UUID, scored_by: str, row_count: int, data: bytes) -> None:
        """A plain INSERT: adding an object would copy the rows into the audit log,
        where they would outlive the version."""
        async with self.db.begin_nested():
            await self.db.execute(
                insert(MLModelValidationRows).values(
                    version_id=version_id, scored_by=scored_by, row_count=row_count, data=data
                )
            )

    async def validation_rows_of(self, version: MLModelVersion) -> Optional[MLModelValidationRows]:
        """The rows the version was scored on. A version made by an edit keeps the
        file and the scores of an earlier one, so it has that one's rows."""
        own = MLModelVersion.id == version.id
        same = (
            and_(
                MLModelVersion.model_id == version.model_id,
                MLModelVersion.file_sha256 == version.file_sha256,
                MLModelVersion.training_metrics == version.training_metrics,
            )
            if version.file_sha256 and version.training_metrics
            else own
        )
        result = await self.db.execute(
            select(MLModelValidationRows)
            .join(MLModelVersion, MLModelVersion.id == MLModelValidationRows.version_id)
            .where(or_(own, same))
            .order_by(own.desc(), MLModelVersion.version_number.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def delete_validation_rows(self, model_id: UUID) -> None:
        """Remove the rows of all the model's versions. Really deleted, not marked:
        they hold values of the training data."""
        versions = select(MLModelVersion.id).where(MLModelVersion.model_id == model_id)
        await self.db.execute(
            delete(MLModelValidationRows)
            .where(MLModelValidationRows.version_id.in_(versions))
            .execution_options(synchronize_session=False)
        )

    async def list_for_model(self, model_id: UUID) -> List[MLModelVersion]:
        """The model's versions, newest first."""
        result = await self.db.execute(
            select(MLModelVersion)
            .where(MLModelVersion.model_id == model_id, MLModelVersion.is_deleted == 0)
            .order_by(MLModelVersion.version_number.desc())
        )
        return list(result.scalars().all())

    async def evaluation_versions(self) -> list:
        """Every live model with each of its versions, oldest first, and when the
        version's run completed. A model without versions has one row with none."""
        result = await self.db.execute(
            select(
                MLModel.id.label("model_id"),
                MLModel.active_version_id,
                MLModelVersion.id.label("version_id"),
                MLModelVersion.version_number,
                MLModelVersion.stage,
                MLModelVersion.source,
                MLModelVersion.file_sha256,
                MLModelVersion.pkl_file_id,
                MLModelVersion.pkl_file,
                MLModelVersion.training_metrics,
                MLModelVersion.target_variable,
                MLModelVersion.created_at,
                MLModelVersion.pipeline_run_id,
                MLModelVersion.recipe["trained_at"].astext.label("recipe_trained_at"),
                MLModelPipelineRun.completed_at.label("run_completed_at"),
                MLModelPipelineRun.status.label("run_status"),
            )
            .select_from(MLModel)
            .outerjoin(
                MLModelVersion, and_(MLModelVersion.model_id == MLModel.id, MLModelVersion.is_deleted == 0)
            )
            .outerjoin(MLModelPipelineRun, MLModelPipelineRun.id == MLModelVersion.pipeline_run_id)
            .where(MLModel.is_deleted == 0)
            .order_by(MLModel.id, MLModelVersion.version_number.asc())
        )
        return list(result.all())

    async def runs_of_live_files(self) -> dict[UUID, tuple[Optional[dict], Optional[datetime]]]:
        """By model id, for live versions missing their scores or training date: the
        scores and end of the completed run that made their file. A migrated version
        doesn't name its run, so the uploaded file's id also finds it. A run can make
        several files but its output describes one, so the ids must agree
        when both are recorded; a null id means that file was never registered."""
        output = MLModelPipelineRun.execution_output["output"]
        run_file = output["pkl_file_id"].astext
        result = await self.db.execute(
            select(MLModel.id, output["metrics"], output["baseline"], MLModelPipelineRun.completed_at)
            .join(MLModelVersion, MLModelVersion.id == MLModel.active_version_id)
            .join(
                MLModelPipelineRun,
                and_(
                    MLModelPipelineRun.model_id == MLModel.id,
                    or_(
                        run_file == MLModelVersion.pkl_file_id,
                        and_(
                            MLModelPipelineRun.id == MLModelVersion.pipeline_run_id,
                            or_(~output.has_key("pkl_file_id"), MLModelVersion.pkl_file_id.is_(None)),
                        ),
                    ),
                ),
            )
            .where(
                MLModel.is_deleted == 0,
                MLModelPipelineRun.is_deleted == 0,
                MLModelPipelineRun.status == PipelineRunStatus.COMPLETED,
                or_(
                    # None is stored as JSON null, which IS NULL doesn't match.
                    func.coalesce(func.jsonb_typeof(MLModelVersion.training_metrics), "null") == "null",
                    MLModelVersion.source.in_(["migration", "edit"]),
                ),
            )
            .order_by(MLModelPipelineRun.created_at.asc())
        )
        return {
            model_id: (
                {**metrics, **({"baseline": baseline} if isinstance(baseline, dict) else {})}
                if isinstance(metrics, dict)
                else None,
                completed_at,
            )
            for model_id, metrics, baseline, completed_at in result.all()
        }

    async def last_finished_runs(self) -> dict[UUID, tuple]:
        """Each model's newest completed or failed run by model id: its status and when it ended."""
        result = await self.db.execute(
            select(
                MLModelPipelineRun.model_id,
                MLModelPipelineRun.status,
                func.coalesce(
                    MLModelPipelineRun.completed_at, MLModelPipelineRun.started_at, MLModelPipelineRun.created_at
                ),
            )
            .distinct(MLModelPipelineRun.model_id)
            .where(
                MLModelPipelineRun.is_deleted == 0,
                MLModelPipelineRun.status.in_([PipelineRunStatus.COMPLETED, PipelineRunStatus.FAILED]),
            )
            .order_by(MLModelPipelineRun.model_id, MLModelPipelineRun.created_at.desc())
        )
        return {model_id: (status.value, ended_at) for model_id, status, ended_at in result.all()}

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
        the Active version and the newest uploaded file: training runs must not
        retire a file someone uploaded and has yet to promote."""
        candidates = (
            select(MLModelVersion.id)
            .where(
                MLModelVersion.model_id == model_id,
                MLModelVersion.stage == "candidate",
                MLModelVersion.is_deleted == 0,
            )
            .order_by(MLModelVersion.version_number.desc())
        )
        newest = candidates.limit(keep)
        newest_upload = candidates.where(MLModelVersion.source == "upload").limit(1)
        return await self._retire_candidates(
            model_id, and_(MLModelVersion.id.not_in(newest), MLModelVersion.id.not_in(newest_upload))
        )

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
