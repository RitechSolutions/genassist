"""Scores for a model trained with no validation split.

With no validation rows there is nothing held out to score the model on, so
its version would be saved with no scores. Cross-validation scores it instead:
the training rows are split into folds, a copy of the model (same type and
parameters) is fit on the other folds and predicts each one, and the pooled
out-of-fold predictions are scored the same way a validation split is. The
model that is saved is still the one fit on every row.

The preparation steps (outlier bounds, missing-value fills, encoding, derived
features, scaling) are fit again inside each fold, on that fold's training rows
only, so a scored row never influences how it was prepared. The stored scoring
method says how the scores were made, so they are not mistaken for
validation-split scores; "prepared_per_fold" tells them from older scores, whose
preparation was fit once on every training row.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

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
TIME_BUDGET_SECONDS = 600
# The model is saved after it is scored, so scoring leaves this much of the
# task's time limit for that.
SAVE_RESERVE_SECONDS = 300

# Why a model has no cross-validation scores, as told in the run's warnings.
TOO_FEW_ROWS = "there are too few training rows"
TOO_FEW_DATES = "the training rows have too few different dates for time-ordered folds (after any gap)"
OUT_OF_TIME = "training folds of this model would take too long"
FOLDS_FAILED = "its folds failed; the training log says why"


@dataclass
class Fold:
    """One fold's rows, ready for the model. With a ratio target, y_train is the
    ratio, y_test the real target, and baseline_test turns predictions into it."""

    X_train: pd.DataFrame
    y_train: pd.Series
    X_test: pd.DataFrame
    y_test: pd.Series
    baseline_test: Optional[pd.Series] = None
    # Held-out rows left out because a preparation step can't take them.
    left_out_rows: int = 0
    # The held-out rows' positions in the data that was split; test_rows when None.
    positions: Optional[np.ndarray] = None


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


def _limit_rows(rows: np.ndarray, size: int, is_time_based: bool, random_seed: Optional[int]) -> np.ndarray:
    """At most size of the rows: the latest ones for time-based data (rows are in
    time order), else a sample kept in its original order."""
    if len(rows) <= size:
        return rows
    if is_time_based:
        return rows[len(rows) - size:]
    return rows[np.sort(np.random.default_rng(random_seed).choice(len(rows), size=size, replace=False))]


def _place_removed_rows(
    splits: list, kept: np.ndarray, removed: np.ndarray, when: Optional[np.ndarray], gap: Any, random_seed: Optional[int]
) -> list:
    """The folds (positions in kept) as row positions, with the rows the model
    wasn't fit on added to them: by time when `when` gives every row's time, else
    spread evenly. They don't decide where the folds are, as most of them are
    dropped again when a fold is prepared."""
    splits = [(kept[train], kept[test]) for train, test in splits]
    if not len(removed):
        return splits
    if when is None:
        fold_of = np.random.default_rng(random_seed).permutation(len(removed)) % len(splits)
    placed = []
    for fold, (train, test) in enumerate(splits):
        if when is None:
            in_test = fold_of == fold
            in_train = ~in_test
        else:
            first = when[test].min()
            in_train = when[removed] < first - gap
            in_test = when[removed] >= first
            if fold + 1 < len(splits):
                in_test &= when[removed] < when[splits[fold + 1][1]].min()
        placed.append(
            (np.sort(np.concatenate([train, removed[in_train]])), np.sort(np.concatenate([test, removed[in_test]])))
        )
    return placed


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
    prepare_fold: Optional[Callable[[np.ndarray, np.ndarray], Fold]] = None,
    usable_rows: Optional[np.ndarray] = None,
    max_folds: int = DEFAULT_FOLDS,
    row_dates: Optional[pd.Series] = None,
    gap_days: Optional[float] = None,
    fit_seconds: Optional[float] = None,
    seconds_left: Optional[float] = None,
) -> Dict[str, Any]:
    """Cross-validation scores for model on X and y, with how they were made, or the reason they can't be made.

    Args:
        model: The fitted model; only its type and parameters are used.
        X: The training features, before any preparation step.
        y: The training target (class codes for classes).
        is_classification: Whether the target is classes.
        is_time_based: Folds keep the rows' order, so no fold is predicted
            from rows that come after it.
        random_seed: Shuffles the folds of a random split.
        prepare_fold: Prepares one fold: given the positions in X of its training
            and held-out rows, fits every preparation step on the training rows
            and returns both as the model takes them. Without it, X and y are
            used as they are.
        usable_rows: Which rows of X the model was fit on, when a preparation step
            removed some: the folds are made from these, and the others are then
            added to them for prepare_fold to handle.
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
        "folds" (the folds scored), "rows" when only some of the rows the model
        was fit on were used, and
        "prepared_per_fold" with prepare_fold},
        "undated_rows": the rows the model was fit on that were left out for
        having no date, "left_out_rows": the held-out rows a preparation step
        couldn't take, "scored": the pooled predictions behind the metrics, with
        each one's position in X}, or {"reason": why
        there are no scores}. A fold that fails (for example, its training rows
        miss a class the model needs, or a step can't be fit on them) is left
        out; fewer than 2 folds scored gives no scores.
    """
    X = X.reset_index(drop=True)
    y = pd.Series(np.asarray(y)).reset_index(drop=True)
    dates = (
        pd.to_datetime(pd.Series(np.asarray(row_dates)), errors="coerce")
        if is_time_based and row_dates is not None and len(row_dates) == len(X)
        else None
    )
    all_rows = len(X)
    usable = np.ones(all_rows, dtype=bool) if usable_rows is None else np.asarray(usable_rows, dtype=bool)
    undated_rows = 0
    # The positions in X of the rows that can be scored, for time-based data in time order.
    order = np.arange(all_rows)
    if dates is not None:
        undated_rows = int((dates.isna().to_numpy() & usable).sum())
        order = order[dates.notna().to_numpy()]
        order = order[np.argsort(dates.iloc[order].to_numpy(), kind="stable")]
    # Positions in order from here: the rows the model was fit on, and the others.
    kept, removed = np.flatnonzero(usable[order]), np.flatnonzero(~usable[order])
    share = min(1.0, MAX_ROWS / max(1, len(kept)))
    kept = _limit_rows(kept, MAX_ROWS, is_time_based, random_seed)
    if share < 1 and is_time_based:
        removed = removed[removed > kept[0]]
    removed = _limit_rows(removed, int(share * len(removed)) if not is_time_based else MAX_ROWS, is_time_based, random_seed)
    folds = fold_count(len(kept), max_folds)
    if not folds:
        logger.info("Too few rows (%d) to score the model by cross-validation", len(kept))
        return {"reason": TOO_FEW_DATES if undated_rows else TOO_FEW_ROWS}

    targets: list[np.ndarray] = []
    predictions: list[np.ndarray] = []
    positions: list[np.ndarray] = []
    left_out_rows = 0
    started = time.monotonic()
    budget = TIME_BUDGET_SECONDS
    if seconds_left is not None:
        budget = min(budget, seconds_left - SAVE_RESERVE_SECONDS)
    try:
        if dates is not None:
            splits = _time_folds(dates.iloc[order[kept]], folds, gap_days)
            if len(splits) < 2:
                return {"reason": TOO_FEW_DATES}
            when, gap = dates.iloc[order].to_numpy(), np.timedelta64(pd.Timedelta(days=gap_days or 0))
        else:
            y_kept = y.iloc[order[kept]]
            splitter = _splitter(is_classification, is_time_based, y_kept, folds, random_seed)
            splits = list(splitter.split(kept, y_kept))
            when, gap = (np.arange(len(order)), 0) if is_time_based else (None, 0)
        splits = _place_removed_rows(splits, kept, removed, when, gap, random_seed)
    except Exception as split_error:
        logger.warning(f"Could not split the rows for cross-validation: {split_error}")
        return {"reason": FOLDS_FAILED}
    # A running fit can't be stopped, so a fold only starts when it should end in time.
    seconds_per_row = (fit_seconds or 0) / all_rows
    out_of_time = False
    for fold, (train_index, test_index) in enumerate(splits, start=1):
        fold_started = time.monotonic()
        # One fold gives no scores, so the first must leave time for a second.
        needed = max(1, 2 - len(targets)) * seconds_per_row * len(train_index)
        if fold_started - started + needed > budget:
            logger.info("Cross-validation stopped after %d of %d folds (time budget)", fold - 1, len(splits))
            out_of_time = True
            break
        try:
            train_rows, test_rows = order[train_index], order[test_index]
            data = (
                prepare_fold(train_rows, test_rows)
                if prepare_fold is not None
                else Fold(X.iloc[train_rows], y.iloc[train_rows], X.iloc[test_rows], y.iloc[test_rows])
            )
            if not len(data.X_test):
                logger.warning(f"Cross-validation fold {fold} has no rows left to score")
                continue
            fold_model = clone(model)
            fold_model.fit(data.X_train, data.y_train)
            fold_predictions = np.asarray(fold_model.predict(data.X_test))
            if data.baseline_test is not None:
                # A ratio target: back to the target's real units, as a validation split's scores.
                fold_predictions = fold_predictions * data.baseline_test.to_numpy()
        except Exception as fold_error:  # the other folds still score the model
            # An AppException's text is only its key.
            problem = getattr(fold_error, "error_detail", None) or fold_error
            logger.warning(f"Cross-validation fold {fold} could not be scored: {problem}")
            continue
        seconds_per_row = (time.monotonic() - fold_started) / len(train_index)
        targets.append(np.asarray(data.y_test))
        predictions.append(fold_predictions)
        positions.append(test_rows if data.positions is None else np.asarray(data.positions))
        left_out_rows += data.left_out_rows
    if len(targets) < 2:
        logger.warning("Fewer than 2 cross-validation folds could be scored; the model is not scored")
        return {"reason": OUT_OF_TIME if out_of_time else FOLDS_FAILED}

    try:
        actual, predicted = np.concatenate(targets), np.concatenate(predictions)
        metrics = baselines.score_predictions(actual, predicted, is_classification)
    except Exception as score_error:
        logger.warning(f"Could not score the cross-validation predictions: {score_error}")
        return {"reason": FOLDS_FAILED}
    scoring: Dict[str, Any] = {"method": CROSS_VALIDATION, "folds": len(targets)}
    if len(kept) < usable.sum():
        scoring["rows"] = len(kept)
    if prepare_fold is not None:
        scoring["prepared_per_fold"] = True
    return {
        "metrics": metrics,
        "scoring": scoring,
        "undated_rows": undated_rows,
        "left_out_rows": left_out_rows,
        "scored": {"positions": np.concatenate(positions), "actual": actual, "predicted": predicted},
    }
