import asyncio
import hashlib
import logging
import os
import stat
import tempfile
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional, Sequence
from uuid import UUID

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.ml_model_feature_contract import (
    _lightgbm_feature_name,
    _match_registered_feature_names,
    _model_feature_count,
    _normalize_estimator_feature_names,
    _resolve_artifact_metadata,
    _resolve_estimator_feature_names,
)
from app.services.ml_model_manager import (
    _MODEL_LOAD_EXECUTOR,
    MLModelManager,
    _load_pickle_open_file_sync,
    _load_pickle_sync,
)

logger = logging.getLogger(__name__)

# Same limit the upload endpoint enforces for .pkl files.
MAX_ARTIFACT_BYTES = 500 * 1024 * 1024
# Download + read must finish within the frontend's 120s request timeout.
ARTIFACT_DOWNLOAD_TIMEOUT_SECONDS = 45.0
ARTIFACT_READ_TIMEOUT_SECONDS = 60.0
# Keep error details under the API's 450-character detail limit.
_MAX_DETAIL_LENGTH = 440
_MAX_NAMES_IN_ERROR = 3
_MAX_NAME_LENGTH = 40
# One message for every read failure: pkl_file is caller-supplied, so distinct
# messages (missing, not a file, too large, parse error) would let a caller
# probe the server filesystem. The reason is logged instead.
_UNREADABLE_DETAIL = (
    "The model file could not be read or validated. Upload a supported .pkl file "
    "(500MB max) and try again."
)


@dataclass(frozen=True)
class ModelArtifactContract:
    """What a model artifact declares about its inputs and target.

    ``target_variable`` is None for raw models, which do not record a target.
    ``feature_order_source`` distinguishes caller-facing artifact metadata
    from names recorded directly by a fitted estimator.
    """

    features: Optional[tuple[str, ...]]
    target_variable: Optional[str]
    feature_count: int
    module_root: str = ""
    feature_order_source: str = "artifact_metadata"
    # The registry's model type (a ModelType value), None when the file doesn't tell.
    model_type: Optional[str] = None


# Estimator class to registry model type. Only classes the restricted loader accepts;
# one that fits no single type (SGDClassifier, say) is left out.
_MODEL_TYPE_BY_CLASS = {
    "XGBClassifier": "xgboost",
    "XGBRegressor": "xgboost",
    "LGBMClassifier": "lightgbm",
    "LGBMRegressor": "lightgbm",
    "CatBoostClassifier": "catboost",
    "CatBoostRegressor": "catboost",
    "RandomForestClassifier": "random_forest",
    "RandomForestRegressor": "random_forest",
    "ExtraTreesClassifier": "extra_trees",
    "ExtraTreesRegressor": "extra_trees",
    "GradientBoostingClassifier": "gradient_boosting",
    "GradientBoostingRegressor": "gradient_boosting",
    "HistGradientBoostingClassifier": "gradient_boosting",
    "HistGradientBoostingRegressor": "gradient_boosting",
    "DecisionTreeClassifier": "decision_tree",
    "DecisionTreeRegressor": "decision_tree",
    "LinearRegression": "linear_regression",
    "Ridge": "ridge_regression",
    "Lasso": "lasso_regression",
    "ElasticNet": "elastic_net",
    "LogisticRegression": "logistic_regression",
    "SVC": "svm",
    "SVR": "svm",
    "KNeighborsClassifier": "knn",
    "KNeighborsRegressor": "knn",
    "MLPClassifier": "neural_network",
    "MLPRegressor": "neural_network",
}
_MODEL_TYPES = frozenset(_MODEL_TYPE_BY_CLASS.values())
# How deep a Pipeline, a search or a target transform may wrap the model.
_MAX_WRAPPERS = 5


def _estimator_model_type(model: Any) -> Optional[str]:
    """The registry type of a fitted model, looking inside a Pipeline (its last step),
    a grid search (its best model) and a target transform."""
    for _ in range(_MAX_WRAPPERS):
        module_root = type(model).__module__.split(".", 1)[0]
        name = type(model).__name__
        if module_root == "lightgbm" and name == "Booster":
            return "lightgbm"
        if module_root in ("sklearn", "xgboost", "lightgbm", "catboost") and name in _MODEL_TYPE_BY_CLASS:
            return _MODEL_TYPE_BY_CLASS[name]
        steps = getattr(model, "steps", None)
        if name == "Pipeline" and isinstance(steps, list) and steps:
            last = steps[-1]
            model = last[1] if isinstance(last, (list, tuple)) and len(last) == 2 else None
        elif name == "GridSearchCV":
            model = getattr(model, "best_estimator_", None)
        elif name == "TransformedTargetRegressor":
            model = getattr(model, "regressor_", None)
        else:
            return None
    return None


def _artifact_error(detail: str) -> AppException:
    if len(detail) > _MAX_DETAIL_LENGTH:
        detail = detail[: _MAX_DETAIL_LENGTH - 1] + "…"
    return AppException(error_key=ErrorKey.ML_MODEL_ARTIFACT_INVALID, error_detail=detail)


def _unreadable(reason: str) -> AppException:
    logger.warning("Model artifact rejected during registration: %s", reason)
    return _artifact_error(_UNREADABLE_DETAIL)


def _unavailable(reason: str) -> AppException:
    # Storage, database or capacity problems are retryable server errors, not bad input.
    logger.error("Model artifact could not be checked during registration: %s", reason)
    return AppException(error_key=ErrorKey.INTERNAL_ERROR, status_code=503)


def _extract_metadata_contract(metadata: Any) -> ModelArtifactContract:
    if not isinstance(metadata, dict) or "feature_columns" not in metadata:
        raise _artifact_error(
            "The model file does not contain feature metadata. "
            "Retrain or export the model with the current GenAssist training pipeline."
        )

    feature_columns = _normalize_estimator_feature_names(
        metadata["feature_columns"],
        None,
    )
    if feature_columns is None:
        raise _artifact_error(
            "The model file has invalid feature_columns metadata. "
            "It must be a non-empty ordered list of unique feature names."
        )

    target_column = metadata.get("target_column")
    if target_column is not None and (not isinstance(target_column, str) or not target_column.strip()):
        raise _artifact_error(
            "The model file has invalid target_column metadata. It must name the model's prediction target."
        )

    return ModelArtifactContract(
        features=tuple(feature_columns),
        target_variable=target_column,
        feature_count=len(feature_columns),
    )


def _extract_raw_model_contract(model: Any) -> ModelArtifactContract:
    module_root = type(model).__module__.split(".", 1)[0]
    feature_count = _model_feature_count(model)
    recorded_names = _resolve_estimator_feature_names(
        model,
        module_root,
        feature_count,
    )
    if recorded_names is not None:
        return ModelArtifactContract(
            features=tuple(recorded_names),
            target_variable=None,
            feature_count=len(recorded_names),
            module_root=module_root,
            feature_order_source="estimator",
        )

    raise _artifact_error(
        "The model file does not record a safe, unambiguous feature-name order, so inference "
        "cannot use it. Fit the model on a DataFrame with named columns, or retrain it with "
        "the GenAssist training pipeline."
    )


def extract_model_artifact_contract(artifact: Any) -> ModelArtifactContract:
    """Read the same feature contract that inference will enforce."""
    normalized = MLModelManager._normalize_loaded_model(artifact)
    metadata = _resolve_artifact_metadata(
        normalized,
        error_key=ErrorKey.ML_MODEL_ARTIFACT_INVALID,
    )
    contract = (
        _extract_metadata_contract(metadata) if metadata else _extract_raw_model_contract(normalized["model"])
    )
    saved_type = metadata.get("model_type") if metadata else None
    known = isinstance(saved_type, str) and saved_type in _MODEL_TYPES
    model_type = saved_type if known else _estimator_model_type(normalized["model"])
    return replace(contract, model_type=model_type)


# Module-level so tests can fake the size of the open file without patching os.
_fstat = os.fstat


def _check_artifact_file(pkl_file: str) -> None:
    try:
        file_stat = os.stat(pkl_file)
    except OSError as exc:
        raise _unreadable(f"stat failed ({type(exc).__name__})") from exc
    _check_artifact_stat(file_stat)


def _check_artifact_stat(file_stat: os.stat_result) -> None:
    if not stat.S_ISREG(file_stat.st_mode):
        raise _unreadable("not a regular file")
    if file_stat.st_size > MAX_ARTIFACT_BYTES:
        raise _unreadable(f"{file_stat.st_size} bytes exceeds the limit")


def _read_artifact_sync(pkl_file: str) -> Any:
    """Read a registered file, which must be inside the ML models folder."""
    from app.core.utils.model_validator import validate_pickle_file_safe

    _check_artifact_file(pkl_file)

    is_valid, error = validate_pickle_file_safe(pkl_file)
    if not is_valid:
        raise _unreadable(f"safety check failed: {error}")

    try:
        return _load_pickle_sync(pkl_file)
    except Exception as exc:
        raise _unreadable(f"load failed ({type(exc).__name__})") from exc


def _read_downloaded_artifact_sync(temporary_path: str, pkl_file_id: str) -> Any:
    """Read a copy this module downloaded to its own private temporary folder.

    The copy is outside the ML models folder, so the file-based safety check
    would refuse it. The file is opened once: its bytes are scanned in memory,
    released, and the load then reads the same open file, so replacing the file
    (rename) between the scan and the load has no effect. An in-place write to
    the same file could still change what is loaded; the folder is private to
    the backend's OS user (mode 0700), and the restricted unpickler still
    applies to the load.
    """
    from app.core.utils.model_validator import validate_pickle_bytes_safe

    source = f"uploaded file {pkl_file_id}"
    try:
        file = open(temporary_path, "rb")
    except OSError as exc:
        raise _unreadable(f"open failed ({type(exc).__name__})") from exc

    with file:
        file_stat = _fstat(file.fileno())
        _check_artifact_stat(file_stat)
        try:
            # One byte past the recorded size (already within the limit), so the
            # buffer matches the file and a file that grew is caught.
            data = file.read(file_stat.st_size + 1)
        except OSError as exc:
            raise _unreadable(f"read failed ({type(exc).__name__})") from exc
        if len(data) != file_stat.st_size:
            raise _unreadable("file changed size while being read")

        is_valid, error = validate_pickle_bytes_safe(data, source)
        # Release the buffer before unpickling so a large upload is not held twice.
        del data
        if not is_valid:
            raise _unreadable(f"safety check failed: {error}")

        try:
            return _load_pickle_open_file_sync(file, source)
        except Exception as exc:
            raise _unreadable(f"load failed ({type(exc).__name__})") from exc


async def _run_on_model_loader(reader: Callable[..., Any], *args: Any) -> Any:
    # On the model-loader pool, not the event loop or the shared default
    # executor, and outside the model manager cache.
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(_MODEL_LOAD_EXECUTOR, reader, *args),
            timeout=ARTIFACT_READ_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        raise _unavailable(f"read timed out after {ARTIFACT_READ_TIMEOUT_SECONDS}s") from exc


async def _read_artifact(pkl_file: str) -> Any:
    """Read a caller-supplied path; it must be inside the ML models folder."""
    return await _run_on_model_loader(_read_artifact_sync, pkl_file)


async def _read_downloaded_artifact(temporary_path: str, pkl_file_id: str) -> Any:
    """Read the private temporary copy made by load_model_artifact_contract."""
    return await _run_on_model_loader(_read_downloaded_artifact_sync, temporary_path, pkl_file_id)


def _file_manager() -> Any:
    from app.dependencies.injector import injector
    from app.services.file_manager import FileManagerService

    return injector.get(FileManagerService)


async def _download_artifact(pkl_file_id: str, destination_path: str) -> None:
    try:
        file_uuid = UUID(str(pkl_file_id))
    except ValueError as exc:
        raise _unreadable("pkl_file_id is not a UUID") from exc

    file_manager = _file_manager()
    try:
        file = await file_manager.get_file_by_id(file_uuid)
    except AppException as exc:
        if exc.error_key is ErrorKey.DATASOURCE_NOT_FOUND:
            raise _unreadable("file record not found") from exc
        raise _unavailable(f"file record lookup failed ({exc.error_key})") from exc
    except Exception as exc:
        raise _unavailable(f"file record lookup failed ({type(exc).__name__})") from exc
    if not file:
        raise _unreadable("file record not found")
    # Check the recorded size before pulling the bytes from storage.
    if file.size is not None and file.size > MAX_ARTIFACT_BYTES:
        raise _unreadable(f"{file.size} bytes exceeds the limit")
    try:
        await asyncio.wait_for(
            file_manager.download_file_to_path(file.id, destination_path),
            timeout=ARTIFACT_DOWNLOAD_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        raise _unavailable(f"download timed out after {ARTIFACT_DOWNLOAD_TIMEOUT_SECONDS}s") from exc
    except Exception as exc:
        raise _unavailable(f"download failed ({type(exc).__name__})") from exc


async def load_model_artifact_contract(
    pkl_file: Optional[str],
    pkl_file_id: Optional[str],
) -> Optional[ModelArtifactContract]:
    """Read the contract of the artifact a registry entry points to, if any."""
    from app.core.utils.model_validator import resolve_model_path

    # Only a file inside the ML models folder is read in place; nothing outside it
    # is touched. A stored path outside it (older registrations) or a missing copy
    # falls back to the uploaded file when there is one.
    local_path = resolve_model_path(pkl_file)
    if local_path and os.path.isfile(local_path):
        return extract_model_artifact_contract(await _read_artifact(local_path))

    if pkl_file_id:
        # The unchecked copy stays in the system temp folder, out of the ML models
        # folder that registrations may point to.
        with tempfile.TemporaryDirectory(prefix="ml-model-contract-") as temporary_directory:
            temporary_path = os.path.join(temporary_directory, "model.pkl")
            await _download_artifact(pkl_file_id, temporary_path)
            return extract_model_artifact_contract(
                await _read_downloaded_artifact(temporary_path, str(pkl_file_id))
            )

    if pkl_file:
        raise _unreadable("local pkl_file missing and no pkl_file_id")
    return None


def _short(name: str) -> str:
    # Truncate after repr(): escaping can make a name several times longer.
    shown = repr(name)
    return shown if len(shown) <= _MAX_NAME_LENGTH else shown[: _MAX_NAME_LENGTH - 1] + "…"


def _name_list(names: Sequence[str]) -> str:
    shown = ", ".join(_short(name) for name in names[:_MAX_NAMES_IN_ERROR])
    hidden = len(names) - _MAX_NAMES_IN_ERROR
    return f"{shown} (+{hidden} more)" if hidden > 0 else shown


@dataclass(frozen=True)
class RegistryContractCheck:
    """What a passing registry check settled.

    ``features`` is the registered feature list in the order the model file
    records, which is what gets saved. ``notices`` are for the person saving.
    """

    features: tuple[str, ...]
    notices: tuple[str, ...] = ()
    # The type the file is, None when it doesn't tell.
    model_type: Optional[str] = None


def _full_order_notice(order: Sequence[str]) -> str:
    # The whole order, so the person can see where each feature moved; only a very
    # long list is cut, at the API's detail limit.
    notice = "Features were saved in the order the model was trained on: " + ", ".join(
        repr(name) for name in order
    ) + "."
    if len(notice) > _MAX_DETAIL_LENGTH:
        notice = notice[: _MAX_DETAIL_LENGTH - 1] + "…"
    return notice


def file_feature_names(contract: ModelArtifactContract, registered: Optional[Sequence[str]] = None) -> list[str]:
    """The file's inputs in its order. Inputs the model is registered with keep their
    registered names: LightGBM writes "lag 24" as "lag_24", and workflows send "lag 24"."""
    names = list(contract.features or [])
    if names and registered and contract.feature_order_source == "estimator":
        # Name by name, so an input added or dropped doesn't rename the others.
        written = {_lightgbm_feature_name(name): name for name in registered}
        if contract.module_root == "lightgbm":
            return [name if name in registered else written.get(name, name) for name in names]
    return names


def validate_registry_contract(
    contract: ModelArtifactContract,
    feature_names: Optional[Sequence[str]],
    target_variable: Optional[str],
) -> RegistryContractCheck:
    """Require registry fields to name the same inputs accepted by inference.

    Features in another order than the file's are accepted (inference maps
    them by name) and returned in the file's order, with a notice.
    """
    registered = list(feature_names or [])
    problems = []
    file_order: Optional[list[str]] = None

    if contract.target_variable is not None and target_variable != contract.target_variable:
        problems.append(
            f"Target must be {_short(contract.target_variable)}, not {_short(target_variable or '')}."
        )

    duplicates = sorted({name for name in registered if registered.count(name) > 1})
    if duplicates:
        problems.append(f"Duplicate features: {_name_list(duplicates)}.")

    expected = list(contract.features or [])
    if expected:
        if contract.feature_order_source == "estimator":
            # The registered names in the file's order (LightGBM names stay as registered).
            file_order = _match_registered_feature_names(
                expected,
                registered,
                contract.module_root,
            )
        else:
            normalized_registered = _normalize_estimator_feature_names(
                registered,
                len(expected),
            )
            if normalized_registered is not None and set(normalized_registered) == set(expected):
                file_order = expected

        if file_order is None:
            missing = [name for name in expected if name not in registered]
            extra = [name for name in registered if name not in expected]
            if missing:
                problems.append(f"Missing features: {_name_list(missing)}.")
            if extra:
                problems.append(f"Features not in the model: {_name_list(extra)}.")
            if not missing and not extra:
                problems.append("Registered feature names are invalid or ambiguous.")
    else:
        problems.append("The model does not record a safe feature-name order and cannot be registered for inference.")

    if problems:
        raise _artifact_error("Registry fields do not match the model file. " + " ".join(problems))

    notices = []
    if file_order != registered:
        notices.append(_full_order_notice(file_order))
    if contract.target_variable is None:
        target = f"{_short(target_variable)} " if target_variable else ""
        notices.append(
            f"The model file does not record its target, so the target {target}could not be checked against it."
        )
    return RegistryContractCheck(
        features=tuple(file_order), notices=tuple(notices), model_type=contract.model_type
    )


def sha256_of_file(path: str) -> str:
    """SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def artifact_sha256(pkl_file: Optional[str], pkl_file_id: Optional[str]) -> Optional[str]:
    """SHA-256 of the file a model version points to.

    An uploaded file (pkl_file_id) is read from storage, never from a local path
    a caller could have set. A local path is read only inside the ML models folder.
    None when there is no file to read.
    """
    from app.core.utils.model_validator import resolve_model_path

    if pkl_file_id:
        with tempfile.TemporaryDirectory(prefix="ml-model-checksum-") as temporary_directory:
            temporary_path = os.path.join(temporary_directory, "model.pkl")
            await _download_artifact(pkl_file_id, temporary_path)
            return await asyncio.to_thread(sha256_of_file, temporary_path)
    local_path = resolve_model_path(pkl_file)
    if local_path and os.path.isfile(local_path):
        return await asyncio.to_thread(sha256_of_file, local_path)
    return None


async def validate_model_artifact_registration(
    pkl_file: Optional[str],
    pkl_file_id: Optional[str],
    feature_names: Optional[Sequence[str]],
    target_variable: Optional[str],
    artifact_contract: Optional[ModelArtifactContract] = None,
) -> Optional[RegistryContractCheck]:
    """Validate registry fields against the attached artifact.

    Pass ``artifact_contract`` when the caller already knows what the artifact
    declares (e.g. the Train Model node that just wrote it) to skip reading it.
    Returns None when there is no artifact to check.
    """
    contract = artifact_contract or await load_model_artifact_contract(pkl_file, pkl_file_id)
    if contract is None:
        return None
    return validate_registry_contract(contract, feature_names, target_variable)
