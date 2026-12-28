"""
ML Model Manager - Singleton pattern for efficient ML model caching

This module provides a singleton manager that loads and caches ML models,
avoiding repeated file I/O and deserialization overhead.
"""

import asyncio
import contextlib
import glob
import hashlib
import logging
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, BinaryIO, Callable, Dict, Optional, Tuple
from uuid import UUID

from injector import inject

from app.core.config.settings import settings
from app.core.project_path import DATA_VOLUME
from app.core.utils.model_validator import resolve_model_path
from app.core.utils.safe_pickle import safe_pickle_load

logger = logging.getLogger(__name__)

# Shared thread pool for blocking I/O operations (pickle loading)
# Using ThreadPoolExecutor with pre-validation to prevent problematic models
# Models are validated in a subprocess before being loaded to detect segfaults
_MODEL_LOAD_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ml_model_loader")

# Directory for storing ML model .pkl files
ML_MODELS_UPLOAD_DIR = str(DATA_VOLUME / "ml_models")


def _load_pickle_sync(pkl_file: str) -> Any:
    """
    Synchronous function to load a pickle file.
    This will be executed in a thread pool to avoid blocking the event loop.

    Deserialization goes through ``safe_pickle_load`` (a restricted unpickler
    with an ML-framework allowlist) rather than the stdlib ``pickle.load``, so
    only classes from known-safe modules are reconstructed. This prevents
    ``__reduce__``-based code execution from a maliciously crafted .pkl file
    at the point of deserialization itself, independent of the pre-load
    opcode scan performed by ``validate_pickle_file_safe``.
    """
    safe_path = resolve_model_path(pkl_file)
    if safe_path is None:
        raise ValueError("Model file is not inside the ML models folder")
    return _load_pickle_stream(lambda: open(safe_path, "rb"), safe_path)


def _load_pickle_open_file_sync(file: BinaryIO, source: str) -> Any:
    """Load a pickle from a file the caller already opened and scanned.

    The load reads the same open file (rewound for each attempt), not a path,
    so the file can't be replaced with another one between the scan and the load.
    The caller keeps ownership of the file and closes it.
    """

    def rewind() -> Any:
        file.seek(0)
        return contextlib.nullcontext(file)

    return _load_pickle_stream(rewind, source)


def _load_pickle_stream(open_stream: Callable[[], Any], source: str) -> Any:
    load_errors = []

    # Method 1: restricted unpickler with default encoding
    try:
        with open_stream() as f:
            model = safe_pickle_load(f)
        logger.info("Loaded model from %s", source)
        return model
    except Exception as e:
        load_errors.append(f"pickle (default) failed: {type(e).__name__}")

    # Method 2: restricted unpickler with latin1 encoding (legacy Python 2 pickles)
    try:
        with open_stream() as f:
            model = safe_pickle_load(f, encoding="latin1")
        logger.info("Loaded model (latin1) from %s", source)
        return model
    except Exception as e:
        load_errors.append(f"pickle (latin1) failed: {type(e).__name__}")

    # If all methods failed, raise error
    error_details = "; ".join(load_errors)
    raise Exception(
        f"Could not load model file. Tried multiple methods: {error_details}. "
        f"Ensure the model was saved with pickle and all dependencies are installed."
    )


class CachedMLModel:
    """Container for a cached ML model with metadata"""

    def __init__(
        self, model: Any, model_id: UUID, updated_at: datetime, pkl_file: str, pkl_file_id: Optional[str] = None
    ):
        self.model = model
        self.model_id = model_id
        self.updated_at = updated_at
        self.pkl_file = pkl_file
        self.pkl_file_id = pkl_file_id
        self.load_time = datetime.now()

    def is_stale(self, current_updated_at: datetime) -> bool:
        """Check if the cached model is stale (model has been updated)"""
        return self.updated_at < current_updated_at

    def holds_file(self, pkl_file: Optional[str], pkl_file_id: Optional[str]) -> bool:
        """Whether the cached model came from the file asked for. A run that read the
        model row just before a promote must not get the newly promoted file: it would
        answer with one version and name another."""
        if self.pkl_file_id or pkl_file_id:
            return str(self.pkl_file_id or "") == str(pkl_file_id or "")
        if not self.pkl_file or not pkl_file:
            return self.pkl_file == pkl_file
        return os.path.realpath(self.pkl_file) == os.path.realpath(pkl_file)


@inject
class MLModelManager:
    """
    Singleton manager for ML model instances.

    This manager:
    1. Loads and caches model instances by model_id
    2. Tracks model update timestamps to detect changes
    3. Reloads only when a model has been updated
    4. Handles multiple loading methods (joblib, pickle)
    5. Keeps at most ML_MODEL_CACHE_MAX_MODELS of them, dropping the least recently used
    """

    _instance: Optional["MLModelManager"] = None

    def __new__(cls) -> "MLModelManager":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def get_instance(cls) -> "MLModelManager":
        """Get the singleton instance"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        """Initialize the manager"""
        if not hasattr(self, "_cached_models"):
            # Least recently used first.
            self._cached_models: Dict[str, CachedMLModel] = {}
            self._loading_locks: Dict[str, Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}
            self._validated_files: Dict[str, Tuple[int, int]] = {}
            logger.info("MLModelManager initialized")

    async def get_model(
        self,
        model_id: UUID,
        pkl_file: Optional[str],
        pkl_file_id: Optional[str],
        updated_at: datetime,
        cache_key: Optional[str] = None,
    ) -> Any:
        """
        Get a cached model or load it if not cached/stale.

        Args:
            model_id: UUID of the ML model
            pkl_file: Path to the pickle file
            updated_at: Last update timestamp from database
            cache_key: Where the loaded model is cached; the model id when not given.
                A node pinned to a version caches it as "<model id>:<version id>",
                apart from the model's Active version.

        Returns:
            Normalized model payload:
                {
                    "model": <loaded model>,
                    "metadata": <dict>
                }
        """
        model_id_str = cache_key or str(model_id)

        # Check if model is cached and not stale
        if model_id_str in self._cached_models:
            cached = self._cached_models[model_id_str]
            if not cached.is_stale(updated_at) and cached.holds_file(pkl_file, pkl_file_id):
                logger.debug(f"Using cached model {model_id_str}")
                self._keep_as_latest(model_id_str, cached)
                return cached.model
            else:
                logger.info(f"Model {model_id_str} is stale, reloading...")

        # Use lock to prevent concurrent loading of the same model
        async with self._loading_lock(model_id_str):
            # Double-check pattern - model might have been loaded while waiting
            if model_id_str in self._cached_models:
                cached = self._cached_models[model_id_str]
                if not cached.is_stale(updated_at) and cached.holds_file(pkl_file, pkl_file_id):
                    self._keep_as_latest(model_id_str, cached)
                    return cached.model

            # if pkl_file_id is provided, download the file from the file manager service
            if not pkl_file and pkl_file_id:
                # download the file to the temporary directory
                pkl_file_path = await download_pkl_file(
                    pkl_file_id, os.path.join(ML_MODELS_UPLOAD_DIR, f"{model_id_str}.pkl")
                )

                # update the pkl_file with the new path
                pkl_file = str(pkl_file_path)

            # Load the model
            logger.info(f"Loading ML model {model_id_str} from {pkl_file} and pkl_file_id: {pkl_file_id}")
            source_file = None if pkl_file_id else await asyncio.to_thread(_source_file, pkl_file)
            loaded = await self._load_model_from_file(pkl_file)
            model_payload = self._normalize_loaded_model(loaded)
            if source_file is not None:
                model_payload["source_file"] = source_file

            # Cache the model
            self._keep_as_latest(
                model_id_str,
                CachedMLModel(
                    model=model_payload,
                    model_id=model_id,
                    updated_at=updated_at,
                    pkl_file=pkl_file,
                    pkl_file_id=pkl_file_id,
                ),
            )

            logger.info(f"Cached ML model {model_id_str}")
            return model_payload

    def _loading_lock(self, key: str) -> asyncio.Lock:
        """The lock for loading one model. An asyncio lock only works in one event loop,
        and each Celery task runs in a new one, so a lock of an earlier loop is replaced."""
        loop = asyncio.get_running_loop()
        lock_loop, lock = self._loading_locks.get(key, (None, None))
        if lock is None or lock_loop is not loop:
            lock = asyncio.Lock()
            self._loading_locks[key] = (loop, lock)
        return lock

    def _keep_as_latest(self, key: str, cached: CachedMLModel) -> None:
        """Keep a model as the most recently used one, and drop the least recently used
        ones past the limit. A prediction that is using a dropped model holds its own
        reference to it, so it still finishes; the memory is freed after that."""
        self._cached_models.pop(key, None)
        self._cached_models[key] = cached
        while len(self._cached_models) > settings.ML_MODEL_CACHE_MAX_MODELS:
            oldest = next(iter(self._cached_models))
            del self._cached_models[oldest]
            logger.info(
                f"Dropped the least recently used model {oldest} from the cache "
                f"(limit: {settings.ML_MODEL_CACHE_MAX_MODELS} models)"
            )

    @staticmethod
    def _normalize_loaded_model(loaded: Any) -> Dict[str, Any]:
        """
        Normalize different PKL formats into a single shape:
            {"model": <model>, "metadata": <dict>}

        Supported:
        - Legacy: raw model object
        - v1: raw model object without "model" and "metadata" keys
        - v2: {"model": <model>, "metadata": {...}, "version": "v2.0"}
        """
        # v1: raw model object without "model" and "metadata" keys
        if isinstance(loaded, dict):
            return {"model": loaded.get("model", {}), "metadata": loaded.get("metadata", {}), "version": loaded.get("version", "v2.0")}

        # Legacy: raw model pickled directly
        return {"model": loaded }

    async def _validate_model_safe(self, pkl_file: str) -> None:
        """
        Pre-validate model file by scanning pickle opcodes for disallowed modules.

        Args:
            pkl_file: Path to the pickle file

        Raises:
            ValueError: If model references disallowed modules
        """
        from app.core.utils.model_validator import validate_pickle_file_safe

        # The exact-allowlist scan is pure Python; keep it off the event loop.
        loop = asyncio.get_running_loop()
        is_valid, error = await loop.run_in_executor(_MODEL_LOAD_EXECUTOR, validate_pickle_file_safe, pkl_file)

        if not is_valid:
            logger.error(f"Model validation failed: {pkl_file} - {error}")
            raise ValueError(
                f"Model validation failed: {error}. Please re-save the model with current library versions."
            )

        logger.debug(f"Model validation passed: {pkl_file}")

    async def _load_model_from_file(self, pkl_file: str) -> Any:
        """
        Load a model from a pickle file asynchronously with validation and timeout protection.

        This method:
        1. Pre-validates the model in a subprocess (detects segfaults safely)
        2. Loads the model in a thread pool (non-blocking)
        3. Applies timeout to prevent indefinite hangs

        Args:
            pkl_file: Path to the pickle file

        Returns:
            Loaded model object

        Raises:
            FileNotFoundError: If file not found
            ValueError: If model validation fails
            TimeoutError: If loading takes longer than timeout
            Exception: If loading fails
        """
        if not os.path.exists(pkl_file):
            raise FileNotFoundError(f"Model file not found: {pkl_file}")

        # Skip the static scan only when this exact file version already passed.
        # A stale reload or retrain rewrites the same path, so key on (mtime, size).
        file_stat = os.stat(pkl_file)
        file_signature = (file_stat.st_mtime_ns, file_stat.st_size)
        if self._validated_files.get(pkl_file) != file_signature:
            # Step 1: Validate model without blocking the event loop
            logger.debug(f"Pre-validating model file: {pkl_file}")
            await self._validate_model_safe(pkl_file)
            self._validated_files[pkl_file] = file_signature

        # Step 2: Load model in thread pool with timeout
        loop = asyncio.get_running_loop()

        try:
            # Set a timeout of 60 seconds for model loading
            # Large models should load within this time; if not, something is wrong
            model = await asyncio.wait_for(
                loop.run_in_executor(_MODEL_LOAD_EXECUTOR, _load_pickle_sync, pkl_file),
                timeout=60.0,  # 60 second timeout
            )
            return model
        except asyncio.TimeoutError:
            logger.error(f"Model loading timed out after 60s: {pkl_file}")
            raise TimeoutError(
                f"Model loading timed out after 60 seconds. The model file may be corrupted or incompatible: {pkl_file}"
            )

    def invalidate_model(self, model_id: UUID) -> None:
        """
        Invalidate (remove) a model from cache.

        Args:
            model_id: UUID of the model to invalidate
        """
        model_id_str = str(model_id)
        # The model's Active version, and any of its versions a node is pinned to.
        keys = [key for key in self._cached_models if key == model_id_str or key.startswith(f"{model_id_str}:")]
        for key in keys:
            cached = self._cached_models.pop(key)
            self._validated_files.pop(cached.pkl_file, None)
            logger.info(f"Invalidated cached model {key}")

    def clear_cache(self) -> None:
        """Clear all cached models"""
        count = len(self._cached_models)
        self._cached_models.clear()
        self._validated_files.clear()
        logger.info(f"Cleared {count} cached models")

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get statistics about the cache and thread pool"""
        # Get thread pool stats
        executor_stats = {
            "executor_type": "ThreadPoolExecutor (with subprocess pre-validation)",
            "max_workers": _MODEL_LOAD_EXECUTOR._max_workers,
            "thread_name_prefix": _MODEL_LOAD_EXECUTOR._thread_name_prefix,
            "active_threads": len(_MODEL_LOAD_EXECUTOR._threads) if hasattr(_MODEL_LOAD_EXECUTOR, "_threads") else 0,
            "pending_tasks": _MODEL_LOAD_EXECUTOR._work_queue.qsize()
            if hasattr(_MODEL_LOAD_EXECUTOR, "_work_queue")
            else 0,
        }

        return {
            "cached_models_count": len(self._cached_models),
            "max_cached_models": settings.ML_MODEL_CACHE_MAX_MODELS,
            "cached_model_ids": list(self._cached_models.keys()),
            "cache_details": [
                {
                    "model_id": str(cached.model_id),
                    "pkl_file": cached.pkl_file,
                    "updated_at": cached.updated_at.isoformat(),
                    "load_time": cached.load_time.isoformat(),
                    "model_type": type(cached.model).__name__,
                }
                for cached in self._cached_models.values()
            ],
            "thread_pool": executor_stats,
        }


# Global instance getter for easy access
def get_ml_model_manager() -> MLModelManager:
    """Get the global ML Model Manager instance"""
    return MLModelManager.get_instance()


async def download_pkl_file(pkl_file_id: UUID, destination_path: str) -> str:
    """
    Download the PKL file from the file manager service.
    """
    from app.dependencies.injector import injector
    from app.services.file_manager import FileManagerService

    file_manager_service = injector.get(FileManagerService)
    file = await file_manager_service.get_file_by_id(pkl_file_id)
    if not file:
        raise FileNotFoundError(f"PKL file not found with ID: {pkl_file_id}")

    # download the file to destination path
    await file_manager_service.download_file_to_path(file.id, destination_path)
    logger.info(f"Downloaded PKL file to: {destination_path}")
    return destination_path


def _downloaded_model_path(model_id: Any, pkl_file_id: Any) -> str:
    file_code = hashlib.sha256(str(pkl_file_id).encode()).hexdigest()[:16]
    return os.path.join(ML_MODELS_UPLOAD_DIR, f"{UUID(str(model_id))}_{file_code}.pkl")


def _remove_stale_partial_downloads(destination_path: str) -> None:
    for partial_path in glob.glob(f"{glob.escape(destination_path)}.*.part"):
        try:
            is_stale = time.time() - os.path.getmtime(partial_path) > 3600
            if is_stale:
                os.remove(partial_path)
        except OSError:
            pass


async def download_model_file(model_id: Any, pkl_file_id: Any) -> str:
    """Download an uploaded model file into the ML models folder once, writing it under a temporary name first."""
    destination_path = _downloaded_model_path(model_id, pkl_file_id)
    if os.path.isfile(destination_path):
        return destination_path

    _remove_stale_partial_downloads(destination_path)
    temporary_path = f"{destination_path}.{uuid.uuid4().hex}.part"
    try:
        await download_pkl_file(pkl_file_id, temporary_path)
        os.replace(temporary_path, destination_path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)
    return destination_path


def is_outdated_download(model_id: Any, pkl_file_id: Any, path: str) -> bool:
    """True when the path is one of our downloaded copies, but not the copy of the currently uploaded file."""
    if not pkl_file_id:
        return False
    model_uuid = str(UUID(str(model_id)))
    file_name = os.path.basename(path)
    # Copies are named "<model id>_<file code>.pkl" now and "<name>_<model id>.pkl" by older releases
    is_download_copy = file_name.startswith(f"{model_uuid}_") or file_name.endswith(f"_{model_uuid}.pkl")
    if not is_download_copy:
        return False
    return os.path.realpath(path) != os.path.realpath(_downloaded_model_path(model_id, pkl_file_id))


async def local_model_file(ml_model: Any, ml_service: Any) -> Optional[str]:
    """Return the model file inside the ML models folder, downloading the uploaded file first when needed."""
    local_path = resolve_model_path(ml_model.pkl_file)
    has_current_copy = (
        local_path is not None
        and os.path.isfile(local_path)
        and not is_outdated_download(ml_model.id, ml_model.pkl_file_id, local_path)
    )
    if has_current_copy:
        return local_path
    if not ml_model.pkl_file_id:
        return None

    pkl_file_path = await download_model_file(ml_model.id, ml_model.pkl_file_id)
    # Save the new path so the next load finds the file without a download
    if ml_model.pkl_file != pkl_file_path:
        await ml_service.record_local_pkl_file(ml_model.id, str(pkl_file_path))
    ml_model.pkl_file = str(pkl_file_path)
    return pkl_file_path


async def local_version_file(model_id: Any, version: Any) -> Optional[str]:
    """Return a version's model file inside the ML models folder, downloading an uploaded file first.

    For a node pinned to a version. Unlike ``local_model_file`` nothing is saved on
    the model: its row describes the Active version, not this one.
    """
    if version.pkl_file_id:
        return await download_model_file(model_id, version.pkl_file_id)
    local_path = resolve_model_path(version.pkl_file)
    if local_path is not None and os.path.isfile(local_path):
        return local_path
    return None


_FILE_DIGESTS: Dict[Tuple[str, int, int], str] = {}


def file_changed_at(path: str) -> datetime:
    """When a model file was last written, for a cached copy to go stale when a
    file used in place is replaced."""
    return datetime.fromtimestamp(os.stat(path).st_mtime, tz=timezone.utc)


def _source_file(path: str) -> Optional[Dict[str, Any]]:
    """What a local model file was when it was loaded. It can be replaced under the same
    name while the loaded copy stays cached, so the file on disk doesn't say what answers."""
    try:
        return {"sha256": file_digest(path), "changed_at": file_changed_at(path)}
    except OSError:
        return None


def file_digest(path: str) -> str:
    """SHA-256 of a model file, read once per (path, mtime, size): a pinned
    version's file used in place is checked on every run, so it isn't read every time."""
    stat = os.stat(path)
    key = (os.path.realpath(path), stat.st_mtime_ns, stat.st_size)
    if key not in _FILE_DIGESTS:
        digest = hashlib.sha256()
        with open(path, "rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
        _FILE_DIGESTS[key] = digest.hexdigest()
    return _FILE_DIGESTS[key]
