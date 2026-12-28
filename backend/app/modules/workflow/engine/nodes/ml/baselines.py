"""
A simple baseline scored next to every trained model (GEN-81, item 1.17).

A model is only useful if it beats a naive forecast, so each training run also
scores one on the same validation rows, with the same metrics:

- regression with a time-based split: the actual target exactly one week
  earlier, y(t - 7 days), from training and validation rows alike ("same time
  last week"), when enough validation rows have one; with a group column (one
  series per location, say) each row is matched within its own series (GEN-165);
- other regression: the average of the training target, and with a time-based
  split the reason "same time last week" couldn't be used;
- classification: the most common class in the training rows.

The result is saved with the model and returned by the node, with how much
better the model did, so a score reads against something instead of fixed R²
bands.
"""

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

SAME_TIME_LAST_WEEK = "same_time_last_week"
AVERAGE = "average"
MOST_COMMON_CLASS = "most_common_class"

BASELINE_LABELS = {
    SAME_TIME_LAST_WEEK: "Same time last week",
    AVERAGE: "Average of the training rows",
    MOST_COMMON_CLASS: "Most common class",
}

SEASONAL_LAG = pd.Timedelta(days=7)
# Share of validation rows that need a value exactly a week earlier for "same
# time last week" to be the baseline; the rest get the training average.
MIN_SEASONAL_COVERAGE = 0.8

# Why a time-based split's baseline is the average instead of "same time last
# week", shown after the label ("Average of the training rows, because ...").
REASON_SHARED_TIMESTAMPS = (
    "several rows share a timestamp. Set a group column (one series per value, "
    "e.g. a location) to compare each series with its own last week"
)
REASON_SHARED_TIMESTAMPS_IN_GROUP = "several rows in the same group share a timestamp"
REASON_LOW_COVERAGE = f"fewer than {MIN_SEASONAL_COVERAGE:.0%} of validation rows have a value exactly a week earlier"


def score_predictions(y_true: Any, y_pred: Any, is_classification: bool) -> Dict[str, float]:
    """The validation metrics Train Model reports, for any predictions."""
    from sklearn.metrics import (
        accuracy_score,
        f1_score,
        mean_absolute_error,
        mean_squared_error,
        precision_score,
        r2_score,
        recall_score,
    )

    if is_classification:
        return {
            "accuracy": float(accuracy_score(y_true, y_pred)),
            "precision": float(precision_score(y_true, y_pred, average="weighted", zero_division=0)),
            "recall": float(recall_score(y_true, y_pred, average="weighted", zero_division=0)),
            "f1_score": float(f1_score(y_true, y_pred, average="weighted", zero_division=0)),
        }
    mse = float(mean_squared_error(y_true, y_pred))
    return {
        "mse": mse,
        "rmse": mse ** 0.5,
        "mae": float(mean_absolute_error(y_true, y_pred)),
        "r2_score": float(r2_score(y_true, y_pred)),
    }


def same_time_last_week(
    target: pd.Series,
    row_dates: pd.Series,
    row_ids: np.ndarray,
    row_groups: Optional[pd.Series] = None,
) -> np.ndarray:
    """For each row in row_ids, the target exactly one week earlier, y(t - 7
    days), as a lag_168 feature reads it: NaN where that time has no value (a
    hole in the data), never an older week. With row_groups, only a row of the
    same group counts (GEN-165), so data with one series per location matches
    each location's own last week. Also NaN where the dates (and groups) can't
    say which row that is: a timestamp shared by several rows (one per store
    and no group column, a duplicated record, a repeated daylight-saving hour).
    Only those rows lose their value; the coverage check decides the rest."""
    known = _known_values(target, row_dates, row_groups)
    known = known[~known.index.duplicated(keep=False)]
    wanted_dates = pd.DatetimeIndex(row_dates.reindex(row_ids).to_numpy())
    if known.empty or wanted_dates.notna().sum() == 0:
        return np.full(len(wanted_dates), np.nan)
    keys = _series_keys(_group_values(row_groups, row_ids), wanted_dates - SEASONAL_LAG)
    return known.reindex(keys).to_numpy(dtype=float)


def _known_values(
    target: pd.Series, row_dates: pd.Series, row_groups: Optional[pd.Series]
) -> pd.Series:
    """The target keyed by (group, date), rows without a date left out. A key
    can repeat: several rows sharing a timestamp in the same group."""
    known_dates = pd.DatetimeIndex(row_dates.reindex(target.index).to_numpy())
    known = pd.Series(
        target.to_numpy(dtype=float),
        index=_series_keys(_group_values(row_groups, target.index), known_dates),
    )
    return known[known_dates.notna()]


def _coverage_with_shared_timestamps(
    target: pd.Series, row_dates: pd.Series, row_ids: np.ndarray, row_groups: Optional[pd.Series]
) -> float:
    """Share of row_ids with any row exactly a week earlier in their group,
    counting timestamps several rows share, which same_time_last_week leaves
    empty. Enough coverage here, but not there, means shared timestamps are
    what cost "same time last week"."""
    known = _known_values(target, row_dates, row_groups)
    wanted_dates = pd.DatetimeIndex(row_dates.reindex(row_ids).to_numpy())
    if known.empty or len(wanted_dates) == 0:
        return 0.0
    keys = _series_keys(_group_values(row_groups, row_ids), wanted_dates - SEASONAL_LAG)
    return float(keys.isin(known.index).mean())


_NO_GROUP = "__genassist_no_group__"


def _group_values(row_groups: Optional[pd.Series], row_ids: Any) -> np.ndarray:
    """Each row's group as a string (one shared group without a group column;
    rows with a missing value form one more group of their own)."""
    if row_groups is None:
        return np.full(len(row_ids), _NO_GROUP, dtype=object)
    values = row_groups.reindex(row_ids)
    return values.astype(object).where(values.notna(), _NO_GROUP).astype(str).to_numpy(dtype=object)


def _series_keys(groups: np.ndarray, dates: pd.DatetimeIndex) -> pd.MultiIndex:
    return pd.MultiIndex.from_arrays([groups, dates], names=["group", "date"])


def score_baseline(
    *,
    is_classification: bool,
    y_train: pd.Series,
    y_val: pd.Series,
    model_metrics: Dict[str, float],
    full_target: Optional[pd.Series] = None,
    row_dates: Optional[pd.Series] = None,
    val_row_ids: Optional[np.ndarray] = None,
    row_groups: Optional[pd.Series] = None,
    only: Optional[np.ndarray] = None,
) -> Optional[Dict[str, Any]]:
    """The baseline's metrics on y_val, which baseline it is, and how much the
    model improved on it. y_train and y_val are in the units the model's
    metrics were computed in (class codes for classification, real units for
    regression). row_groups (by row id) matches "same time last week" within
    each group. When a time-based split still gets the average, "reason" says
    why. With only (a mask over y_val), the same baseline is scored on just
    those rows. None when there is nothing to score."""
    if y_val is None or len(y_val) == 0 or y_train is None or len(y_train) == 0:
        return None

    if is_classification:
        most_common = pd.Series(y_train).mode().iloc[0]
        predictions = np.full(len(y_val), most_common)
        method = MOST_COMMON_CLASS
    else:
        average = float(pd.Series(y_train, dtype=float).mean())
        predictions = np.full(len(y_val), average)
        method = AVERAGE
        reason = None
        if full_target is not None and row_dates is not None and val_row_ids is not None:
            # Every actual value is looked up, validation and gap rows too
            # (GEN-164): a row's value a week earlier is already known when it
            # is forecast, as the models' lag features (lag_168) read it. Only
            # training rows would make every row past the first validation
            # week repeat the last training week.
            last_week = same_time_last_week(full_target, row_dates, val_row_ids, row_groups)
            if len(last_week) == len(y_val):
                found = ~np.isnan(last_week)
                if found.mean() >= MIN_SEASONAL_COVERAGE:
                    predictions = np.where(found, last_week, average)
                    method = SAME_TIME_LAST_WEEK
                elif _coverage_with_shared_timestamps(full_target, row_dates, val_row_ids, row_groups) >= MIN_SEASONAL_COVERAGE:
                    # The rows a week back exist, but on timestamps several rows
                    # share (e.g. one row per location per hour): a group column
                    # can fix that. A few repeated hours in data that is short of
                    # a week back anyway are not the reason.
                    reason = REASON_SHARED_TIMESTAMPS if row_groups is None else REASON_SHARED_TIMESTAMPS_IN_GROUP
                else:
                    reason = REASON_LOW_COVERAGE

    if only is not None:
        y_val, predictions = np.asarray(y_val)[only], predictions[only]
    metrics = score_predictions(y_val, predictions, is_classification)
    return {
        "method": method,
        "label": BASELINE_LABELS[method],
        **({"reason": reason} if not is_classification and method == AVERAGE and reason else {}),
        **metrics,
        "improvement": improvement_over_baseline(model_metrics, metrics, is_classification),
    }


def improvement_over_baseline(
    model_metrics: Dict[str, float], baseline_metrics: Dict[str, float], is_classification: bool
) -> Optional[Dict[str, Any]]:
    """How much better the model is: for regression the share of the
    baseline's error (RMSE) it removes, for classification the accuracy points
    it adds. Positive is better; None when it can't be said (a perfect
    baseline, or missing metrics)."""
    if is_classification:
        model, baseline = model_metrics.get("accuracy"), baseline_metrics.get("accuracy")
        if model is None or baseline is None:
            return None
        return {
            "metric": "accuracy",
            "kind": "points",
            "value": float(model - baseline),
            "text": f"{(model - baseline) * 100:+.1f} accuracy points vs baseline",
        }
    model, baseline = model_metrics.get("rmse"), baseline_metrics.get("rmse")
    if model is None or baseline is None or baseline <= 0:
        return None
    share = 1 - model / baseline
    direction = "lower" if share >= 0 else "higher"
    return {
        "metric": "rmse",
        "kind": "share",
        "value": float(share),
        "text": f"RMSE {abs(share) * 100:.0f}% {direction} than baseline",
    }


def date_range(row_dates: Optional[pd.Series], row_ids: Optional[np.ndarray]) -> Optional[Dict[str, str]]:
    """First and last date of these rows (ISO dates), or None without dates."""
    if row_dates is None or row_ids is None or len(row_ids) == 0:
        return None
    dates = pd.to_datetime(row_dates.reindex(row_ids), errors="coerce").dropna()
    if dates.empty:
        return None
    def iso(value: pd.Timestamp) -> str:
        return value.isoformat() if (value.hour or value.minute or value.second) else value.date().isoformat()
    return {"start": iso(dates.min()), "end": iso(dates.max())}
