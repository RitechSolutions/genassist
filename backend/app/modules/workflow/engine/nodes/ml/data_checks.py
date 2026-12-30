"""
Checks on a pipeline run's training data, before it trains.

A run's data is described by a small profile (types, row count, latest date,
duplicates, missing values and how each column's values are spread) and compared
with the profile of the last completed run of the same pipeline. A check either
stops the run, only warns, or is off; each is set on the Train Model node. A
first run has nothing to compare with: its profile is saved for the next one.

The profile is saved with the run. It holds no text values, only their hashes,
and for numbers the points that split the values into ten equal groups.
"""

import hashlib
import math
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterable, Iterator, List, Optional

import numpy as np
import pandas as pd
from scipy.stats import chi2

from app.modules.workflow.engine.nodes.ml import ml_utils

# Set while a pipeline run executes with the checks on: by Train Model node id, the
# earlier run's id and the profile it saved. Not a workflow input, which the engine
# copies into every node's record.
_earlier_run: ContextVar[Optional[Dict[str, Any]]] = ContextVar("data_checks_earlier_run", default=None)


@contextmanager
def checking_against(earlier: Optional[Dict[str, Any]]) -> Iterator[None]:
    """Check the training data of the run executed inside; None leaves the checks off."""
    token = _earlier_run.set(earlier)
    try:
        yield
    finally:
        _earlier_run.reset(token)


def earlier_run() -> Optional[Dict[str, Any]]:
    return _earlier_run.get()


STOP, WARN, OFF = "stop", "warn", "off"
_ACTIONS = (STOP, WARN, OFF)

# What each check does unless the node says otherwise, and its limit.
DEFAULTS: Dict[str, Dict[str, Any]] = {
    "columns": {"action": STOP},
    "types": {"action": STOP},
    "rows": {"action": STOP, "limit": 50.0},
    "newDates": {"action": STOP},
    "duplicates": {"action": WARN, "limit": 10.0},
    "missing": {"action": WARN, "limit": 10.0},
    "shift": {"action": WARN, "limit": 0.25},
}
_PERCENT_CHECKS = {"rows", "duplicates", "missing"}

_FORMAT = 1
_GROUPS = 10  # the groups a column's values are compared in
_TEXT_GROUPS = 20
_MOSTLY = 0.95
_CHANCE = 0.001  # a shift this likely between two samples of the same data isn't reported
_DATE_TEXT = r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}.*)?"

_KIND_LABELS = {"number": "numbers", "date": "dates", "true_false": "true/false", "text": "text"}


def settings(configured: Any) -> Dict[str, Dict[str, Any]]:
    """Each check's action and limit: the node's own, or the default. A value
    that makes no sense counts as not set, so a check is never lost by a typo."""
    configured = configured if isinstance(configured, dict) else {}
    result = {}
    for check, default in DEFAULTS.items():
        own = configured.get(check)
        own = own if isinstance(own, dict) else {}
        chosen = dict(default)
        if own.get("action") in _ACTIONS:
            chosen["action"] = own["action"]
        if "limit" in default:
            limit = _number(own.get("limit"))
            if limit is not None and limit > 0 and (check not in _PERCENT_CHECKS or limit <= 100):
                chosen["limit"] = limit
        result[check] = chosen
    return result


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def date_column_for(node_data: Dict[str, Any]) -> Optional[str]:
    """The column whose dates should move on: the one chosen for the checks, else
    the time-based split's, else the only one Date-Time Features read."""
    configured = node_data.get("dataChecks")
    chosen = configured.get("dateColumn") if isinstance(configured, dict) else None
    if chosen and settings(configured)["newDates"]["action"] != OFF:
        return chosen
    if node_data.get("dateColumn"):
        return node_data["dateColumn"]
    engineered = {
        item.get("datetimeColumn")
        for item in node_data.get("featureEngineering") or []
        if isinstance(item, dict) and item.get("strategy") == "datetime_features" and item.get("datetimeColumn")
    }
    return engineered.pop() if len(engineered) == 1 else None


# -- The profile -------------------------------------------------------------


def _kind(values: pd.Series) -> str:
    present = values.dropna()
    if present.empty:
        return "empty"
    if pd.api.types.is_bool_dtype(values.dtype):
        return "true_false"
    if pd.api.types.is_numeric_dtype(values.dtype):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(values.dtype):
        return "date"
    text = present.astype(str)
    if text.str.lower().isin(["true", "false"]).all():
        return "true_false"
    # A few unreadable dates are missing dates to the training, not another type.
    if text.str.fullmatch(_DATE_TEXT).mean() >= _MOSTLY:
        return "date"
    return "text"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _shares(counts: Iterable[float]) -> List[float]:
    counts = np.asarray(list(counts), dtype=float)
    return [round(float(c), 6) for c in counts / counts.sum()]


def _number_groups(values: np.ndarray, edges: List[float]) -> np.ndarray:
    """How many values are below, between and exactly on the edges. A value many
    rows share, such as 0 or 1, is an edge and so a group of its own."""
    groups = np.searchsorted(edges, values, side="left") + np.searchsorted(edges, values, side="right")
    return np.bincount(groups, minlength=2 * len(edges) + 1)


def _finite(values: pd.Series) -> np.ndarray:
    numbers = values.dropna().to_numpy(dtype=float)
    return numbers[np.isfinite(numbers)]


def _spread(values: pd.Series, kind: str) -> Optional[Dict[str, Any]]:
    """How a column's values are spread over up to ten groups (twenty for text)."""
    if kind == "number":
        numbers = _finite(values)
        if not numbers.size:
            return None
        edges = np.unique(np.quantile(numbers, np.linspace(0, 1, _GROUPS + 1)[1:-1])).tolist()
        return {
            "edges": edges, "shares": _shares(_number_groups(numbers, edges)),
            "count": int(numbers.size), "median": float(np.median(numbers)),
        }
    if kind in ("text", "true_false"):
        counts = values.dropna().astype(str).value_counts()
        top = counts.iloc[:_TEXT_GROUPS]
        return {
            "values": [_hash(v) for v in top.index],
            "shares": _shares([*top, counts.sum() - top.sum()]),
            "count": int(counts.sum()),
        }
    return None


def _dates(values: pd.Series) -> pd.Series:
    """The dates training would read from the column, sorted."""
    if pd.api.types.is_numeric_dtype(values.dtype) and not pd.api.types.is_datetime64_any_dtype(values.dtype):
        return pd.Series(dtype="datetime64[ns, UTC]")
    dates = ml_utils.parse_date_column(values).dropna()
    return pd.to_datetime(dates, utc=True).sort_values(ignore_index=True)


def _date_profile(values: pd.Series, now: pd.Timestamp) -> Dict[str, Any]:
    """The latest date up to today, and how many rows are dated after it: planned
    bookings, or one mistyped 2099. New dates are more rows after it than that."""
    dates = _dates(values)
    if dates.empty:
        return {"latest": None, "ahead": 0}
    past = dates[dates <= now + pd.Timedelta(days=1)]
    latest = (past if len(past) else dates).max()
    return {"latest": latest.isoformat(), "ahead": int((dates > latest).sum())}


def profile(
    df: pd.DataFrame, used_columns: Iterable[str], date_column: Optional[str], now: Optional[pd.Timestamp] = None
) -> Dict[str, Any]:
    """What the next run's data is compared with. Only columns the model uses."""
    columns = {}
    for column in dict.fromkeys(c for c in used_columns if c in df.columns):
        values = df[column]
        kind = _kind(values)
        columns[column] = {
            "type": kind,
            "missing": round(float(values.isna().mean()) * 100, 4) if len(df) else 0.0,
            "spread": _spread(values, kind),
        }
    dates = None
    if date_column in df.columns:
        dates = {"column": date_column, **_date_profile(df[date_column], now or pd.Timestamp.now(tz="UTC"))}
    return {
        "format": _FORMAT,
        "rows": len(df),
        "duplicates": round(float(df.duplicated().mean()) * 100, 4) if len(df) else 0.0,
        "dates": dates,
        "columns": columns,
    }


def usable(saved: Any) -> bool:
    return (
        isinstance(saved, dict) and saved.get("format") == _FORMAT
        and isinstance(saved.get("columns"), dict) and isinstance(saved.get("rows"), int)
    )


# -- The checks --------------------------------------------------------------


def _shift(before: Dict[str, Any], values: pd.Series, kind: str) -> Optional[float]:
    """The population stability index between the earlier run's values and these,
    or None when it can't be told apart from chance."""
    if kind == "number":
        numbers = _finite(values)
        counts = _number_groups(numbers, before["edges"])
    else:
        found = values.dropna().astype(str).value_counts()
        found = found.groupby([_hash(v) for v in found.index]).sum()
        known = [int(found.get(v, 0)) for v in before["values"]]
        counts = np.array([*known, int(found.sum()) - sum(known)])
    total, earlier = int(counts.sum()), int(before["count"])
    if not total or not earlier:
        return None
    old, new = np.asarray(before["shares"]), counts / total
    used = (old > 0) | (new > 0)
    if used.sum() < 2:
        return None
    # An empty group counts as half a row, so a new or gone value has a finite score.
    old, new = np.maximum(old[used], 0.5 / earlier), np.maximum(new[used], 0.5 / total)
    score = float(np.sum((new - old) * np.log(new / old)))
    noise = (1 / earlier + 1 / total) * chi2.ppf(1 - _CHANCE, int(used.sum()) - 1)
    return score if score > noise else None


def _percent(value: float) -> str:
    return f"{round(value, 1):g}%"


def _day(moment: str) -> str:
    stamp = pd.Timestamp(moment)
    return stamp.strftime("%Y-%m-%d" if stamp == stamp.normalize() else "%Y-%m-%d %H:%M")


def _figure(value: float) -> str:
    return f"{value:,.6g}" if abs(value) < 1e6 else f"{value:,.0f}"


def check(
    df: pd.DataFrame, now: Dict[str, Any], before: Dict[str, Any], used_columns: Iterable[str], configured: Any
) -> List[Dict[str, Any]]:
    """The checks that found something: what was expected, what was found, and
    whether that stops the run or only warns."""
    chosen = settings(configured)
    found: List[Dict[str, Any]] = []

    def report(
        name: str, message: str, expected: str, value: str, column: Optional[str] = None, action: Optional[str] = None
    ) -> None:
        found.append({
            "check": name, "action": action or chosen[name]["action"], "column": column,
            "message": message, "expected": expected, "found": value,
        })

    def on(name: str) -> bool:
        return chosen[name]["action"] != OFF

    used = list(dict.fromkeys(used_columns))
    if on("columns"):
        for column in used:
            if column in before["columns"] and column not in now["columns"]:
                report("columns", f'Column "{column}" is missing.', "in the data", "missing", column)

    both = [c for c in used if c in now["columns"] and c in before["columns"]]
    if on("rows") and before["rows"]:
        limit = chosen["rows"]["limit"]
        fell = (before["rows"] - now["rows"]) / before["rows"] * 100
        if fell > limit:
            least = math.ceil(before["rows"] * (1 - limit / 100))
            report(
                "rows", f"The data has {_percent(fell)} fewer rows than the last run.",
                f"at least {least:,} rows", f"{now['rows']:,} rows",
            )

    # A run without rows says nothing about its types, dates or values.
    if not now["rows"]:
        return found

    if on("types"):
        for column in both:
            old, new = before["columns"][column]["type"], now["columns"][column]["type"]
            if old != new and "empty" not in (old, new):
                report(
                    "types", f'Column "{column}" changed type.',
                    _KIND_LABELS.get(old, old), _KIND_LABELS.get(new, new), column,
                )

    old_dates, new_dates = before.get("dates"), now["dates"]
    if on("newDates") and old_dates and new_dates and old_dates["column"] == new_dates["column"]:
        column = new_dates["column"]
        if new_dates["latest"] is None:
            report(
                "newDates", f'Column "{column}" has no dates that can be read, so new dates were not checked.',
                "dates", "none", column, action=WARN,
            )
        elif old_dates["latest"]:
            after = int((_dates(df[column]) > pd.Timestamp(old_dates["latest"])).sum())
            if after <= old_dates["ahead"]:
                report(
                    "newDates", f'Column "{column}" has no new dates since the last run.',
                    f"dates after {_day(old_dates['latest'])}", f"latest date {_day(new_dates['latest'])}", column,
                )

    if on("duplicates"):
        limit = chosen["duplicates"]["limit"]
        if now["duplicates"] - before["duplicates"] >= limit:
            report(
                "duplicates", "More rows are exact copies of another row.",
                f"below {_percent(before['duplicates'] + limit)}", _percent(now["duplicates"]),
            )

    for column in both:
        old, new = before["columns"][column], now["columns"][column]
        if on("missing"):
            limit = chosen["missing"]["limit"]
            if new["missing"] - old["missing"] >= limit:
                report(
                    "missing", f'Column "{column}" has more missing values.',
                    f"below {_percent(old['missing'] + limit)}", _percent(new["missing"]), column,
                )
        if on("shift") and old["type"] == new["type"] and old["spread"] and new["spread"]:
            score = _shift(old["spread"], df[column], new["type"])
            if score is not None and score > chosen["shift"]["limit"]:
                value = f"shift score {score:.2f}"
                if new["type"] == "number":
                    value += f" (median {_figure(old['spread']['median'])} → {_figure(new['spread']['median'])})"
                report(
                    "shift", f'The values of column "{column}" changed clearly.',
                    f"shift score up to {chosen['shift']['limit']:g}", value, column,
                )
    return found


def stop_message(results: List[Dict[str, Any]]) -> Optional[str]:
    """The run's error when a check stops it, or None."""
    stopping = [r for r in results if r["action"] == STOP]
    if not stopping:
        return None
    shown = " ".join(f"{r['message']} Expected {r['expected']}, found {r['found']}." for r in stopping[:3])
    more = f" And {len(stopping) - 3} more." if len(stopping) > 3 else ""
    return (
        f"Data check stopped this run before training: {shown}{more} "
        "The live version stays live. If the change is right, set the check to Warn or Off in Train Model."
    )


def run(
    df: pd.DataFrame, used_columns: Iterable[str], date_column: Optional[str], configured: Any, earlier: Any, node_id: str
) -> Dict[str, Any]:
    """The checks' result for this run: what they found, and the profile for the next run."""
    used = list(dict.fromkeys(c for c in used_columns if c))
    now = profile(df, used, date_column)
    last = earlier.get(node_id) if isinstance(earlier, dict) else None
    if not isinstance(last, dict) or not usable(last.get("profile")):
        return {"compared_with": None, "results": [], "profile": now}
    results = check(df, now, last["profile"], used, configured)
    return {"compared_with": last.get("run_id"), "results": results, "profile": now}
