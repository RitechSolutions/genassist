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
import hmac
import json
import platform
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from app.modules.workflow.engine.nodes.ml.ml_utils import COLUMN_TRANSFORM_STRATEGY_LABELS

# 3 (GEN-169): data.upstream names the source and each Data Preprocessing step.
# 2 (GEN-171): steps keep every setting, data values as a keyed hash; 1 kept only type and columns.
RECIPE_SCHEMA_VERSION = 3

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


# Every setting Train Model reads from a step (see test_model_recipe, which
# checks this against train_model_node, so a new setting can't go missing from
# the recipe). Any other key on a step (the dialog's row id, counts from the
# file analysed when the step was set up, a field training ignores) is left
# out, so it can't carry data values into the recipe.
_STEP_SETTINGS = frozenset({
    "columnName", "newColumnName", "strategy", "method", "type", "baselineColumn",
    "iqrMultiplier", "zScoreThreshold", "dropFirst", "ordinalMapping", "imputeValue",
    "expression", "sourceColumns", "replaceSourceColumns", "binColumn", "numBins",
    "binStrategy", "polynomialColumns", "polynomialDegree", "datetimeColumn",
    "datetimeParts", "quantileOutputDistribution", "nQuantiles", "powerMethod",
    "mathFunction", "pcaComponents", "pcaStandardize",
})

# The settings that hold values from the data (a constant fill, category names
# and their codes, an expression naming values). The recipe shows each as a
# keyed hash, so two versions that differ in one still show different recipes
# without the value being recoverable; every other setting (thresholds, bin and
# component counts, methods, columns) is shown as it is.
_DATA_VALUE_KEYS = frozenset({"imputeValue", "ordinalMapping", "expression"})

# Settings a step reads only for some strategies or methods. A field left over
# from a strategy the user switched away from is not shown: the step never
# used it. An outlier row left at no_action is skipped by training, so its
# method and thresholds are not shown either.
_Step = Dict[str, Any]


def _strategy_in(*names: str):
    return lambda step: step.get("strategy") in names


def _outlier_method(name: str):
    # Outlier handling: strategy defaults to no_action, method to iqr.
    return lambda step: step.get("strategy", "no_action") != "no_action" and step.get("method", "iqr") == name


# The column transforms (Log Transform, Quantile, Power, Math Function, PCA)
# read sourceColumns and replaceSourceColumns, so the lists come from the same
# table Train Model uses and a transform can't be left out (GEN-171: Log
# Transform was). The retired normalize and standardize read only sourceColumns.
_COLUMN_TRANSFORM_STRATEGIES = tuple(COLUMN_TRANSFORM_STRATEGY_LABELS)
_SOURCE_COLUMN_STRATEGIES = ("normalize", "standardize", *_COLUMN_TRANSFORM_STRATEGIES)

_USED_ONLY_WHEN = {
    "imputeValue": _strategy_in("impute_constant"),
    "ordinalMapping": _strategy_in("ordinal"),
    "dropFirst": _strategy_in("one_hot"),
    "method": lambda step: step.get("strategy", "no_action") != "no_action",
    "iqrMultiplier": _outlier_method("iqr"),
    "zScoreThreshold": _outlier_method("zscore"),
    "expression": _strategy_in("custom_expression"),
    "sourceColumns": _strategy_in(*_SOURCE_COLUMN_STRATEGIES),
    "replaceSourceColumns": _strategy_in(*_COLUMN_TRANSFORM_STRATEGIES),
    "binColumn": _strategy_in("bin_numeric"),
    "numBins": _strategy_in("bin_numeric"),
    "binStrategy": _strategy_in("bin_numeric"),
    "polynomialColumns": _strategy_in("polynomial"),
    "polynomialDegree": _strategy_in("polynomial"),
    "datetimeColumn": _strategy_in("datetime_features"),
    "datetimeParts": _strategy_in("datetime_features"),
    "quantileOutputDistribution": _strategy_in("quantile_transform"),
    "nQuantiles": _strategy_in("quantile_transform"),
    "powerMethod": _strategy_in("power_transform"),
    "mathFunction": _strategy_in("math_transform"),
    "pcaComponents": _strategy_in("pca"),
    "pcaStandardize": _strategy_in("pca"),
}

_HASH_LENGTH = 16
_HASH_CONTEXT = b"genassist/recipe-step-value\x00"


def _hash_key() -> Optional[bytes]:
    """The key of value_hash, derived from the server's FERNET_KEY (never
    stored or shown), or None when the server has none."""
    from app.core.config.settings import settings

    secret = getattr(settings, "FERNET_KEY", None)
    if not secret:
        return None
    return hashlib.sha256(_HASH_CONTEXT + str(secret).encode("utf-8")).digest()


def value_hash(value: Any) -> Optional[str]:
    """A keyed hash (HMAC-SHA256) of a setting's whole value, as
    "hmac-sha256:<hex>"; None when the server has no key. Keyed, so a
    recipe reader can't find the value by hashing candidates."""
    key = _hash_key()
    if key is None:
        return None
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return "hmac-sha256:" + hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()[:_HASH_LENGTH]


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, tuple, dict, set)) and len(value) == 0)


def _is_used(key: str, step: _Step) -> bool:
    condition = _USED_ONLY_WHEN.get(key)
    return condition is None or bool(condition(step))


def summarize_steps(value: Any) -> Any:
    """Every setting of each step (see _STEP_SETTINGS), in key order, except
    values from the data (see _DATA_VALUE_KEYS), which are shown as a keyed
    hash or left out when the server has no key. Other keys, empty values and
    settings the step's strategy doesn't read are left out."""
    if isinstance(value, list):
        return [summarize_steps(item) for item in value]
    if isinstance(value, dict):
        summary: Dict[str, Any] = {}
        # Sorted, so the same settings give the same recipe whatever order the
        # config lists them in (versions are compared as text).
        for key in sorted(value, key=str):
            item = value[key]
            if key not in _STEP_SETTINGS or _is_empty(item) or not _is_used(key, value):
                continue
            if key in _DATA_VALUE_KEYS:
                hashed = value_hash(item)
                if hashed is not None:
                    summary[str(key)] = hashed
                continue
            summary[str(key)] = summarize_steps(item)
        return summary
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


def recipe_for_model_file(recipe: Dict[str, Any]) -> Dict[str, Any]:
    """The recipe kept in the model file: exact library versions (the version's
    recipe has major.minor only) and, as the file can be downloaded and passed
    on, no File Manager IDs or storage keys."""
    data = recipe["data"]
    upstream = [
        {key: value for key, value in node.items() if key not in ("file_id", "storage_key")}
        for node in data["upstream"]
    ]
    return {**recipe, "data": {**data, "upstream": upstream}, "libraries": library_versions()}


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
    upstream: Optional[List[Dict[str, Any]]] = None,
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
            # The file Train Model read; where its data came from is in upstream.
            "source": source,
            # The nodes the data went through before Train Model, the source
            # first (see lineage.py); empty when that is not known.
            "upstream": upstream or [],
            "rows": json_safe(rows),
            "columns": [str(c) for c in columns],
            "date_column": date_column,
            # The periods the time split gave each side, before any row was
            # left out by a training step.
            "split_periods": {name: span for name, span in date_ranges.items() if span},
            "fingerprint": fingerprint,
        },
        "split": json_safe(split),
        # Each step's settings, with the ones that hold data values hashed;
        # lists of column names and the scaling choice are kept as they are.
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
