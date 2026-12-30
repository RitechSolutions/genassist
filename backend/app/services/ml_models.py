import logging
import math
import numbers
import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence
from uuid import UUID

import numpy as np
from injector import inject

from app.auth.utils import get_current_user_id
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.json_values import same_json
from app.core.utils.storage_path import path_relative_to_tenant_root
from app.core.utils.training_upload import is_stored_training_upload
from app.db.models.file import FileModel
from app.db.models.ml_model import MLModel, MLModelVersion
from app.repositories.ml_models import MLModelsRepository
from app.schemas.ml_model import (
    FEATURE_DEFAULTS_PARAM,
    MLModelCreate,
    MLModelFileDetails,
    MLModelUpdate,
    is_in_ml_models_dir,
)
from app.services.ml_model_artifacts import (
    ModelArtifactContract,
    RegistryContractCheck,
    file_feature_names,
    load_model_artifact_contract,
    validate_model_artifact_registration,
)
from app.services.ml_model_manager import ML_MODELS_UPLOAD_DIR, is_outdated_download
from app.services import ml_model_versions as versions_module
from app.services.ml_model_usage import MLModelUsageService
from app.services.ml_model_versions import (
    MLModelVersionsService,
    VersionOrigin,
    VERSIONED_FIELDS,
    remove_files_after_commit,
    versioned_values,
)

logger = logging.getLogger(__name__)

# Uploads from POST /ml-models/upload are stored under this File Manager folder.
ML_MODEL_UPLOAD_FOLDER = "ml_models"
# The form uploads a file as soon as it is chosen and can stay open a long while
# before it is saved or closed; older uploads are never read or discarded this way.
UNUSED_UPLOAD_MAX_AGE = timedelta(hours=24)


# Train Data Source uploads (POST /file-manager/upload and its upload sessions) go here.
TRAINING_UPLOAD_FOLDER = "uploads"
# The Train Data Source dialog can stay open a long while between picking a file and
# closing it, so its unused uploads may be discarded for longer than a rejected .pkl.
UNUSED_TRAINING_UPLOAD_MAX_AGE = timedelta(hours=24)


def _upload_folder_path(file: FileModel) -> str:
    """File path without the S3 tenant root, so 'tenants/<slug>/ml_models/x.pkl' reads as 'ml_models/x.pkl'."""
    if file.storage_provider == "s3":
        return path_relative_to_tenant_root(file.path)
    return str(file.path or "")


def _is_own_recent_upload(file: FileModel, file_manager: Any, folder: str, max_age: timedelta) -> bool:
    """True for a file the caller uploaded into `folder` within `max_age`, on the current storage."""
    created_at = file.created_at
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    # Delete only through the storage the file was saved to: if File Manager Settings
    # changed since the upload, the delete would miss the file but still drop its record.
    provider = getattr(file_manager, "storage_provider", None)
    same_storage = (
        provider is not None
        and getattr(provider, "name", None) == file.storage_provider
        and str(provider.get_base_path()) == str(file.storage_path)
    )
    return (
        same_storage
        and _upload_folder_path(file).startswith(f"{folder}/")
        and file.created_by is not None
        and file.created_by == get_current_user_id()
        and created_at is not None
        and datetime.now(timezone.utc) - created_at <= max_age
    )

_RATIO_BASELINE_PARAM = "ratioBaselineColumn"
STALE_CATEGORICAL_DEFAULT_WARNING_PREFIX = (
    "Feature default(s) no longer match categories fitted by this run"
)

# Same labels the UI shows (frontend/src/constants/mlModelTypes.ts).
MODEL_TYPE_LABELS = {
    "xgboost": "XGBoost",
    "lightgbm": "LightGBM",
    "catboost": "CatBoost",
    "random_forest": "Random Forest",
    "extra_trees": "Extra Trees",
    "gradient_boosting": "Gradient Boosting",
    "decision_tree": "Decision Tree",
    "linear_regression": "Linear Regression",
    "ridge_regression": "Ridge Regression",
    "lasso_regression": "Lasso Regression",
    "elastic_net": "Elastic Net",
    "logistic_regression": "Logistic Regression",
    "svm": "Support Vector Machine",
    "knn": "K-Nearest Neighbors",
    "neural_network": "Neural Network",
}


def _model_type_value(model_type: Any) -> str:
    return str(getattr(model_type, "value", model_type) or "").lower()


def model_type_mismatch_message(
    model_name: Optional[str], registered_type: Any, trained_type: Any
) -> Optional[str]:
    """Explain why a model of one type can't take a file trained as another.

    A model's type is chosen when it is registered; a training run must not
    change it, so a run whose Train Model node trains a different type is
    refused. Returns None when the types match (or the model has none yet).
    """
    registered = _model_type_value(registered_type)
    trained = _model_type_value(trained_type)
    if not registered or not trained or registered == trained:
        return None
    registered_label = MODEL_TYPE_LABELS.get(registered, registered)
    trained_label = MODEL_TYPE_LABELS.get(trained, trained)
    return (
        f"Model '{model_name}' is registered as {registered_label}, but the Train Model "
        f"node is set to {trained_label}. The model was not changed. Set the Train Model "
        f"node's Model Type to {registered_label}, or register a new {trained_label} model."
    )


def _category_key(value: Any) -> Any:
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, bool):
        return ("bool", value)
    return value


def stale_categorical_defaults(inference_params, categorical_contracts) -> list[str]:
    if not isinstance(inference_params, dict) or not isinstance(categorical_contracts, dict):
        return []
    defaults = inference_params.get(FEATURE_DEFAULTS_PARAM)
    if not isinstance(defaults, dict):
        return []

    stale_defaults = []
    for name, default in defaults.items():
        contract = categorical_contracts.get(name)
        if not isinstance(contract, dict) or not isinstance(contract.get("values"), list):
            continue
        values = contract["values"]
        if contract.get("normalize_keys"):
            from app.modules.workflow.engine.nodes.ml.ml_utils import ordinal_key

            matches = ordinal_key(default) in {ordinal_key(value) for value in values}
        else:
            matches = _category_key(default) in {
                _category_key(value) for value in values
            }
        if not matches:
            stale_defaults.append(name)
    return sorted(stale_defaults)


def merge_model_inference_params(
    existing_params: Any,
    feature_names: Sequence[str],
    ratio_baseline_column: Optional[str],
) -> Optional[dict]:
    """Preserve explicit per-model settings that remain valid for the feature set."""
    merged = dict(existing_params) if isinstance(existing_params, dict) else {}
    feature_set = set(feature_names)
    existing_defaults = merged.get(FEATURE_DEFAULTS_PARAM)

    retained_defaults = {}
    if isinstance(existing_defaults, dict):
        retained_defaults = {
            name: value
            for name, value in existing_defaults.items()
            if name in feature_set
        }

    if retained_defaults:
        merged[FEATURE_DEFAULTS_PARAM] = retained_defaults
    else:
        merged.pop(FEATURE_DEFAULTS_PARAM, None)

    if ratio_baseline_column:
        merged[_RATIO_BASELINE_PARAM] = ratio_baseline_column
    else:
        merged.pop(_RATIO_BASELINE_PARAM, None)

    return merged or None


def validate_model_inference_params(
    feature_names: Optional[Sequence[str]],
    inference_params: Any,
) -> None:
    if not isinstance(inference_params, dict):
        return

    feature_defaults = inference_params.get(FEATURE_DEFAULTS_PARAM)
    if not isinstance(feature_defaults, dict):
        return

    feature_set = set(feature_names or [])
    unknown_defaults = sorted(name for name in feature_defaults if name not in feature_set)
    if unknown_defaults:
        raise AppException(
            error_key=ErrorKey.ML_INFERENCE_INPUT_INVALID,
            error_detail=(
                "Feature defaults reference unknown model feature(s): "
                f"{', '.join(unknown_defaults)}."
            ),
        )


def _finite_numbers(values: dict) -> dict:
    clean = {}
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            continue
        value = float(value)
        if math.isfinite(value):
            clean[str(key)] = value
    return clean


def normalize_training_metrics(metrics: Optional[dict]) -> Optional[dict]:
    """Keep only finite numeric metric values (numpy scalars included), plus
    the baseline scored next to them (GEN-81): its numeric metrics, its
    "method" and "label" text, and the "reason" an average was used (GEN-165).
    Also how the scores were made ("scoring": its "method" and, for
    cross-validation, its "folds", the "rows" used when not all, and whether it was
    "tuned" on those rows and "prepared_per_fold"), when there are scores.

    ``None`` stays ``None``; anything else that is not a dict becomes ``{}``.
    """
    if metrics is None:
        return None
    if not isinstance(metrics, dict):
        return {}
    clean = _finite_numbers(metrics)
    baseline = metrics.get("baseline")
    if isinstance(baseline, dict):
        kept = _finite_numbers(baseline)
        for key, limit in (("method", 100), ("label", 100), ("reason", 300)):
            if isinstance(baseline.get(key), str):
                kept[key] = baseline[key][:limit]
        if kept:
            clean["baseline"] = kept
    scoring = metrics.get("scoring")
    if clean and isinstance(scoring, dict) and isinstance(scoring.get("method"), str):
        kept_scoring: dict = {"method": scoring["method"][:50]}
        for key in ("folds", "rows"):
            count = scoring.get(key)
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                kept_scoring[key] = count
        for key in ("tuned", "prepared_per_fold"):
            if scoring.get(key) is True:
                kept_scoring[key] = True
        clean["scoring"] = kept_scoring
    return clean


def _collect_notices(notices: Optional[list[str]], check: Optional[RegistryContractCheck]) -> None:
    if notices is not None and check is not None:
        notices.extend(check.notices)


def _ensure_type_matches_file(check: Optional[RegistryContractCheck], model_type: Any) -> None:
    """Refuse a model type the uploaded file contradicts."""
    in_file = check.model_type if check is not None else None
    if in_file is None or in_file == _model_type_value(model_type):
        return
    raise AppException(
        error_key=ErrorKey.ML_MODEL_ARTIFACT_INVALID,
        error_detail=(
            f"The model file is a {MODEL_TYPE_LABELS.get(in_file, in_file)} model, "
            f"not {MODEL_TYPE_LABELS.get(_model_type_value(model_type), model_type)}."
        ),
    )


def _candidate_notice(version: Any) -> str:
    return (
        f"v{version.version_number} is a candidate. Workflows can use it once someone promotes it "
        "on the model's page."
    )


@dataclass
class _PreparedUpdate:
    """An update that passed its checks: the columns to write, the row's versioned
    values before it (None without versions), and where a new version comes from."""

    data: dict
    before: Optional[dict]
    origin: Optional[VersionOrigin]
    file_changed: bool
    check: Any = None


def _upload_paths(file: Any) -> set[str]:
    """The on-disk paths a model may point at an upload by, through pkl_file alone: the
    copy the upload route makes in the ML models folder, and a local upload's own path."""
    paths = {os.path.join(ML_MODELS_UPLOAD_DIR, f"{file.id}.pkl")}
    if file.storage_provider == "local" and file.storage_path and file.path:
        paths.add(f"{file.storage_path}/{file.path}")
    return paths | {os.path.normpath(p) for p in paths}


@inject
class MLModelsService:
    """Service for ML models business logic."""

    def __init__(
        self,
        repository: MLModelsRepository,
        versions: MLModelVersionsService = None,
        usage: MLModelUsageService = None,
    ):
        self.repository = repository
        # The injector always provides both; only tests that don't cover them leave them out.
        self.versions = versions
        self.usage = usage


    async def create(
        self,
        ml_model: MLModelCreate,
        artifact_contract: Optional[ModelArtifactContract] = None,
        training_metrics: Optional[dict] = None,
        trained_by: Optional[tuple[UUID, str]] = None,
        notices: Optional[list[str]] = None,
        version_origin: Optional[VersionOrigin] = None,
        file_as_candidate: bool = False,
    ) -> MLModel:
        """Create a new ML model, with its v1 as the Active version.

        ``training_metrics`` is for server-side callers (Train Model registration);
        the client schemas do not carry it. Pass a list as ``notices`` to receive
        what the model-file check changed or could not check (not stored).
        ``version_origin`` says where v1 comes from; by default an upload, or an
        edit when the model has no uploaded file. With ``file_as_candidate`` the
        file is v1 as a candidate instead: the model has no Active version, and so
        no file of its own, until v1 is promoted.
        """
        validate_model_inference_params(ml_model.features, ml_model.inference_params)

        # Check if a model with the same name already exists
        existing_model = await self.repository.get_by_name(ml_model.name)
        if existing_model:
            raise AppException(
                error_key=ErrorKey.ML_MODEL_NAME_EXISTS
            )

        # With an uploaded file, validate that file: a caller-supplied pkl_file
        # path must not decide what is read (see _artifact_source).
        check = await validate_model_artifact_registration(
            None if ml_model.pkl_file_id else ml_model.pkl_file,
            ml_model.pkl_file_id,
            ml_model.features,
            ml_model.target_variable,
            artifact_contract=artifact_contract,
        )

        changes = {"pkl_file": None} if ml_model.pkl_file_id else {}
        if check is not None:
            changes["features"] = list(check.features)
        file = {"pkl_file_id": ml_model.pkl_file_id, "pkl_file": changes.get("pkl_file", ml_model.pkl_file)}
        file_as_candidate = file_as_candidate and self.versions is not None and any(file.values())
        if file_as_candidate:
            _ensure_type_matches_file(check, ml_model.model_type)
            changes.update(pkl_file=None, pkl_file_id=None)
        model_to_create = ml_model.model_copy(update=changes) if changes else ml_model
        if self.versions is None:
            db_ml_model = await self.repository.create(
                model_to_create,
                training_metrics=normalize_training_metrics(training_metrics),
                trained_by=trained_by,
            )
        else:
            # The model and its v1 are saved together, or neither is.
            async with self.repository.db.begin_nested():
                db_ml_model = await self.repository.create(
                    model_to_create,
                    training_metrics=normalize_training_metrics(training_metrics),
                    trained_by=trained_by,
                )
                if file_as_candidate:
                    candidate = await self.versions.record_candidate(
                        db_ml_model.id, file, version_origin or VersionOrigin(source="upload", trained_by=trained_by)
                    )
                else:
                    await self.versions.record_version(
                        db_ml_model,
                        version_origin or VersionOrigin(
                            source="upload" if db_ml_model.pkl_file_id else "edit", trained_by=trained_by
                        ),
                    )
        _collect_notices(notices, check)
        if file_as_candidate and notices is not None:
            notices.append(_candidate_notice(candidate))
        return db_ml_model

    async def get_by_id(self, ml_model_id: UUID) -> MLModel:
        """Get ML model by ID."""
        db_ml_model = await self.repository.get_by_id(ml_model_id)
        return db_ml_model

    async def get_by_name(self, name: str) -> Optional[MLModel]:
        """Get ML model by name, or None if no such model exists."""
        return await self.repository.get_by_name(name)

    async def get_all(self):
        """Get all ML models."""
        db_ml_models = await self.repository.get_all()
        return db_ml_models

    async def user_names(self, user_ids) -> dict[UUID, str]:
        """Usernames by user id, for showing who created or changed a model or version."""
        return await self.repository.user_names(list(user_ids))

    async def update(
        self,
        ml_model_id: UUID,
        ml_model_update: MLModelUpdate,
        artifact_contract: Optional[ModelArtifactContract] = None,
        training_metrics: Optional[dict] = None,
        trained_by: Optional[tuple[UUID, str]] = None,
        notices: Optional[list[str]] = None,
        version_origin: Optional[VersionOrigin] = None,
    ) -> MLModel:
        """Update an existing ML model.

        A change to the file, type, inputs, inference settings or scores is kept as
        a new version, which becomes Active; the previous one is retired. Name and
        description changes make no version. ``notices`` and ``version_origin``: as
        in ``create``; by default the version is an upload when the file changed,
        otherwise an edit.

        ``training_metrics`` is for server-side callers (Train Model registration and
        promotion): a dict replaces the stored metrics. ``None`` keeps them, unless
        the model file changes, which leaves the model with empty metrics.
        """
        prepared = await self._prepare_update(
            ml_model_id, ml_model_update, artifact_contract, training_metrics, trained_by, version_origin
        )
        db_ml_model = await self._save(
            ml_model_id, prepared.data, prepared.before, prepared.origin, file_changed=prepared.file_changed
        )
        _collect_notices(notices, prepared.check)
        return db_ml_model

    async def register_candidate(
        self,
        ml_model_id: UUID,
        ml_model_update: MLModelUpdate,
        version_origin: VersionOrigin,
        artifact_contract: Optional[ModelArtifactContract] = None,
        training_metrics: Optional[dict] = None,
        notices: Optional[list[str]] = None,
    ):
        """Keep a training result for an existing model as a new candidate version.

        The same checks as ``update`` run on the result, but the model row and its
        Active version don't change: Inference keeps serving the Active version
        until the candidate is promoted (on the version, or on its pipeline run). Returns
        the new version.
        """
        prepared = await self._prepare_update(
            ml_model_id, ml_model_update, artifact_contract, training_metrics, None, version_origin
        )
        async with self.repository.db.begin_nested():
            version = await self.versions.record_candidate(ml_model_id, prepared.data, prepared.origin or version_origin)
        _collect_notices(notices, prepared.check)
        return version

    async def update_with_candidate(
        self, ml_model_id: UUID, ml_model_update: MLModelUpdate, notices: Optional[list[str]] = None
    ) -> MLModel:
        """Save an edit that brings a new file, keeping the file and its inputs as a
        candidate version. Name and description change at once; Inference keeps
        serving the Active version until the candidate is promoted.

        A model with no Active version serves nothing, so its row shows the inputs
        and settings of this newest file.
        """
        prepared = await self._prepare_update(
            ml_model_id, ml_model_update, None, None, None, VersionOrigin(source="upload")
        )
        model = await self.repository.get_by_id(ml_model_id)
        _ensure_type_matches_file(prepared.check, prepared.data.get("model_type", model.model_type))
        async with self.repository.db.begin_nested():
            candidate = await self.versions.record_candidate(ml_model_id, prepared.data, prepared.origin)
            await self._update_row_beside_candidate(model, prepared.data)
        _collect_notices(notices, prepared.check)
        if notices is not None:
            notices.append(_candidate_notice(candidate))
        return await self.repository.get_by_id(ml_model_id)

    async def _update_row_beside_candidate(self, model: MLModel, data: dict) -> None:
        kept_for_version = {"pkl_file", "pkl_file_id", "training_metrics"}
        if model.active_version_id is not None:
            kept_for_version = set(VERSIONED_FIELDS)
        changes = {field: value for field, value in data.items() if field not in kept_for_version}
        if changes:
            await self.repository.update(model.id, changes)

    async def waiting_upload(self, model: MLModel) -> Optional[MLModelVersion]:
        """The newest uploaded file waiting to be promoted, on a model that serves
        nothing yet; None when the model has an Active version or no such file."""
        if self.versions is None or model.active_version_id is not None or model.pkl_file_id or model.pkl_file:
            return None
        return next(
            (v for v in await self.versions.list_versions(model.id) if v.stage == "candidate" and v.source == "upload"),
            None,
        )

    async def awaits_first_promotion(self, model: MLModel) -> bool:
        """Whether the model serves nothing yet and has a candidate someone can
        promote, so a training run must not go live by itself."""
        if self.versions is None or model.active_version_id is not None or model.pkl_file_id or model.pkl_file:
            return False
        return any(v.stage == "candidate" for v in await self.versions.list_versions(model.id))

    async def with_waiting_file(self, model: MLModel, ml_model_update: MLModelUpdate) -> Optional[MLModelUpdate]:
        """An edit of the inputs or settings of a model whose uploaded file still waits
        to be promoted, with that file added, so the edit becomes a candidate too.
        Saved on the row alone, it would be lost when the older candidate is promoted.
        None when the model has an Active version, no such file, or nothing changed.
        """
        waiting = await self.waiting_upload(model)
        if waiting is None:
            return None
        sent = ml_model_update.model_dump(exclude_unset=True)
        same_type = "model_type" not in sent or (
            _model_type_value(sent["model_type"]) == _model_type_value(waiting.model_type)
        )
        if same_type and all(
            field not in sent or same_json(sent[field] or None, getattr(waiting, field) or None)
            for field in ("features", "target_variable", "inference_params")
        ):
            return None
        return ml_model_update.model_copy(
            update={"pkl_file_id": waiting.pkl_file_id, "pkl_file": None if waiting.pkl_file_id else waiting.pkl_file}
        )

    async def read_upload_details(
        self, file_id: UUID, file_manager: Any, model_id: Optional[UUID] = None
    ) -> MLModelFileDetails:
        """What a just-uploaded .pkl says about its inputs, target and type.

        Only the caller's own recent upload is read; any other id answers "not
        found". A file that is unsafe, broken or doesn't record its input names is
        refused with the reason, as saving a model with it would be. ``model_id`` is
        the model the file is for, whose own names for the same inputs are kept.
        """
        not_found = AppException(error_key=ErrorKey.FILE_NOT_FOUND, status_code=404)
        try:
            file = await file_manager.get_file_by_id(file_id)
        except AppException:
            raise not_found from None
        if not (
            _is_own_recent_upload(file, file_manager, ML_MODEL_UPLOAD_FOLDER, UNUSED_UPLOAD_MAX_AGE)
            and (file.file_extension or "").lower() == "pkl"
        ):
            raise not_found
        contract = await load_model_artifact_contract(None, str(file.id))
        model = await self.repository.get_by_id(model_id) if model_id is not None else None
        details = {"target_variable": contract.target_variable, "model_type": contract.model_type}
        return MLModelFileDetails(
            features=file_feature_names(contract, model.features if model is not None else None),
            unreadable=[name for name, value in details.items() if value is None],
            **details,
        )

    async def _prepare_update(
        self,
        ml_model_id: UUID,
        ml_model_update: MLModelUpdate,
        artifact_contract: Optional[ModelArtifactContract],
        training_metrics: Optional[dict],
        trained_by: Optional[tuple[UUID, str]],
        version_origin: Optional[VersionOrigin],
    ) -> "_PreparedUpdate":
        """Check an update and work out the columns it writes, without saving it."""
        update_data = ml_model_update.model_dump(exclude_unset=True)
        if training_metrics is not None:
            update_data["training_metrics"] = normalize_training_metrics(training_metrics)
        if trained_by is not None:
            update_data["trained_by_workflow_id"], update_data["trained_by_node_id"] = trained_by
        if update_data.get("pkl_file_id") is not None:
            update_data["pkl_file_id"] = str(update_data["pkl_file_id"])
        before = None
        if self.versions is not None and set(VERSIONED_FIELDS).intersection(update_data):
            before = versioned_values(await self.repository.get_by_id(ml_model_id))

        # Cheap checks first: validating the artifact may download and read it.
        if 'name' in update_data:
            same_name = await self.repository.get_by_name(update_data['name'])
            if same_name and same_name.id != ml_model_id:
                raise AppException(
                    error_key=ErrorKey.ML_MODEL_NAME_EXISTS
                )

        # A new pkl_file must be inside the ML models folder. An unchanged one is let through,
        # since the edit form sends back paths stored before this check existed.
        new_pkl_file = update_data.get('pkl_file')
        if new_pkl_file and not is_in_ml_models_dir(new_pkl_file):
            existing_model = await self.repository.get_by_id(ml_model_id)
            if new_pkl_file != existing_model.pkl_file:
                raise AppException(
                    error_key=ErrorKey.INVALID_FILE_PATH
                )
        contract_fields = {"features", "target_variable", "pkl_file", "pkl_file_id"}
        if not (contract_fields.intersection(update_data) or "inference_params" in update_data):
            return _PreparedUpdate(update_data, before, version_origin, file_changed=False)

        existing_model = await self.repository.get_by_id(ml_model_id)

        if "features" in update_data or "inference_params" in update_data:
            feature_names = update_data.get("features", existing_model.features)
            inference_params = update_data.get(
                "inference_params", existing_model.inference_params
            )
            validate_model_inference_params(feature_names, inference_params)

        existing_file_id = (
            str(existing_model.pkl_file_id) if existing_model.pkl_file_id is not None else None
        )
        file_id = update_data.get("pkl_file_id", existing_file_id)
        file_id_changed = "pkl_file_id" in update_data and file_id != existing_file_id
        if file_id_changed and file_id:
            # A caller-supplied path must never override the uploaded file that
            # was validated and will be downloaded for inference.
            update_data["pkl_file"] = None
        elif file_id and not file_id_changed:
            # pkl_file is only a local copy of the uploaded file, which inference
            # records itself. A stale value from the edit form must neither count
            # as a change nor overwrite the recorded copy.
            update_data.pop("pkl_file", None)
        elif file_id_changed and "pkl_file" not in update_data:
            # Any local copy belongs to the previous file.
            update_data["pkl_file"] = None

        contract_changed = (
            file_id_changed
            or any(
                field in update_data and update_data[field] != getattr(existing_model, field)
                for field in ("features", "target_variable")
            )
            or (not file_id and update_data.get("pkl_file", existing_model.pkl_file) != existing_model.pkl_file)
        )
        file_changed = file_id_changed or (
            not file_id
            and update_data.get("pkl_file", existing_model.pkl_file) != existing_model.pkl_file
        )
        if file_changed and "training_metrics" not in update_data:
            # The stored metrics belong to the previous file.
            update_data["training_metrics"] = {}
        check = None
        if contract_changed:
            check = await validate_model_artifact_registration(
                *self._artifact_source(existing_model, update_data, file_id, file_id_changed),
                update_data.get("features", existing_model.features),
                update_data.get("target_variable", existing_model.target_variable),
                artifact_contract=artifact_contract,
            )
            if check is not None:
                update_data["features"] = list(check.features)

        if before is not None and file_id_changed and file_id and not (version_origin and version_origin.file_sha256):
            # Read the new upload for its checksum now, before the save locks the model row.
            file_sha256 = await self.versions.checksum(None, file_id)
            version_origin = replace(
                version_origin or VersionOrigin(source="upload"), file_sha256=file_sha256
            )
        return _PreparedUpdate(update_data, before, version_origin, file_changed=file_changed, check=check)

    async def _save(
        self,
        ml_model_id: UUID,
        update_data: dict,
        before: Optional[dict],
        origin: Optional[VersionOrigin],
        file_changed: bool,
    ) -> MLModel:
        """Save the row and, when its file or inputs changed, its new version:
        both or neither, so a failed version leaves the row as it was."""
        if before is None:
            return await self.repository.update(ml_model_id, update_data)
        async with self.repository.db.begin_nested():
            db_ml_model = await self.repository.update(ml_model_id, update_data)
            await self.versions.record_if_changed(
                ml_model_id,
                before,
                origin or VersionOrigin(source="upload" if file_changed and db_ml_model.pkl_file_id else "edit"),
            )
        return db_ml_model

    @staticmethod
    def _artifact_source(
        existing_model: MLModel, update_data: dict, file_id: Optional[str], file_id_changed: bool
    ) -> tuple[Optional[str], Optional[str]]:
        """Pick the (pkl_file, pkl_file_id) to validate.

        With an uploaded file, only the server-recorded local copy of that same
        file may be read; a caller-supplied path never decides what is read, so
        it cannot be used to probe the filesystem.
        """
        if file_id:
            # A copy of an earlier upload is not the file inference will use.
            local_copy = existing_model.pkl_file
            if file_id_changed or (
                local_copy and is_outdated_download(existing_model.id, file_id, local_copy)
            ):
                local_copy = None
            return local_copy, file_id
        return update_data.get("pkl_file", existing_model.pkl_file), None

    async def ensure_file_not_used(self, file: Any) -> None:
        """Refuse (409) to delete a File Manager file that a live model or model version
        uses, naming them; a retired version keeps its file so it can be rolled back to."""
        users = await self.repository.file_users(file.id, sorted(_upload_paths(file)))
        if users:
            raise AppException(
                status_code=409,
                error_key=ErrorKey.FILE_IN_USE_BY_ML_MODEL,
                error_variables=[", ".join(users)],
            )

    async def discard_unused_upload(self, file_id: UUID, file_manager: Any) -> None:
        """Delete a .pkl upload whose model was never saved (a rejected Create or Update).

        The form uploads the file before it saves the model, so a rejected save would
        otherwise leave the file in File Manager. Only a recent ML model upload made by
        the caller and used by no model is deleted; anything else answers "not found",
        so the endpoint can't be used to remove or probe other files.
        """
        not_found = AppException(error_key=ErrorKey.FILE_NOT_FOUND, status_code=404)
        try:
            file = await file_manager.get_file_by_id(file_id)
        except AppException:
            raise not_found from None
        copy_path = os.path.join(ML_MODELS_UPLOAD_DIR, f"{file.id}.pkl")
        upload_paths = _upload_paths(file)
        discardable = (
            _is_own_recent_upload(file, file_manager, ML_MODEL_UPLOAD_FOLDER, UNUSED_UPLOAD_MAX_AGE)
            and (file.file_extension or "").lower() == "pkl"
            and not await self.repository.is_file_referenced(file.id, sorted(upload_paths))
        )
        if not discardable:
            raise not_found

        await file_manager.delete_file(file.id)
        # The upload route also copies the file into the ML models folder when File
        # Manager stores it elsewhere; remove that copy too.
        if os.path.isfile(copy_path):
            try:
                os.remove(copy_path)
            except OSError as exc:
                logger.warning("Could not remove the model file copy %s: %s", copy_path, type(exc).__name__)

    async def discard_unused_training_upload(self, file_id: UUID, file_manager: Any) -> None:
        """Delete a Train Data Source upload that the dialog no longer uses.

        The dialog uploads a training file as soon as it is picked, so a file that is
        rejected, replaced, removed or cancelled would otherwise stay in File Manager.
        Only a recent training upload (marked as one when it was uploaded) made by the
        caller that no live workflow version or ML model points at is deleted; anything else answers "not found", so the
        endpoint can't be used to remove or probe other files.
        """
        from app.modules.workflow.engine.nodes.ml.training_file_readers import SUPPORTED_TRAINING_FILE_SUFFIXES

        not_found = AppException(error_key=ErrorKey.FILE_NOT_FOUND, status_code=404)
        try:
            file = await file_manager.get_file_by_id(file_id)
        except AppException:
            raise not_found from None
        # Local uploads are also handed to the dialog as csvFilePath, which a node can keep.
        upload_paths = set()
        if file.storage_provider == "local" and file.storage_path and file.path:
            upload_path = f"{file.storage_path}/{file.path}"
            upload_paths |= {upload_path, os.path.normpath(upload_path)}
        discardable = (
            _is_own_recent_upload(file, file_manager, TRAINING_UPLOAD_FOLDER, UNUSED_TRAINING_UPLOAD_MAX_AGE)
            # Other features (knowledge bases, for example) upload into the same folder.
            and is_stored_training_upload(file.file_metadata)
            and f".{(file.file_extension or '').lower()}" in SUPPORTED_TRAINING_FILE_SUFFIXES
            and not await self.repository.is_training_file_referenced(file.id, sorted(upload_paths))
        )
        if not discardable:
            raise not_found

        await file_manager.delete_file(file.id)

    async def record_local_pkl_file(self, ml_model_id: UUID, pkl_file: str) -> MLModel:
        """Record where a downloaded copy of the model's own pkl_file_id is stored.

        The artifact itself is unchanged, so the registry contract is not re-validated.
        """
        return await self.repository.update(ml_model_id, {"pkl_file": pkl_file})

    async def delete(self, ml_model_id: UUID, *, may_read_workflows: bool = True):
        """Soft delete an ML model, then remove the files that only it used.

        A file another live model or version still uses (a shared upload, or another
        model's retired version) is kept, so rolling back to that version still works.
        Refused with a 409 while a workflow in use predicts with the model; the workflows
        are named only to a caller who may read them.
        """
        ml_model = await self.repository.get_by_id(ml_model_id)
        if self.usage is not None:
            await self.usage.ensure_not_in_use(ml_model_id, may_read_workflows=may_read_workflows)
        versions = await self.versions.list_versions(ml_model_id) if self.versions is not None else []
        # Soft delete first: is_file_referenced only counts live models, so the deleted
        # model and its own versions no longer keep their files.
        await self.repository.delete(ml_model_id)
        if self.versions is not None:
            await self.versions.delete_validation_rows(ml_model_id)
        await self._delete_unused_files(ml_model, versions)

    async def _delete_unused_files(self, ml_model: MLModel, versions: list) -> None:
        """Remove the deleted model's files that no other live model or version points
        at: its own file and upload, and those of its earlier versions. Nothing leaves
        disk or storage until the delete commits."""
        file_ids = {str(v.pkl_file_id) for v in versions if v.pkl_file_id}
        if ml_model.pkl_file_id:
            file_ids.add(str(ml_model.pkl_file_id))
        paths = {v.pkl_file for v in versions if v.pkl_file and not v.pkl_file_id}
        # Rows saved before pkl_file was validated may point anywhere, so only files
        # inside the ML models folder are removed.
        if ml_model.pkl_file and not is_in_ml_models_dir(ml_model.pkl_file):
            logger.warning(f"Not deleting pkl file outside the ML models folder: {ml_model.pkl_file}")
        elif ml_model.pkl_file:
            paths.add(ml_model.pkl_file)
        # The row points at the Active version's copy; the file the user registered
        # is removed too, as it was before versions kept copies.
        active = next((v for v in versions if v.id == ml_model.active_version_id), None)
        if active is not None and active.source_pkl_file:
            paths.add(active.source_pkl_file)
        # The model's own version copies live in one folder, removed whole unless another
        # model or version points at a file in it; then only the unused ones go.
        version_dir = os.path.join(versions_module.VERSION_FILES_DIR, str(ml_model.id))
        try:
            if os.path.isdir(version_dir):
                paths |= {os.path.join(version_dir, name) for name in os.listdir(version_dir)}
        except OSError as e:
            # The model is still deleted; its version copies stay, as before versions had a folder.
            logger.error(f"Could not list the version files of model {ml_model.id}: {e}")
        # Uploads first. A used one is kept. An unused one is deleted through File Manager,
        # which removes its stored file after the commit and keeps a stored file another
        # record shares; the copy the upload route made in the ML models folder is then
        # removed with the local files below.
        if file_ids:
            from app.dependencies.injector import injector
            from app.services.file_manager import FileManagerService

            file_manager_service = injector.get(FileManagerService)
            for file_id in sorted(file_ids):
                try:
                    if await self._upload_used(UUID(file_id), file_manager_service):
                        logger.info(f"Keeping pkl file another model or version uses: {file_id}")
                        continue
                    # The record goes with the delete; the stored object only once it commits.
                    await file_manager_service.delete_file(file_id, storage_after_commit=True)
                except Exception as e:
                    logger.error(f"Error deleting pkl file {file_id}: {e}")
                    continue
                paths.add(os.path.join(ML_MODELS_UPLOAD_DIR, f"{file_id}.pkl"))
        unused_paths, kept_in_version_dir = [], False
        for path in sorted(paths):
            try:
                if not is_in_ml_models_dir(path) or not os.path.isfile(path):
                    continue
            except OSError as e:
                logger.error(f"Keeping pkl file that could not be checked: {path}: {e}")
                continue
            if await self._local_file_used(path):
                logger.info(f"Keeping pkl file another model or version uses: {path}")
                kept_in_version_dir |= os.path.dirname(path) == version_dir
                continue
            unused_paths.append(path)
        # Local files go only once the delete commits; a rollback keeps them.
        remove_files_after_commit(
            self.repository.db, None if kept_in_version_dir else ml_model.id, tuple(unused_paths)
        )

    async def _local_file_used(self, path: str) -> bool:
        """A live model or version points at this local file, by path, or by the upload
        id when it is the copy the upload route keeps in the ML models folder; or it is
        a live File Manager record's stored file, which only File Manager removes (a
        model's pkl_file can name one under a name that isn't its id)."""
        if await self.repository.is_file_referenced(None, [path]):
            return True
        if await self.repository.is_live_upload_stored_at(path):
            return True
        name, ext = os.path.splitext(os.path.basename(path))
        if ext == ".pkl" and os.path.realpath(os.path.dirname(path)) == os.path.realpath(ML_MODELS_UPLOAD_DIR):
            try:
                return await self.repository.is_file_referenced(UUID(name))
            except ValueError:
                return False
        return False

    async def _upload_used(self, file_id: UUID, file_manager_service: Any) -> bool:
        """A live model or version points at this upload, by id or by one of the paths a
        model can name it by (the same check File Manager's delete makes)."""
        try:
            file = await file_manager_service.get_file_by_id(file_id)
        except AppException:
            file = None
        upload_paths = sorted(_upload_paths(file)) if file is not None else ()
        return await self.repository.is_file_referenced(file_id, upload_paths)

    async def validate_pkl_file(self, pkl_file_path: str, file: Optional[FileModel] = None) -> dict:
        """Validate the PKL file for an ML model."""
        from app.core.utils.model_validator import get_model_info

        # case when file is provided

        model_info  = get_model_info(pkl_file_path)
        if not model_info["is_valid"]:
            raise AppException(
                error_key=ErrorKey.ML_MODEL_NOT_FOUND
            )

        return model_info
