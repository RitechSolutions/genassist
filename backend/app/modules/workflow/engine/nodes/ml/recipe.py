"""
A model version's recipe (GEN-87, scope item 1.6): how it was trained, so its
result can be explained and repeated.

Built by Train Model at the end of each run and stored on the version it
registers (ml_model_versions.recipe), in the model file's metadata and in the
node's output. It holds the data (rows, dates, a fingerprint), the steps, the
parameters (as given and as used), the library versions and the random seed.
Nothing in it is needed to predict; it only describes the run.
"""

import hashlib
import platform
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from typing import Any, Dict, Iterable, Optional

import numpy as np
import pandas as pd

RECIPE_SCHEMA_VERSION = 1

# The libraries a trained model's result depends on.
RECIPE_LIBRARIES = (
    "scikit-learn",
    "pandas",
    "numpy",
    "scipy",
    "xgboost",
    "lightgbm",
    "catboost",
    "optuna",
)

_MAX_TEXT = 500


def library_versions(names: Iterable[str] = RECIPE_LIBRARIES) -> Dict[str, Optional[str]]:
    """Python's version and each library's installed version (None when not installed)."""
    versions: Dict[str, Optional[str]] = {"python": platform.python_version()}
    for name in names:
        try:
            versions[name] = importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def data_fingerprint(*parts: Any) -> str:
    """A SHA-256 of the data trained on - each part (a DataFrame or Series, in
    order) by its column names and values - to tell whether two versions saw
    the same data. Parts are hashed one at a time, so no combined copy of the
    data is made."""
    digest = hashlib.sha256()
    for part in parts:
        if part is None:
            continue
        frame = part.to_frame() if isinstance(part, pd.Series) else part
        digest.update("\x1f".join(map(str, frame.columns)).encode("utf-8"))
        digest.update(b"\x1e")
        digest.update(pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes())
    return digest.hexdigest()


def short_versions(versions: Dict[str, Optional[str]]) -> Dict[str, Optional[str]]:
    """Library versions as major.minor, for the version's recipe that every
    model reader sees; the exact ones stay in the model file."""
    short: Dict[str, Optional[str]] = {}
    for name, version in versions.items():
        short[name] = ".".join(version.split(".")[:2]) if version else version
    return short


# The keys of a step's settings the recipe keeps: what kind of step it is and
# which columns it uses or makes, not values from the data (a constant fill,
# category names, an expression).
_STEP_KEYS = (
    "columnName",
    "newColumnName",
    "strategy",
    "method",
    "binColumn",
    "datetimeColumn",
    "sourceColumns",
    "polynomialColumns",
    "type",
    "baselineColumn",
)


def summarize_steps(value: Any) -> Any:
    """Step settings reduced to their type and columns (see _STEP_KEYS)."""
    if isinstance(value, list):
        return [summarize_steps(item) for item in value]
    if isinstance(value, dict):
        return {key: json_safe(value[key]) for key in _STEP_KEYS if key in value}
    return json_safe(value)


def date_range(dates: Optional[pd.Series]) -> Optional[Dict[str, str]]:
    """First and last date (ISO; a time only when there is one), or None."""
    if dates is None:
        return None
    parsed = pd.to_datetime(dates, errors="coerce").dropna()
    if parsed.empty:
        return None

    def iso(value: pd.Timestamp) -> str:
        has_time = value.hour or value.minute or value.second
        return value.isoformat() if has_time else value.date().isoformat()

    return {"start": iso(parsed.min()), "end": iso(parsed.max())}


def json_safe(value: Any) -> Any:
    """Parameters and settings as JSON: numbers, text, true/false and null as
    they are, lists and dicts recursively, anything else (an estimator, a
    function) as its text."""
    if value is None or isinstance(value, (bool, str)):
        return value[:_MAX_TEXT] if isinstance(value, str) else value
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if np.isfinite(number) else str(number)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    return str(value)[:_MAX_TEXT]


def parameters_used(model: Any) -> Dict[str, Any]:
    """The estimator's parameters after training (any tuning included)."""
    try:
        return json_safe(model.get_params(deep=False))
    except Exception:  # an estimator without get_params
        return {}


def build_recipe(
    *,
    source: Optional[str],
    rows: Dict[str, Optional[int]],
    fingerprint: str,
    columns: Iterable[str],
    date_column: Optional[str],
    date_ranges: Dict[str, Optional[Dict[str, str]]],
    split: Dict[str, Any],
    steps: Dict[str, Any],
    model_type: str,
    task_type: str,
    parameters_given: Optional[Dict[str, Any]],
    model: Any,
    tuning: Dict[str, Any],
    random_seed: Optional[int],
    run: Dict[str, Optional[str]],
    trained_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """The recipe of one training run."""
    used = parameters_used(model)
    seeds = {"split": random_seed}
    if "random_state" in used:
        seeds["model"] = used["random_state"]
    if (tuning or {}).get("method") not in (None, "none"):
        from app.modules.workflow.engine.nodes.ml.hyperparameter_optimization import SEARCH_RANDOM_SEED

        seeds["tuning"] = SEARCH_RANDOM_SEED
    return {
        "schema_version": RECIPE_SCHEMA_VERSION,
        "trained_at": (trained_at or datetime.now(timezone.utc)).isoformat(),
        "run": json_safe(run),
        "data": {
            "source": source,
            "rows": json_safe(rows),
            "columns": [str(c) for c in columns],
            "date_column": date_column,
            # The periods the time split gave each side, before any row was
            # left out by a training step.
            "split_periods": {name: span for name, span in date_ranges.items() if span},
            "fingerprint": fingerprint,
        },
        "split": json_safe(split),
        # Each step's settings reduced to type and columns; lists of column
        # names and the scaling choice are kept as they are.
        "steps": {
            name: summarize_steps(value) if name != "scaling" and name != "automatic_fills" else json_safe(value)
            for name, value in (steps or {}).items()
        },
        "model": {
            "type": model_type,
            "task_type": task_type,
            "parameters_given": json_safe(parameters_given or {}),
            "parameters_used": used,
        },
        "tuning": json_safe(tuning),
        "random_seed": json_safe(seeds),
        "libraries": short_versions(library_versions()),
    }
