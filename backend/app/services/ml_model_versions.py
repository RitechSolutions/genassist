"""Model versions: each change to a model's file or inputs is kept as a new version.

The model row keeps its columns and mirrors its Active version, so the readers
that don't know about versions (Inference, the ML Models screen, pipelines) keep
working. Only this service creates versions or moves the Active pointer.
"""

import asyncio
import copy
import logging
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, List, Optional
from uuid import UUID

from injector import inject
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.json_values import same_json
from app.core.utils.model_validator import ML_MODELS_DIR, resolve_model_path
from app.db.models.ml_model import PROMOTION_ACTIONS, MLModel, MLModelPromotion, MLModelValidationRows, MLModelVersion
from app.repositories.ml_model_versions import MLModelVersionsRepository
from app.repositories.ml_models import set_column
from app.schemas.ml_model import FEATURE_DEFAULTS_PARAM

logger = logging.getLogger(__name__)

# The columns a version keeps and the model row mirrors. A change to any of them
# makes a new version; name and description never do.
VERSIONED_FIELDS = (
    "pkl_file_id",
    "pkl_file",
    "model_type",
    "features",
    "target_variable",
    "inference_params",
    "training_metrics",
)

# How many candidates a model keeps open. Older ones are retired (their files
# are kept, and their runs can still be promoted), so a scheduled pipeline
# doesn't fill the model with versions nobody will look at.
OPEN_CANDIDATE_LIMIT = 10

# Copies of files that only had a local path, one per version.
VERSION_FILES_DIR = os.path.join(ML_MODELS_DIR, "versions")


@dataclass(frozen=True)
class VersionOrigin:
    """Where a new version comes from.

    source: training (Train Model), upload (a new uploaded file) or edit (the form).
    trained_by: the saved workflow and Train Model node that trained it (node unknown
    for a promoted pipeline run).
    pipeline_run_id: the pipeline run whose file it is.
    file_sha256: pass it when the caller already has the file's bytes.
    promoted_run: an earlier pipeline run being promoted. Its workflow version label
    and node come from the version the run recorded when it trained (left empty
    when it recorded none), not from the workflow as it is saved now. So does its
    recipe, when none is passed.
    recipe: how the version was trained (GEN-87), from Train Model.
    """

    source: str
    trained_by: Optional[tuple[UUID, Optional[str]]] = None
    file_sha256: Optional[str] = None
    pipeline_run_id: Optional[UUID] = None
    promoted_run: bool = False
    recipe: Optional[dict] = None


def _model_type_value(model_type: Any) -> Any:
    return getattr(model_type, "value", model_type)


def versioned_values(model: Any) -> dict:
    """The versioned columns of a model row, as a version stores them.

    With an uploaded file, pkl_file is only a local download of it, recorded by
    Inference, so it is neither part of the version nor a change.
    """
    values = {field: copy.deepcopy(getattr(model, field, None)) for field in VERSIONED_FIELDS}
    values["model_type"] = _model_type_value(values["model_type"])
    if values["pkl_file_id"]:
        values["pkl_file_id"] = str(values["pkl_file_id"])
        values["pkl_file"] = None
    # Empty metrics are no scores.
    values["training_metrics"] = values["training_metrics"] or None
    return values


# Why a version has no scores, by where it came from.
_NOT_SCORED_NOTES = {
    "upload": "Uploaded, not scored",
    "training": "Not scored: the training run couldn't score it (its warnings say why)",
    "edit": "Not scored: changed in the form, not trained",
}


def score_note(training_metrics: Optional[dict], source: str) -> Optional[str]:
    """How a version's scores were made, or why it has none. None for scores from
    a validation split, which is the usual way."""
    if not training_metrics:
        return _NOT_SCORED_NOTES.get(source, "Not scored")
    scoring = training_metrics.get("scoring")
    if isinstance(scoring, dict) and scoring.get("method") == "cross_validation":
        folds = scoring.get("folds")
        rows = scoring.get("rows")
        method = f"{folds}-fold cross-validation" if isinstance(folds, int) else "cross-validation"
        on_rows = f" on {rows:,} of the training rows" if isinstance(rows, int) else ""
        tuned = ", the rows its parameters were tuned on" if scoring.get("tuned") is True else ""
        prepared = ", with preparation learned inside each fold" if scoring.get("prepared_per_fold") is True else ""
        return f"Scored by {method}{on_rows}{tuned}{prepared} (no validation split)"
    return None


def _copy_local_file(model_id: UUID, pkl_file: str) -> Optional[str]:
    """Copy a local model file into the version files folder, so a later run that
    writes the same name can't replace this version's file. None when the file
    can't be read in place (outside the ML models folder, or missing) or can't be
    copied (for example a full disk); the version then uses the file in place."""
    source = resolve_model_path(pkl_file)
    if not source or not os.path.isfile(source):
        return None
    folder = os.path.join(VERSION_FILES_DIR, str(model_id))
    destination = os.path.join(folder, f"{uuid.uuid4().hex}.pkl")
    try:
        os.makedirs(folder, exist_ok=True)
        shutil.copyfile(source, destination)
    except OSError as e:
        # Like the checksum, the copy is a safeguard: the save goes on with the
        # file where it is rather than failing.
        logger.warning("Could not copy model file %s for a new version: %s", pkl_file, e)
        _remove_quietly(destination)
        return None
    return destination


def _same_file(values: dict, active: Optional[MLModelVersion]) -> bool:
    """True when the row still uses the Active version's file (its upload, or its
    local copy), so the new version shares it."""
    if active is None:
        return False
    if values["pkl_file_id"]:
        return str(active.pkl_file_id or "") == values["pkl_file_id"]
    return not active.pkl_file_id and bool(values["pkl_file"]) and active.pkl_file == values["pkl_file"]


def _trained_at(version: Any) -> Optional[datetime]:
    """When a version was trained, by its recipe, else its pipeline run, else its own
    date for one saved by Train Model. Other versions don't record it."""
    if version.recipe_trained_at:
        try:
            recorded = datetime.fromisoformat(version.recipe_trained_at)
            return recorded if recorded.tzinfo else recorded.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    if version.pipeline_run_id is not None:
        # Promoting an old run makes its version then, so created_at isn't the training.
        return version.run_completed_at
    return version.created_at if version.source == "training" else None


def _can_go_live(version: Any) -> bool:
    """promote() refuses a version of a run that didn't complete."""
    status = getattr(version.run_status, "value", version.run_status)
    return version.pipeline_run_id is None or status in (None, "completed")


def _uses_same_file(version: Any, other: Any) -> bool:
    """By checksum, or by upload or path where one has no checksum (a migrated version)."""
    if version.version_id == other.version_id:
        return True
    if version.file_sha256 and other.file_sha256:
        return version.file_sha256 == other.file_sha256
    if version.pkl_file_id or other.pkl_file_id:
        return version.pkl_file_id == other.pkl_file_id
    return bool(version.pkl_file) and version.pkl_file == other.pkl_file


def _file_dates(live: Any, versions: list) -> dict:
    """When the live version's file was trained, when it was trained or else added,
    and since when it is known to exist.

    An edit keeps the file of an earlier version, so all versions with the same file
    count, oldest first. A migrated version's date is the migration's: the file was
    there by then, but it wasn't trained or added then.
    """
    same_file = [v for v in versions if _uses_same_file(v, live)]
    trained_at = _trained_at(live) or next((t for t in map(_trained_at, same_file) if t), None)
    first = same_file[0]
    added_at = None if first.source == "migration" else first.created_at
    return {
        "trained_at": trained_at,
        "file_added_at": trained_at or added_at,
        "file_known_since": trained_at or first.created_at,
    }


def _local_file_name(version: Any) -> Optional[str]:
    """The name a version's local file was registered under. Its own copy has a
    random name, so a copy whose original path wasn't recorded has none."""
    if version.source_pkl_file:
        return os.path.basename(version.source_pkl_file)
    if not version.pkl_file:
        return None
    path = resolve_model_path(version.pkl_file) or version.pkl_file
    copies = os.path.join(os.path.abspath(VERSION_FILES_DIR), "")
    return None if os.path.abspath(path).startswith(copies) else os.path.basename(path)


def _as_uuid(value: Any) -> Optional[UUID]:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def remove_version_files(model_id: UUID) -> None:
    """Remove the local copies kept for a model's versions."""
    folder = os.path.join(VERSION_FILES_DIR, str(model_id))
    if os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)


_PENDING_FILE_REMOVALS = "ml_model_version_file_removals"


def remove_files_after_commit(session: Any, model_id: Optional[UUID] = None, paths: tuple = ()) -> None:
    """Queue file removals until `session` commits: the version copies of
    `model_id` and the local `paths`. A rollback drops the queue, so a delete
    that doesn't commit leaves every version's file in place."""
    info = getattr(session, "sync_session", session).info
    pending = info.setdefault(_PENDING_FILE_REMOVALS, [])
    if model_id is not None:
        pending.append(("versions", model_id))
    pending.extend(("file", path) for path in paths)


@event.listens_for(Session, "after_commit")
def _remove_committed_files(session: Session) -> None:
    if session.in_nested_transaction():
        return
    for kind, target in session.info.pop(_PENDING_FILE_REMOVALS, ()):
        if kind == "versions":
            remove_version_files(target)
            continue
        try:
            os.remove(target)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.error("Error deleting an earlier version's pkl file %s: %s", target, e)


@event.listens_for(Session, "after_rollback")
def _drop_rolled_back_removals(session: Session) -> None:
    if session.in_nested_transaction():
        return
    session.info.pop(_PENDING_FILE_REMOVALS, None)


def _remove_quietly(path: Optional[str]) -> None:
    if path and os.path.isfile(path):
        try:
            os.remove(path)
        except OSError as e:
            logger.warning("Could not remove the unused version file copy %s: %s", path, type(e).__name__)


def input_differences(active: Any, version: Any) -> List[str]:
    """How a version's inputs, target and model type differ from the Active
    version's, in words.

    Inference nodes send the Active version's inputs and read its kind of
    answer, so a version that adds or drops an input, predicts something else or
    is another type of model can break them. Input order doesn't matter.
    """
    old, new = list(active.features or []), list(version.features or [])
    differences = []
    added = [name for name in new if name not in old]
    dropped = [name for name in old if name not in new]
    if added:
        differences.append("adds " + ", ".join(added))
    if dropped:
        differences.append("drops " + ", ".join(dropped))
    if version.target_variable != active.target_variable:
        differences.append(f"predicts {version.target_variable} instead of {active.target_variable}")
    new_type, old_type = _model_type_value(version.model_type), _model_type_value(active.model_type)
    if new_type != old_type:
        differences.append(f"is a {new_type} model instead of {old_type}")
    return differences


def _current_settings(active: Any, version: Any) -> Optional[dict]:
    """The inference settings a promoted version should serve with, when they
    differ from its own: the Active version's settings (edited since this version
    trained) kept for this version's inputs, with this version's ratio baseline.
    None when there is nothing to carry over."""
    if active is None:
        return None
    from app.services.ml_models import _RATIO_BASELINE_PARAM, merge_model_inference_params

    own = version.inference_params if isinstance(version.inference_params, dict) else {}
    merged = merge_model_inference_params(
        active.inference_params, version.features or [], own.get(_RATIO_BASELINE_PARAM)
    )
    return merged if merged != (version.inference_params or None) else None


def _settings_by_key(params: Any) -> dict:
    """Inference settings with each feature's default as a setting of its own."""
    settings = dict(params) if isinstance(params, dict) else {}
    defaults = settings.pop(FEATURE_DEFAULTS_PARAM, None)
    by_key = {(name,): value for name, value in settings.items()}
    if isinstance(defaults, dict):
        by_key.update({(FEATURE_DEFAULTS_PARAM, name): value for name, value in defaults.items()})
    return by_key


def _uploaded_settings(active: Any, version: Any, active_at_upload: Any) -> Optional[dict]:
    """The inference settings a promoted upload should serve with, when they differ
    from its own. What the person set with the file is kept; a setting they left as
    it was follows the Active version, where it may have been corrected since."""
    if active is None or active_at_upload is None:
        return None
    from app.services.ml_models import _RATIO_BASELINE_PARAM, merge_model_inference_params

    own, before, live = (
        _settings_by_key(item.inference_params) for item in (version, active_at_upload, active)
    )
    missing = object()
    params: dict = {}
    for key in {**live, **own}:
        value = own.get(key, missing)
        if same_json(value, before.get(key, missing)):
            value = live.get(key, missing)
        if value is missing:
            continue
        if len(key) == 2:
            params.setdefault(FEATURE_DEFAULTS_PARAM, {})[key[1]] = value
        else:
            params[key[0]] = value
    merged = merge_model_inference_params(params, version.features or [], own.get((_RATIO_BASELINE_PARAM,)))
    return None if same_json(merged, version.inference_params or None) else merged


def _not_promotable(detail: str) -> AppException:
    return AppException(error_key=ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE, status_code=409, error_detail=detail)


@inject
class MLModelVersionsService:
    def __init__(self, repository: MLModelVersionsRepository):
        self.repository = repository

    async def record_if_changed(
        self, model_id: UUID, before: Optional[dict], origin: VersionOrigin
    ) -> Optional[MLModelVersion]:
        """Record a new version when the saved row differs from its Active version.

        Call after the row is saved, in the same transaction. The row is locked and
        read again first, so a save that waited on another one compares with what
        that one stored, not with what it read before. ``before`` (the row's values
        before this save) only decides for a model that has no Active version.
        """
        model = await self.repository.lock_model(model_id)
        active = await self._active(model)
        reference = versioned_values(active) if active is not None else before
        if same_json(versioned_values(model), reference):
            return None
        return await self.record_version(model, origin)

    async def record_version(self, model: MLModel, origin: VersionOrigin) -> Optional[MLModelVersion]:
        """Keep the model row's current file and inputs as a new version and make it Active.

        A model with no file (a pipeline's model before its first run) gets no
        version, so its active_version_id stays null, as after the migration.

        Call after the row is saved with its new values, in the same transaction.
        The previous Active version is retired. The row stays locked until the
        transaction ends, so a file that has to be downloaded for its checksum is
        best checksummed by the caller first (``origin.file_sha256``). A file the
        Active version already has is neither copied nor read again.
        """
        model = await self.repository.lock_model(model.id)
        values = versioned_values(model)
        if not values["pkl_file"] and not values["pkl_file_id"]:
            return None
        version, copied = await self._new_version(model, values, origin)
        if copied:
            model.pkl_file = copied
        previous = await self._active(model)
        await self._make_active(model, version)
        # A promoted pipeline run from before candidates is a promotion; any other
        # save that makes its new version Active is recorded as what it was.
        action = "promote" if origin.promoted_run else origin.source
        if action in PROMOTION_ACTIONS:
            await self.record_promotion(
                model.id, previous, version, action, pipeline_run_id=version.pipeline_run_id
            )
        return version

    async def record_candidate(self, model_id: UUID, changes: dict, origin: VersionOrigin) -> MLModelVersion:
        """Keep a training result as a new candidate version of the model.

        ``changes`` are the versioned columns the result differs in from the model
        row (the rest are taken from the row). Neither the row nor its Active
        version changes, so Inference keeps serving the Active version until the
        candidate is activated. Call in the caller's transaction.

        A candidate is made Active by Promote on the version (or on its pipeline
        run). A pipeline run ``origin`` names must be a run of this model;
        otherwise nothing is stored.
        """
        run_id = origin.pipeline_run_id
        if run_id is not None and not await self.repository.is_run_of_model(run_id, model_id):
            raise AppException(
                error_key=ErrorKey.ML_PIPELINE_RUN_NOT_PROMOTABLE,
                status_code=400,
                error_detail="A candidate version can only name a pipeline run of its own model.",
            )
        model = await self.repository.lock_model(model_id)
        current = {field: getattr(model, field, None) for field in VERSIONED_FIELDS}
        current.update({field: value for field, value in changes.items() if field in VERSIONED_FIELDS})
        version, _ = await self._new_version(model, versioned_values(SimpleNamespace(**current)), origin)
        await self.repository.flush()
        await self.repository.retire_candidates_beyond(model_id, OPEN_CANDIDATE_LIMIT)
        return version

    async def save_validation_rows(self, version_id: UUID, rows: Any) -> None:
        """Keep the rows a version was scored on (validation_rows.SavedRows). In a
        savepoint: a failure leaves the version as it is."""
        await self.repository.add_validation_rows(version_id, rows.scored_by, rows.row_count, rows.data)

    async def validation_rows(self, model_id: UUID, version_id: UUID) -> Optional[MLModelValidationRows]:
        """The rows the version was scored on, or None when none were kept."""
        return await self.repository.validation_rows_of(await self.repository.get_for_model(model_id, version_id))

    async def delete_validation_rows(self, model_id: UUID) -> None:
        await self.repository.delete_validation_rows(model_id)

    async def retire_candidates_before(self, model_id: UUID, version: MLModelVersion) -> int:
        """Retire the model's candidates older than ``version`` (just promoted):
        a newer model is live, so they are no longer on offer. Their files are
        kept, and their runs can still be promoted."""
        return await self.repository.retire_candidates_before(model_id, version.version_number)

    async def retire_run_candidates(self, pipeline_run_id: UUID) -> int:
        """Retire the candidates a pipeline run registered, when the run failed.
        An Active version is never retired. Returns how many were retired."""
        return await self.repository.retire_run_candidates(pipeline_run_id)

    async def _new_version(
        self, model: MLModel, values: dict, origin: VersionOrigin
    ) -> tuple[MLModelVersion, Optional[str]]:
        """Add a candidate version with ``values`` (the model row locked), and
        return it with the local copy made of its file, if one was made."""
        active = await self._active(model)
        copied = source_pkl_file = None
        file_sha256 = origin.file_sha256
        if _same_file(values, active):
            file_sha256 = file_sha256 or active.file_sha256
            source_pkl_file = active.source_pkl_file
        elif values["pkl_file"] and not values["pkl_file_id"]:
            copied = await asyncio.to_thread(_copy_local_file, model.id, values["pkl_file"])
            if copied:
                source_pkl_file = resolve_model_path(values["pkl_file"])
                values["pkl_file"] = copied
        try:
            if file_sha256 is None:
                file_sha256 = await self.checksum(values["pkl_file"], values["pkl_file_id"])
            trained_by_workflow_id, trained_by_node_id = origin.trained_by or (None, None)
            pipeline_run_id = origin.pipeline_run_id
            if pipeline_run_id is not None and not await self.repository.is_run_of_model(
                pipeline_run_id, model.id
            ):
                logger.warning("Pipeline run %s is not a run of model %s; not recorded", pipeline_run_id, model.id)
                pipeline_run_id = None
            recipe = origin.recipe
            if origin.promoted_run:
                # The workflow may have been saved as a newer version since the run
                # trained, so its label comes from the version the run recorded then.
                trained = (
                    await self.repository.first_version_of_run(model.id, pipeline_run_id)
                    if pipeline_run_id is not None
                    else None
                )
                workflow_version = trained.trained_by_workflow_version if trained else None
                trained_by_node_id = trained_by_node_id or (trained.trained_by_node_id if trained else None)
                if recipe is None and trained is not None:
                    recipe = trained.recipe
            else:
                workflow_version = await self.repository.workflow_version_label(trained_by_workflow_id)
            if recipe is None and _same_file(values, active):
                # Same file as the Active version (e.g. an inference settings
                # edit): it was trained the same way, as its checksum is kept.
                recipe = active.recipe

            version = MLModelVersion(
                model_id=model.id,
                version_number=await self.repository.next_version_number(model.id),
                stage="candidate",
                file_sha256=file_sha256,
                score_status="scored" if values["training_metrics"] else "not_scored",
                score_note=score_note(values["training_metrics"], origin.source),
                source=origin.source,
                trained_by_workflow_id=trained_by_workflow_id,
                trained_by_workflow_version=workflow_version,
                trained_by_node_id=trained_by_node_id,
                pipeline_run_id=pipeline_run_id,
                source_pkl_file=source_pkl_file,
                recipe=recipe,
                **values,
            )
            await self.repository.add(version)
        except BaseException:
            _remove_quietly(copied)
            raise
        return version, copied

    async def activate(self, model_id: UUID, version_id: UUID) -> MLModelVersion:
        """Make one of the model's versions Active: the row takes its file and inputs."""
        model = await self.repository.lock_model(model_id)
        version = await self.repository.get_for_model(model_id, version_id)
        for field in VERSIONED_FIELDS:
            value = copy.deepcopy(getattr(version, field))
            if field == "pkl_file" and version.pkl_file_id:
                # The model's local download belongs to the file it had before.
                value = None
            set_column(model, field, value)
        await self._make_active(model, version)
        return version

    async def promote(
        self,
        model_id: UUID,
        version_id: UUID,
        *,
        reason: Optional[str] = None,
        pipeline_run_id: Optional[UUID] = None,
        automatic: bool = False,
        expect: Optional[str] = None,
        confirm: bool = False,
    ) -> MLModelPromotion:
        """Make a version Active and record who did it, when, from which version and why.

        Promote, Roll back, Promote on a pipeline run and automatic promotions all
        come here. A retired version that has been Active before going Active
        again is a roll back; a candidate, or a candidate retired without ever
        going live, is a promotion. ``expect`` ("promote" or "roll_back") refuses the
        other kind, so each button does only what it says. With ``confirm`` false,
        a version whose inputs or target differ from the Active version's is
        refused with the differences, for the person to confirm. Call in the
        caller's transaction; the caller clears the model cache.
        """
        model = await self.repository.lock_model(model_id)
        version = await self.repository.get_for_model(model_id, version_id)
        name = f"v{version.version_number}"
        if model.active_version_id == version.id:
            raise _not_promotable(f"{name} is already Active.")
        if await self.repository.is_failed_run_version(version):
            raise _not_promotable(f"{name} comes from a pipeline run that did not complete, so it can't be made Active.")
        if automatic:
            action = "automatic"
        elif version.stage == "retired" and await self.has_been_active(version):
            action = "roll_back"
        else:
            action = "promote"
        if expect == "promote" and action == "roll_back":
            raise _not_promotable(f"{name} was retired. Roll back to it instead.")
        if expect == "roll_back" and action == "promote":
            raise _not_promotable(f"{name} has not been Active. Promote it instead.")
        active = await self._active(model)
        differences = input_differences(active, version) if active is not None else []
        if differences and not confirm:
            raise AppException(
                error_key=ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER,
                status_code=409,
                error_detail=f"{name} " + "; ".join(differences) + ".",
            )
        if action == "roll_back":
            settings = None
        elif version.source == "upload":
            settings = _uploaded_settings(active, version, await self._active_at_creation(version, active))
        else:
            settings = _current_settings(active, version)
        await self.activate(model_id, version.id)
        # A newer model is live: older candidates are no longer on offer.
        await self.retire_candidates_before(model_id, version)
        # Promote on the version names its pipeline run too, as Promote on the run does.
        run_id = pipeline_run_id if pipeline_run_id is not None else version.pipeline_run_id
        entry = await self.record_promotion(
            model_id, active, version, action, reason=reason, pipeline_run_id=run_id
        )
        if settings is not None:
            # Inference settings edited on the model after this version trained
            # still apply, as an edit on top of it. A roll back restores a version
            # exactly as it was.
            model.inference_params = settings
            await self.record_version(model, VersionOrigin(source="edit"))
        return entry

    async def _active_at_creation(
        self, version: MLModelVersion, active: Optional[MLModelVersion]
    ) -> Optional[MLModelVersion]:
        """The version that was Active when ``version`` was made, None when there was none.
        ``active`` is the one that is Active now."""
        older = {
            v.id: v
            for v in await self.repository.list_for_model(version.model_id)
            if v.version_number < version.version_number
        }
        next_entry = None
        for entry in await self.repository.list_promotions(version.model_id):
            if entry.to_version_id in older and entry.created_at <= version.created_at:
                return older[entry.to_version_id]
            next_entry = entry
        # It went Active before the history was kept: the first change since then
        # names it, and with no change it is still Active.
        before_id = next_entry.from_version_id if next_entry is not None else getattr(active, "id", None)
        return older.get(before_id)

    async def has_been_active(self, version: MLModelVersion) -> bool:
        """Whether the version was ever the model's Active version, so making it
        Active again is a roll back. A candidate retired when a newer one was
        promoted, or when too many were open, never was. The migration's version
        was Active when it was made, before the history existed."""
        if version.source == "migration":
            return True
        return await self.repository.has_been_active(version.model_id, version.id)

    async def record_promotion(
        self,
        model_id: UUID,
        from_version: Optional[MLModelVersion],
        to_version: MLModelVersion,
        action: str,
        *,
        reason: Optional[str] = None,
        pipeline_run_id: Optional[UUID] = None,
    ) -> MLModelPromotion:
        """Write the entry for a change of the Active version that has been made."""
        reason = (reason or "").strip() or None
        return await self.repository.add_promotion(
            MLModelPromotion(
                model_id=model_id,
                from_version_id=from_version.id if from_version is not None else None,
                from_version_number=from_version.version_number if from_version is not None else None,
                to_version_id=to_version.id,
                to_version_number=to_version.version_number,
                action=action,
                reason=reason,
                pipeline_run_id=pipeline_run_id,
            )
        )

    async def list_promotions(self, model_id: UUID) -> List[MLModelPromotion]:
        return await self.repository.list_promotions(model_id)

    async def retire(self, model_id: UUID, version_id: UUID) -> MLModelVersion:
        """Retire a version that isn't Active. Its file is kept."""
        model = await self.repository.lock_model(model_id)
        version = await self.repository.get_for_model(model_id, version_id)
        if model.active_version_id == version.id:
            raise AppException(error_key=ErrorKey.ML_MODEL_VERSION_IS_ACTIVE, status_code=409)
        version.stage = "retired"
        await self.repository.flush()
        return version

    async def list_versions(self, model_id: UUID) -> List[MLModelVersion]:
        return await self.repository.list_for_model(model_id)

    async def evaluations(self) -> list[dict]:
        """How each model's live version is doing (GEN-101), for MLModelEvaluationRead."""
        by_model: dict[UUID, list] = {}
        for row in await self.repository.evaluation_versions():
            by_model.setdefault(row.model_id, []).append(row)
        file_runs = await self.repository.runs_of_live_files()
        runs = await self.repository.last_finished_runs()

        evaluations = []
        for model_id, rows in by_model.items():
            versions = [r for r in rows if r.version_id is not None]
            live = next((v for v in versions if v.version_id == v.active_version_id), None)
            status, ended_at = runs.get(model_id, (None, None))
            evaluation = {
                "model_id": model_id,
                "last_run_status": status,
                "last_run_ended_at": ended_at,
                "last_trained_at": max(filter(None, map(_trained_at, filter(_can_go_live, versions))), default=None),
                "other_versions": [
                    {
                        "version_number": v.version_number,
                        "is_candidate": v.stage == "candidate",
                        "same_target": live is None or v.target_variable == live.target_variable,
                        "training_metrics": v.training_metrics,
                    }
                    for v in reversed(versions)
                    if v is not live and _can_go_live(v) and (v.stage == "candidate" or v.training_metrics)
                ],
            }
            if live is not None:
                run_scores, run_ended_at = file_runs.get(model_id, (None, None))
                dates = _file_dates(live, versions)
                if dates["trained_at"] is None and run_ended_at is not None:
                    dates = dict.fromkeys(dates, run_ended_at)
                evaluation |= {
                    "live_version_number": live.version_number,
                    "training_metrics": live.training_metrics if live.training_metrics is not None else run_scores,
                    **dates,
                }
            evaluations.append(evaluation)
        return evaluations

    async def file_names(self, versions: List[MLModelVersion]) -> dict[UUID, Optional[str]]:
        """Each version's file name by version id; None when it isn't known."""
        file_ids = {v.id: _as_uuid(v.pkl_file_id) for v in versions if v.pkl_file_id}
        names = await self.repository.uploaded_file_names({i for i in file_ids.values() if i is not None})
        return {v.id: names.get(file_ids[v.id]) if v.pkl_file_id else _local_file_name(v) for v in versions}

    async def get_version(self, model_id: UUID, version_id: UUID) -> MLModelVersion:
        return await self.repository.get_for_model(model_id, version_id)

    async def get_version_in_savepoint(self, model_id: UUID, version_id: UUID) -> MLModelVersion:
        """get_version for a caller that goes on when the read fails: a database error
        is undone alone, and the caller's transaction stays usable."""
        async with self.repository.db.begin_nested():
            return await self.repository.get_for_model(model_id, version_id)

    async def _active(self, model: MLModel) -> Optional[MLModelVersion]:
        if model.active_version_id is None:
            return None
        try:
            return await self.repository.get_for_model(model.id, model.active_version_id)
        except AppException:
            return None

    async def _make_active(self, model: MLModel, version: MLModelVersion) -> None:
        previous_id = model.active_version_id
        if previous_id is not None and previous_id != version.id:
            try:
                previous = await self.repository.get_for_model(model.id, previous_id)
                previous.stage = "retired"
            except AppException:  # a deleted previous version has nothing to retire
                logger.warning("Active version %s of model %s was not found", previous_id, model.id)
        version.stage = "candidate"
        model.active_version_id = version.id
        await self.repository.flush()

    @staticmethod
    async def checksum(pkl_file: Optional[str], pkl_file_id: Optional[str]) -> Optional[str]:
        """SHA-256 of a model file. A checksum that can't be computed is left
        empty rather than blocking the save; the file was already checked."""
        from app.services.ml_model_artifacts import artifact_sha256

        try:
            return await artifact_sha256(pkl_file, pkl_file_id)
        except Exception as e:
            logger.warning("Could not compute the model file checksum: %s", type(e).__name__)
            return None
