"""
A simple baseline scored next to every trained model (GEN-81, item 1.17).

A model is only useful if it beats a naive forecast, so each training run also
scores one on the same validation rows, with the same metrics:

- regression with a time-based split: the target at the same time in the
  latest earlier week of training rows ("same time last week"), when enough
  validation rows have one;
- other regression: the average of the training target;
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
# Share of validation rows that need a value at the same time in an earlier
# week for "same time last week" to be the baseline; the rest get the training
# average.
MIN_SEASONAL_COVERAGE = 0.8
# How far back a row may look for its same time in an earlier week (about ten years).
MAX_SEASONAL_WEEKS = 520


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
    target: pd.Series, row_dates: pd.Series, row_ids: np.ndarray
) -> Optional[np.ndarray]:
    """For each row in row_ids, the target at the same time in the latest earlier
    week that has a known value: one week back, else two, and so on (NaN where no
    week has one). A validation window longer than a week, or a gap, reaches back
    past the validation rows to the last training weeks, as a seasonal naive
    forecast does. None when the dates can't say which row that is (a timestamp
    shared by several rows, e.g. one per store)."""
    dates = row_dates.reindex(target.index)
    known = pd.Series(target.to_numpy(dtype=float), index=pd.DatetimeIndex(dates.to_numpy()))
    known = known[known.index.notna()]
    if known.index.has_duplicates:
        return None
    wanted = pd.DatetimeIndex(row_dates.reindex(row_ids).to_numpy())
    found = np.full(len(wanted), np.nan)
    if known.empty or wanted.notna().sum() == 0:
        return found
    # Enough weeks back to reach the first known row from the last wanted one.
    weeks = int((wanted.max() - known.index.min()) / SEASONAL_LAG)
    for week in range(1, min(weeks, MAX_SEASONAL_WEEKS) + 1):
        missing = np.isnan(found)
        if not missing.any():
            break
        values = known.reindex(wanted[missing] - week * SEASONAL_LAG).to_numpy(dtype=float)
        found[missing] = values
    return found


def score_baseline(
    *,
    is_classification: bool,
    y_train: pd.Series,
    y_val: pd.Series,
    model_metrics: Dict[str, float],
    full_target: Optional[pd.Series] = None,
    row_dates: Optional[pd.Series] = None,
    val_row_ids: Optional[np.ndarray] = None,
    train_row_ids: Optional[np.ndarray] = None,
) -> Optional[Dict[str, Any]]:
    """The baseline's metrics on y_val, which baseline it is, and how much the
    model improved on it. y_train and y_val are in the units the model's
    metrics were computed in (class codes for classification, real units for
    regression). None when there is nothing to score."""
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
        if full_target is not None and row_dates is not None and val_row_ids is not None:
            # Only training rows are looked up: the model never sees a
            # validation row's actual value, so neither does the baseline.
            # Exactly the rows the model trained on: not validation rows, and
            # not rows the split's gap or a training step left out.
            known_target = (
                full_target.reindex(train_row_ids)
                if train_row_ids is not None
                else full_target.reindex(np.setdiff1d(full_target.index.to_numpy(), val_row_ids))
            )
            last_week = same_time_last_week(known_target, row_dates, val_row_ids)
            if last_week is not None and len(last_week) == len(y_val):
                found = ~np.isnan(last_week)
                if found.mean() >= MIN_SEASONAL_COVERAGE:
                    predictions = np.where(found, last_week, average)
                    method = SAME_TIME_LAST_WEEK

    metrics = score_predictions(y_val, predictions, is_classification)
    return {
        "method": method,
        "label": BASELINE_LABELS[method],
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
