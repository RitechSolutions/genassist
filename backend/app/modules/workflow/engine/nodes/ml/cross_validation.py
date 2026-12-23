"""Scores for a model trained with no validation split.

With no validation rows there is nothing held out to score the model on, so
its version would be saved with no scores. Cross-validation scores it instead:
the training rows are split into folds, a copy of the model (same type and
parameters) is fit on the other folds and predicts each one, and the pooled
out-of-fold predictions are scored the same way a validation split is. The
model that is saved is still the one fit on every row.

The preprocessing steps (missing-value fills, encoding, scaling) were fit on
every training row before this runs, so these scores can read slightly better
than a held-out validation split would. The stored scoring method says how the
scores were made, so they are not mistaken for validation-split scores.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.model_selection import KFold, StratifiedKFold, TimeSeriesSplit

from app.modules.workflow.engine.nodes.ml import baselines

logger = logging.getLogger(__name__)

# Scoring methods, as stored in a version's training_metrics["scoring"].
VALIDATION_SPLIT = "validation_split"
CROSS_VALIDATION = "cross_validation"

DEFAULT_FOLDS = 5
# Fewer rows than this per fold gives scores too noisy to keep.
MIN_ROWS_PER_FOLD = 2
# Scoring must not make a long training run much longer: at most this many
# rows are cross-validated (a sample, or the latest rows of time-based data),
# and no fold starts that isn't expected to end within this many seconds. The
# folds already scored are kept.
MAX_ROWS = 20_000
# Carries each row's date through the row cap; never a feature.
_DATE_COLUMN = "__cross_validation_date__"
TIME_BUDGET_SECONDS = 600
# The model is saved after it is scored, so scoring leaves this much of the
# task's time limit for that.
SAVE_RESERVE_SECONDS = 300

# Why a model has no cross-validation scores, as told in the run's warnings.
TOO_FEW_ROWS = "there are too few training rows"
TOO_FEW_DATES = "the training rows have too few different dates for time-ordered folds (after any gap)"
OUT_OF_TIME = "training folds of this model would take too long"
FOLDS_FAILED = "its folds failed; the training log says why"


def _splitter(
    is_classification: bool, is_time_based: bool, y: pd.Series, folds: int, random_seed: Optional[int]
):
    """The folds: time-ordered for time-based data, stratified for classes when
    every class has at least 2 rows (with no more folds than the smallest class has rows)."""
    if is_time_based:
        return TimeSeriesSplit(n_splits=folds)
    if is_classification:
        smallest_class = int(pd.Series(y).value_counts().min())
        if smallest_class >= 2:
            return StratifiedKFold(n_splits=min(folds, smallest_class), shuffle=True, random_state=random_seed)
    return KFold(n_splits=folds, shuffle=True, random_state=random_seed)


def _time_folds(dates: pd.Series, folds: int, gap_days: Optional[float]) -> list:
    """Time-ordered folds over the rows' dates: rows that share a date stay in one
    fold, and training rows dated within gap_days before a fold's first date are
    left out, as the time-based validation split does. Every row must have a date."""
    dates = pd.to_datetime(dates, errors="coerce").reset_index(drop=True)
    unique_dates = np.sort(dates.unique())
    folds = min(folds, len(unique_dates) - 1)
    if folds < 2:
        return []
    gap = pd.Timedelta(days=gap_days or 0)
    splits = []
    for _, test_dates in TimeSeriesSplit(n_splits=folds).split(unique_dates):
        first, last = unique_dates[test_dates[0]], unique_dates[test_dates[-1]]
        train_rows = np.flatnonzero(dates < pd.Timestamp(first) - gap)
        test_rows = np.flatnonzero((dates >= first) & (dates <= last))
        if len(train_rows) >= MIN_ROWS_PER_FOLD and len(test_rows):
            splits.append((train_rows, test_rows))
    return splits


def _limit_rows(
    X: pd.DataFrame, y: pd.Series, baseline: Optional[pd.Series], is_time_based: bool, random_seed: Optional[int]
):
    """At most MAX_ROWS rows: the latest ones for time-based data (rows are in time
    order), else a sample kept in its original order."""
    if len(X) <= MAX_ROWS:
        return X, y, baseline
    if is_time_based:
        keep = np.arange(len(X) - MAX_ROWS, len(X))
    else:
        keep = np.sort(np.random.default_rng(random_seed).choice(len(X), size=MAX_ROWS, replace=False))
    picked = lambda values: values.iloc[keep].reset_index(drop=True)  # noqa: E731
    return picked(X), picked(y), picked(baseline) if baseline is not None else None


def fold_count(row_count: int, max_folds: int = DEFAULT_FOLDS) -> int:
    """How many folds the rows allow (0 when too few rows to score)."""
    folds = min(max_folds, row_count // MIN_ROWS_PER_FOLD)
    return folds if folds >= 2 else 0


def score_by_cross_validation(
    model: Any,
    X: pd.DataFrame,
    y: pd.Series,
    is_classification: bool,
    is_time_based: bool = False,
    random_seed: Optional[int] = None,
    reconstruct_baseline: Optional[pd.Series] = None,
    max_folds: int = DEFAULT_FOLDS,
    row_dates: Optional[pd.Series] = None,
    gap_days: Optional[float] = None,
    fit_seconds: Optional[float] = None,
    seconds_left: Optional[float] = None,
) -> Dict[str, Any]:
    """Cross-validation scores for model on X and y, with how they were made, or the reason they can't be made.

    Args:
        model: The fitted model; only its type and parameters are used.
        X: The training features, as the model was fit on them.
        y: The training target, as the model was fit on it (a ratio when a
            ratio target transform is set).
        is_classification: Whether the target is classes.
        is_time_based: Folds keep the rows' order, so no fold is predicted
            from rows that come after it.
        random_seed: Shuffles the folds of a random split.
        reconstruct_baseline: With a ratio target, each row's baseline: the
            predictions and target are multiplied by it, so the scores are in
            the target's real units, as a validation split's are.
        max_folds: The most folds to use.
        row_dates: For time-based data, each row's date (in the order of X): folds
            follow the dates, so rows sharing a date stay together. A row with no
            date can't be placed in time and is left out.
        gap_days: For time-based data with row_dates, the days of training rows
            left out before each fold, as the validation split's gap.
        fit_seconds: How long fitting the model on every row took, to tell
            whether a fold still fits in the time left.
        seconds_left: What is left of the running task's time limit.

    Returns:
        {"metrics": the same metrics a validation split gives, "scoring": {"method",
        "folds" (the folds scored), and "rows" when only some rows were used},
        "undated_rows": the rows left out for having no date}, or {"reason": why
        there are no scores}. A fold that fails (for example, its training rows
        miss a class the model needs) is left out; fewer than 2 folds scored
        gives no scores.
    """
    X = X.reset_index(drop=True)
    y = pd.Series(np.asarray(y)).reset_index(drop=True)
    baseline = (
        pd.Series(np.asarray(reconstruct_baseline, dtype=float)).reset_index(drop=True)
        if reconstruct_baseline is not None
        else None
    )
    dates = (
        pd.Series(np.asarray(row_dates)).reset_index(drop=True)
        if is_time_based and row_dates is not None and len(row_dates) == len(X)
        else None
    )
    all_rows = len(X)
    undated_rows = 0
    if dates is not None:
        dates = pd.to_datetime(dates, errors="coerce")
        dated = dates.notna()
        undated_rows = int((~dated).sum())
        if undated_rows:
            X, y, dates = (values[dated].reset_index(drop=True) for values in (X, y, dates))
            baseline = baseline[dated].reset_index(drop=True) if baseline is not None else None
        # In date order, so the row cap keeps the latest rows.
        order = np.argsort(dates.to_numpy(), kind="stable")
        X = X.assign(**{_DATE_COLUMN: dates}).iloc[order].reset_index(drop=True)
        y = y.iloc[order].reset_index(drop=True)
        baseline = baseline.iloc[order].reset_index(drop=True) if baseline is not None else None
    X, y, baseline = _limit_rows(X, y, baseline, is_time_based, random_seed)
    if dates is not None:
        dates = X[_DATE_COLUMN]
        X = X.drop(columns=[_DATE_COLUMN])
    folds = fold_count(len(X), max_folds)
    if not folds:
        logger.info("Too few rows (%d) to score the model by cross-validation", len(X))
        return {"reason": TOO_FEW_DATES if undated_rows else TOO_FEW_ROWS}

    predicted_rows: list[np.ndarray] = []
    predictions: list[np.ndarray] = []
    started = time.monotonic()
    budget = TIME_BUDGET_SECONDS
    if seconds_left is not None:
        budget = min(budget, seconds_left - SAVE_RESERVE_SECONDS)
    try:
        if dates is not None:
            splits = _time_folds(dates, folds, gap_days)
            if len(splits) < 2:
                return {"reason": TOO_FEW_DATES}
        else:
            splits = list(_splitter(is_classification, is_time_based, y, folds, random_seed).split(X, y))
    except Exception as split_error:
        logger.warning(f"Could not split the rows for cross-validation: {split_error}")
        return {"reason": FOLDS_FAILED}
    # A running fit can't be stopped, so a fold only starts when it should end in time.
    seconds_per_row = (fit_seconds or 0) / all_rows
    out_of_time = False
    for fold, (train_index, test_index) in enumerate(splits, start=1):
        fold_started = time.monotonic()
        # One fold gives no scores, so the first must leave time for a second.
        needed = max(1, 2 - len(predicted_rows)) * seconds_per_row * len(train_index)
        if fold_started - started + needed > budget:
            logger.info("Cross-validation stopped after %d of %d folds (time budget)", fold - 1, len(splits))
            out_of_time = True
            break
        try:
            fold_model = clone(model)
            fold_model.fit(X.iloc[train_index], y.iloc[train_index])
            fold_predictions = np.asarray(fold_model.predict(X.iloc[test_index]))
        except Exception as fold_error:  # the other folds still score the model
            logger.warning(f"Cross-validation fold {fold} could not be scored: {fold_error}")
            continue
        seconds_per_row = (time.monotonic() - fold_started) / len(train_index)
        predicted_rows.append(test_index)
        predictions.append(fold_predictions)
    if len(predicted_rows) < 2:
        logger.warning("Fewer than 2 cross-validation folds could be scored; the model is not scored")
        return {"reason": OUT_OF_TIME if out_of_time else FOLDS_FAILED}

    rows = np.concatenate(predicted_rows)
    y_pred = np.concatenate(predictions)
    y_true = y.iloc[rows].to_numpy()
    if baseline is not None:
        row_baseline = baseline.iloc[rows].to_numpy()
        y_pred = y_pred * row_baseline
        y_true = y_true * row_baseline
    try:
        metrics = baselines.score_predictions(y_true, y_pred, is_classification)
    except Exception as score_error:
        logger.warning(f"Could not score the cross-validation predictions: {score_error}")
        return {"reason": FOLDS_FAILED}
    scoring: Dict[str, Any] = {"method": CROSS_VALIDATION, "folds": len(predicted_rows)}
    if len(X) < all_rows:
        scoring["rows"] = len(X)
    return {"metrics": metrics, "scoring": scoring, "undated_rows": undated_rows}
