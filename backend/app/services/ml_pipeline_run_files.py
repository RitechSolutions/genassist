"""
The files a pipeline run produced (GEN-88, scope item 1.7).

A run executes its workflow under the thread id ``pipeline_run_<run id>``, and
every node saves under that id: Train Model writes the model to
``ml_models/pipeline_run_<run id>/`` and the data nodes write their CSV files
to ``train/pipeline_run_<run id>/``. The run files list used to scan
``train/<run id>/``, which nothing writes to, so it was always empty.

These are the folders scanned now, both when a run finishes and, for a run
from before the fix, when its files are asked for and it has none recorded.

A folder is a run's only because of its name, so that name is reserved: no
other workflow execution may use the thread id pipeline_run_<uuid> (see
check_thread_id), and a thread id can't climb out of its folder with "..".
The old train/<run id> folder is not scanned: any user's thread id can be a
UUID, and nothing of a run's was ever written there.
"""

import asyncio
import logging
import os
import posixpath
import re
from collections import Counter
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from app.core.project_path import DATA_VOLUME
from app.db.models.ml_model_pipeline import ArtifactType

logger = logging.getLogger(__name__)

RUN_THREAD_PREFIX = "pipeline_run_"


def run_thread_id(run_id: UUID) -> str:
    """The thread id a pipeline run's workflow executes under."""
    return f"{RUN_THREAD_PREFIX}{run_id}"


_RESERVED_THREAD = re.compile(
    rf"^{RUN_THREAD_PREFIX}[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$",
    re.IGNORECASE,  # a case-insensitive disk finds the run's folder either way
)
# The thread id of the pipeline run executing in this context, set by the
# pipeline task, so the run's nested executions (a Tool Builder node, a
# Workflow Executor) may use it too.
_ACTIVE_RUN_THREAD: ContextVar[Optional[str]] = ContextVar("active_pipeline_run_thread", default=None)
# The most files one run records (model first, then by name).
MAX_RUN_FILES = 500
_MAX_NAME = 500
_MAX_PATH = 1000


class ReservedThreadIdError(ValueError):
    """A thread id that would write into a pipeline run's folders."""


def allow_run_thread(run_id: UUID) -> Token:
    """Let this context (the pipeline task and every execution nested in it)
    use the run's thread id. Reset with the returned token when done."""
    return _ACTIVE_RUN_THREAD.set(run_thread_id(run_id))


def reset_run_thread(token: Token) -> None:
    _ACTIVE_RUN_THREAD.reset(token)


def check_thread_id(thread_id: Any, pipeline_run_id: Optional[UUID] = None) -> None:
    """Refuse a thread id that would put files in a pipeline run's folders.

    Nodes save under DATA_VOLUME/<ml_models|train>/<thread id>, so the check
    is on the folder the id leads to, not its text: an absolute id, or one
    with a ".." part, could lead anywhere and is refused; otherwise the id
    is normalized ("./x" is "x") and, when its first folder is a run's
    (pipeline_run_<uuid>, any case), it must be exactly that run's thread id
    and that run must be the one executing (pipeline_run_id, or the run that
    set allow_run_thread for this context). Child runs
    (pipeline_run_<uuid>:sub:...) get folders of their own and pass.
    """
    if thread_id is None:
        return
    text = str(thread_id)
    unified = text.replace("\\", "/")
    # A drive (C:/ or C:\) only on Windows: on Linux "a:123" is a plain name.
    if unified.startswith("/") or (os.name == "nt" and re.match(r"^[A-Za-z]:/", unified)):
        raise ReservedThreadIdError("A thread id can't be an absolute path.")
    if ".." in unified.split("/"):
        raise ReservedThreadIdError("A thread id can't contain '..'.")
    # POSIX rules whatever the host ("./x" is "x"); a trailing dot or space,
    # which Windows drops from a folder name, doesn't hide a run's folder.
    normalized = posixpath.normpath(unified) if unified else unified
    first = normalized.split("/")[0].rstrip(". ")
    if not _RESERVED_THREAD.match(first):
        return
    allowed = {_ACTIVE_RUN_THREAD.get()}
    if pipeline_run_id is not None:
        allowed.add(run_thread_id(pipeline_run_id))
    if normalized.rstrip(". ").lower() not in {a.lower() for a in allowed if a} or normalized != normalized.rstrip(". "):
        raise ReservedThreadIdError(
            f"Thread ids starting with '{RUN_THREAD_PREFIX}' followed by a run id are reserved for "
            "pipeline runs."
        )


def is_run_folder_name(name: Any) -> bool:
    """Whether a folder name is a pipeline run's (pipeline_run_<uuid>, any
    case; a trailing dot or space, which Windows drops, doesn't hide it)."""
    return bool(_RESERVED_THREAD.match(str(name or "").rstrip(". ")))


def has_run_folder(path: Any) -> bool:
    """Whether any folder of a storage path is named like a pipeline run's
    (GEN-88). Only a run puts files in such a folder: on the data volume
    (ml_models/, train/) and in its stored copies (ml_training/), so a
    File Manager upload there would be listed or restored as the run's."""
    return any(is_run_folder_name(part) for part in re.split(r"[\\/]+", str(path or "")))


def is_other_runs_folder(relative_path: Any, thread_id: Any) -> bool:
    """Whether a path inside train/ is in a run's folder that isn't the
    caller's own thread nor the run executing now."""
    first = str(relative_path or "").replace("\\", "/").split("/")[0].rstrip(". ")
    if not is_run_folder_name(first):
        return False
    own = {str(thread_id or "").split("/")[0].rstrip(". ").lower(), str(_ACTIVE_RUN_THREAD.get() or "").lower()}
    return first.lower() not in own


def run_output_dirs(run_id: UUID) -> List[Tuple[str, Path]]:
    """(label, folder) of every folder a run's files can be in."""
    thread_id = run_thread_id(run_id)
    return [
        ("model", DATA_VOLUME / "ml_models" / thread_id),
        ("data", DATA_VOLUME / "train" / thread_id),
    ]


def real_run_dirs(run_id: UUID) -> List[Tuple[str, str]]:
    """(label, real folder) of the run's folders that are what their name says:
    a real directory (not a link) directly inside ml_models or train. Those
    two may themselves be mounted links (a volume); only the run folder and
    what is below it must not lead elsewhere."""
    found = []
    for label, folder in run_output_dirs(run_id):
        if os.path.islink(str(folder)):
            continue
        real = os.path.realpath(str(folder))
        expected = os.path.join(os.path.realpath(str(folder.parent)), folder.name)
        if os.path.isdir(real) and real == expected:
            found.append((label, real))
    return found


def is_reserved_run_path(path: Any) -> bool:
    """Whether a path is in a pipeline run's folder (DATA_VOLUME/ml_models or
    train /pipeline_run_<uuid>) other than the run executing now - somewhere
    nothing else may write (a File Manager upload, for one)."""
    real = os.path.realpath(str(path))
    for root in ("ml_models", "train"):
        try:
            relative = os.path.relpath(real, os.path.realpath(str(DATA_VOLUME / root)))
        except ValueError:
            continue
        if relative.startswith(".."):
            continue
        try:
            check_thread_id(relative.split(os.sep)[0])
        except ReservedThreadIdError:
            return True
    return False


def is_run_file(path: str, run_id: UUID) -> bool:
    """Whether a path is a regular file inside one of the run's real folders."""
    real = os.path.realpath(path)
    return os.path.isfile(real) and any(
        real.startswith(folder + os.sep) for _label, folder in real_run_dirs(run_id)
    )


def _skipped(name: str) -> bool:
    """Temporary or hidden files (a half-finished download), and names a
    download would refuse."""
    base = os.path.basename(name)
    return (
        base.startswith(".")
        or base.endswith((".part", ".tmp"))
        or ".." in name
        or len(name) > _MAX_NAME
    )


def detect_artifact_type(file_path: str) -> ArtifactType:
    """Detect artifact type based on file extension."""
    ext = Path(file_path).suffix.lower()

    # The data files a run writes (CSV, and the dtypes JSON beside each) are
    # data; another JSON is metrics. (.csv used to be caught as metrics first,
    # so nothing was ever data.)
    if ext in [".pkl", ".joblib", ".h5", ".onnx"]:
        return ArtifactType.MODEL_FILE
    if ext in [".csv", ".parquet"] or file_path.endswith(".dtypes.json"):
        return ArtifactType.DATA
    if ext == ".json":
        return ArtifactType.METRICS
    if ext in [".log", ".txt"]:
        return ArtifactType.LOGS
    return ArtifactType.OTHER


def scan_for_artifacts(output_dir: str, run_id: UUID) -> List[Dict[str, Any]]:
    """
    Scan one folder for a run's files.

    Returns list of dicts with keys: artifact_path, artifact_name, artifact_type, file_size
    """
    artifacts: List[Dict[str, Any]] = []
    if not os.path.isdir(output_dir):
        return artifacts
    root_dir = os.path.realpath(output_dir)
    for root, _dirs, files in os.walk(output_dir):
        for file in files:
            if len(artifacts) > MAX_RUN_FILES:
                return artifacts  # more than a run records; the rest isn't looked at
            file_path = os.path.join(root, file)
            try:
                # Only regular files inside the run's folder: a link that
                # points elsewhere is not one of the run's files.
                real = os.path.realpath(file_path)
                if os.path.islink(file_path) or not real.startswith(root_dir + os.sep) or not os.path.isfile(real):
                    continue
                name = os.path.relpath(file_path, output_dir)
                if _skipped(name) or len(file_path) > _MAX_PATH:
                    continue
                artifacts.append(
                    {
                        "artifact_path": file_path,
                        "artifact_name": name,
                        "artifact_type": detect_artifact_type(file_path),
                        "file_size": os.path.getsize(file_path),
                    }
                )
            except OSError as e:
                logger.error(f"Error processing artifact {file_path}: {str(e)}")
    return artifacts


def scan_run_files(run_id: UUID) -> List[Dict[str, Any]]:
    """Every file in the run's folders (see run_output_dirs), each once."""
    found: List[Dict[str, Any]] = []
    seen = set()
    for label, folder in real_run_dirs(run_id):
        for artifact in scan_for_artifacts(folder, run_id):
            real = os.path.realpath(artifact["artifact_path"])
            if real in seen:
                continue
            seen.add(real)
            artifact["label"] = label
            found.append(artifact)
    # A name in both folders gets its folder in front, so the two can be told
    # apart; one that would then be too long to store is left out.
    counts = Counter(a["artifact_name"] for a in found)
    for artifact in found:
        if counts[artifact["artifact_name"]] > 1:
            artifact["artifact_name"] = f'{artifact["label"]}/{artifact["artifact_name"]}'
    # Prefixing can meet a name that already looked like that (data/model/x
    # is "model/x"): those, and names now too long to store, are left out.
    counts = Counter(a["artifact_name"] for a in found)
    found = [a for a in found if len(a["artifact_name"]) <= _MAX_NAME and counts[a["artifact_name"]] == 1]
    found.sort(key=artifact_order)
    if len(found) > MAX_RUN_FILES:
        # A run's model and data files are a handful; past this, only the
        # first ones (model first) are listed.
        logger.warning(f"Run {run_id} has more than {MAX_RUN_FILES} files; recording the first {MAX_RUN_FILES}")
        found = found[:MAX_RUN_FILES]
    return found


def artifact_order(artifact: Any) -> Tuple[bool, str]:
    """The model file first, then by name (a dict from a scan or a record)."""
    get = artifact.get if isinstance(artifact, dict) else lambda key: getattr(artifact, key)
    kind = get("artifact_type")
    kind = getattr(kind, "value", kind)
    return (kind != ArtifactType.MODEL_FILE.value, str(get("artifact_name")))


async def record_run_files(run_id: UUID, artifact_repository: Any) -> List[Any]:
    """Scan the run's folders and save one artifact record per file.

    Holds a lock for the run until the transaction ends and records only the
    files not recorded yet (by path), so two callers at once can't record a
    file twice, and a file the run wrote after an earlier scan (a run marked
    failed by a re-sent task while still working) is still added when the run
    finishes. A file that can't be recorded is skipped and logged; it never
    fails the caller.
    """
    from app.schemas.ml_model_pipeline import MLModelPipelineArtifactCreate

    await artifact_repository.lock_run(run_id)
    recorded = {
        os.path.realpath(str(a.artifact_path)) for a in await artifact_repository.get_by_run_id(run_id)
    }
    created = []
    for artifact in await asyncio.to_thread(scan_run_files, run_id):
        if os.path.realpath(artifact["artifact_path"]) in recorded:
            continue
        try:
            record = MLModelPipelineArtifactCreate(
                pipeline_run_id=run_id,
                artifact_type=artifact["artifact_type"],
                artifact_path=artifact["artifact_path"],
                artifact_name=artifact["artifact_name"],
                file_size=artifact["file_size"],
            )
            created.append(await artifact_repository.create(record))
        except Exception as e:  # one file must not lose the others, or the run
            logger.warning(f"Could not record {artifact.get('artifact_name')!r} of run {run_id}: {e}")
    return created
