import os
import json
from uuid import UUID
from injector import inject
from sqlalchemy import Text, cast, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.future import select
from sqlalchemy.exc import IntegrityError
from typing import List, Optional, Sequence
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.json_values import same_json
from app.db.models.file import FileModel
from app.db.models.ml_model import MLModel, MLModelVersion
from app.db.models.workflow import WorkflowModel
from app.repositories.db_repository import DbRepository
from app.schemas.ml_model import MLModelCreate
from starlette_context import context
from starlette_context.errors import ContextDoesNotExistError
import logging

logger = logging.getLogger(__name__)


def set_column(row, field: str, value) -> None:
    """Set a column so that a JSON value changed from 1 to true is saved too.

    SQLAlchemy compares with ``==``, which takes the two for equal, and would leave
    the column out of the UPDATE.
    """
    changed = not same_json(getattr(row, field), value)
    setattr(row, field, value)
    if changed and isinstance(value, (dict, list)):
        flag_modified(row, field)


def _file_matches(table, pkl_file_id: Optional[UUID], pkl_file_paths: Sequence[str]) -> list:
    """Conditions under which a row of `table` (MLModel or MLModelVersion) points at a
    File Manager file, by id or by path.

    pkl_file_id is stored as free text, so the stored id is cleaned the way Python's
    UUID() reads it (no case, hyphens, braces, "urn:" or "uuid:" prefix): any spelling
    that still names this file counts.
    """
    stored_id = func.lower(table.pkl_file_id)
    for noise in ("urn:", "uuid:", "-", "{", "}"):
        stored_id = func.replace(stored_id, noise, "")
    found = [stored_id == pkl_file_id.hex] if pkl_file_id is not None else []
    if pkl_file_paths:
        found.append(table.pkl_file.in_(list(pkl_file_paths)))
        if table is MLModelVersion:
            # Another model's version may have been copied from the same file.
            found.append(table.source_pkl_file.in_(list(pkl_file_paths)))
    return found


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@inject
class MLModelsRepository(DbRepository[MLModel]):
    """Repository for ML model-related database operations."""

    def __init__(self, db: AsyncSession):
        super().__init__(MLModel, db)

    async def create(
        self,
        ml_model_data: MLModelCreate,
        training_metrics: Optional[dict] = None,
        trained_by: Optional[tuple[UUID, str]] = None,
    ) -> MLModel:
        """Create a new ML model."""
        try:
            trained_by_workflow_id, trained_by_node_id = trained_by or (None, None)
            new_ml_model = MLModel(
                name=ml_model_data.name,
                description=ml_model_data.description,
                model_type=ml_model_data.model_type,
                pkl_file=ml_model_data.pkl_file,
                pkl_file_id=ml_model_data.pkl_file_id,
                features=ml_model_data.features,
                target_variable=ml_model_data.target_variable,
                inference_params=ml_model_data.inference_params,
                training_metrics=training_metrics,
                trained_by_workflow_id=trained_by_workflow_id,
                trained_by_node_id=trained_by_node_id,
            )
            async with self.db.begin_nested():
                self.db.add(new_ml_model)
                await self.db.flush()
            await self.db.refresh(new_ml_model)
            return new_ml_model
        except IntegrityError as e:
            logger.error(f"IntegrityError while creating ML model: {str(e)}")
            raise AppException(
                error_key=ErrorKey.ML_MODEL_NAME_EXISTS
            ) from e

    async def get_by_id(self, ml_model_id: UUID) -> MLModel:
        """Fetch ML model by ID."""
        query = select(MLModel).where(
            MLModel.id == ml_model_id,
            MLModel.is_deleted == 0
        )
        result = await self.db.execute(query)
        ml_model = result.scalars().first()

        if not ml_model:
            raise AppException(error_key=ErrorKey.ML_MODEL_NOT_FOUND)

        return ml_model

    async def get_by_name(self, name: str) -> Optional[MLModel]:
        """Fetch ML model by name."""
        query = select(MLModel).where(
            MLModel.name == name,
            MLModel.is_deleted == 0
        )
        result = await self.db.execute(query)
        return result.scalars().first()

    async def is_file_referenced(self, pkl_file_id: Optional[UUID], pkl_file_paths: Sequence[str] = ()) -> bool:
        """True when a live ML model, or any version of one, points at this File Manager
        file, by id or by path. Retired versions count: their files are kept.

        pkl_file_id is stored as free text, so the stored id is cleaned the way Python's
        UUID() reads it (no case, hyphens, braces, "urn:" or "uuid:" prefix): any spelling
        that still names this file counts.
        """
        if pkl_file_id is None and not pkl_file_paths:
            return False
        by_model = select(MLModel.id).where(
            or_(*_file_matches(MLModel, pkl_file_id, pkl_file_paths)), MLModel.is_deleted == 0
        )
        by_version = (
            select(MLModelVersion.id)
            .join(MLModel, MLModel.id == MLModelVersion.model_id)
            .where(
                or_(*_file_matches(MLModelVersion, pkl_file_id, pkl_file_paths)),
                MLModelVersion.is_deleted == 0,
                MLModel.is_deleted == 0,
            )
        )
        for query in (by_model, by_version):
            result = await self.db.execute(query.limit(1))
            if result.first() is not None:
                return True
        return False

    async def is_live_upload_stored_at(self, path: str) -> bool:
        """True when `path` is where a live local File Manager record keeps its file.

        Such a file is that record's: only File Manager's delete, which checks who still
        uses it, may remove it.
        """
        # Compared resolved, both sides: a path can be spelled through a symlink or with
        # "..", and the record's folder as it was saved. Candidates share the file name.
        name = os.path.basename(path)
        if not name:
            return False
        target = os.path.realpath(path)
        query = select(FileModel.storage_path, FileModel.path).where(
            FileModel.storage_provider == "local",
            FileModel.is_deleted == 0,
            FileModel.path.like(f"%{_escape_like(name)}", escape="\\"),
        )
        result = await self.db.execute(query)
        for storage_path, stored_path in result.all():
            relative = os.path.normpath((stored_path or "").lstrip("/"))
            if not storage_path or not os.path.isabs(storage_path):
                # File Manager reads such a record from a folder of its own choosing (the
                # default or Settings folder), so any path ending in the record's own path
                # may be its file: keep it rather than guess.
                if target == relative or target.endswith(os.sep + relative):
                    return True
                continue
            if os.path.realpath(os.path.join(storage_path, relative)) == target:
                return True
        return False

    async def file_users(
        self, pkl_file_id: Optional[UUID], pkl_file_paths: Sequence[str] = (), limit: int = 5
    ) -> list[str]:
        """Name the live models and versions that point at this File Manager file, the
        same ones is_file_referenced counts, as "<model> v<n>" (or "<model>" for a row
        with no version), at most `limit` of them."""
        if pkl_file_id is None and not pkl_file_paths:
            return []
        versions = await self.db.execute(
            select(MLModel.name, MLModelVersion.version_number)
            .join(MLModel, MLModel.id == MLModelVersion.model_id)
            .where(
                or_(*_file_matches(MLModelVersion, pkl_file_id, pkl_file_paths)),
                MLModelVersion.is_deleted == 0,
                MLModel.is_deleted == 0,
            )
            .order_by(MLModel.name, MLModelVersion.version_number)
            .limit(limit)
        )
        rows = versions.all()
        users = [f"{name} v{number}" for name, number in rows]
        named = {name for name, _ in rows}
        models = await self.db.execute(
            select(MLModel.name)
            .where(or_(*_file_matches(MLModel, pkl_file_id, pkl_file_paths)), MLModel.is_deleted == 0)
            .order_by(MLModel.name)
            .limit(limit)
        )
        users += [name for name in models.scalars().all() if name not in named]
        return users[:limit]

    async def is_training_file_referenced(self, file_id: UUID, file_paths: Sequence[str] = ()) -> bool:
        """True when a live workflow version or ML model still points at this training upload.

        A Train Data Source node keeps the upload as csvFileId (and csvFilePath for local
        storage). Any mention of the id or path anywhere in a workflow's nodes counts, so
        a file is kept rather than deleted when in doubt.
        """
        if await self.is_file_referenced(file_id, file_paths):
            return True
        nodes_text = cast(WorkflowModel.nodes, Text)
        matches = [nodes_text.ilike(f"%{file_id}%"), nodes_text.ilike(f"%{file_id.hex}%")]
        # The nodes text is JSON, where a backslash or quote in a path is escaped (and,
        # as in Postgres jsonb::text, non-ASCII characters are not).
        path_spellings = {spelling for path in file_paths if path for spelling in (path, json.dumps(path, ensure_ascii=False)[1:-1])}
        matches += [nodes_text.contains(spelling, autoescape=True) for spelling in sorted(path_spellings)]
        query = select(WorkflowModel.id).where(
            or_(*matches),
            WorkflowModel.is_deleted == 0,
        ).limit(1)
        result = await self.db.execute(query)
        return result.first() is not None

    async def get_all(self) -> List[MLModel]:
        """Fetch all ML models."""
        query = (
            select(MLModel)
            .where(MLModel.is_deleted == 0)
            .order_by(MLModel.created_at.desc())
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update(self, ml_model_id: UUID, update_data: dict) -> MLModel:
        """Update an existing ML model."""
        ml_model = await self.get_by_id(ml_model_id)

        try:
            for key, value in update_data.items():
                if hasattr(ml_model, key):
                    set_column(ml_model, key, value)

            # Update the updated_by field from context
            try:
                ml_model.updated_by = context.get("user_id")
            except (LookupError, ContextDoesNotExistError):
                # Context not available (e.g., in background tasks), skip updating updated_by
                pass

            async with self.db.begin_nested():
                await self.db.flush()
            await self.db.refresh(ml_model)
            return ml_model
        except IntegrityError as e:
            logger.error(f"IntegrityError while updating ML model: {str(e)}")
            raise AppException(
                error_key=ErrorKey.ML_MODEL_NAME_EXISTS
            ) from e

    async def delete(self, ml_model_id: UUID) -> MLModel:
        """Soft delete an ML model."""
        ml_model = await self.get_by_id(ml_model_id)
        ml_model.is_deleted = 1
        await self.db.flush()
        return ml_model

    async def user_names(self, user_ids: Sequence[Optional[UUID]]) -> dict[UUID, str]:
        """Usernames by user id, in one query. A deleted or deactivated user keeps
        their name here: they still made the record."""
        from app.db.models.user import UserModel

        ids = list({u for u in user_ids if u is not None})
        if not ids:
            return {}
        result = await self.db.execute(
            select(UserModel.id, UserModel.username)
            .where(UserModel.id.in_(ids))
            .execution_options(include_deleted=True)
        )
        return {row.id: row.username for row in result.all()}
