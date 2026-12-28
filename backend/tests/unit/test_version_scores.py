"""Every training run stores scores on its version: from the validation split
when there is one, by cross-validation on the training rows when there isn't,
for regression and classification alike. A version with no scores says why.
"""

import uuid

import numpy as np
import pandas as pd
import pytest

from app.modules.workflow.engine.nodes.ml import cross_validation
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.workflow_state import WorkflowState
from app.services.ml_model_versions import score_note
from app.services.ml_models import normalize_training_metrics
from tests.unit.ml_training_fixtures import training_sandbox


@pytest.fixture(autouse=True)
def _training_sandbox(monkeypatch, tmp_path):
    training_sandbox(monkeypatch, tmp_path)


@pytest.fixture
def registered(monkeypatch):
    """The training_metrics each run registers its model with."""
    calls: list[dict] = []

    async def capture(self, **kwargs):
        calls.append(kwargs["training_metrics"])
        return None, None, None, []

    monkeypatch.setattr(TrainModelNode, "_register_trained_model", capture)
    return calls


def _regression_rows(rows: int = 80) -> pd.DataFrame:
    rng = np.random.default_rng(7)
    df = pd.DataFrame({"x": rng.normal(size=rows), "z": rng.normal(size=rows)})
    df["target"] = 3 * df["x"] - df["z"] + rng.normal(scale=0.1, size=rows)
    return df


def _classification_rows(rows: int = 90) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    df = pd.DataFrame({"x": rng.normal(size=rows), "z": rng.normal(size=rows)})
    df["target"] = np.where(df["x"] + df["z"] > 0, "yes", "no")
    return df


async def _train(tmp_path, df, **config):
    path = tmp_path / f"scores_{uuid.uuid4().hex[:8]}.csv"
    df.to_csv(path, index=False)
    node = TrainModelNode(node_id=str(uuid.uuid4()), node_config={}, state=WorkflowState(workflow={}))
    return await node.process(
        {
            "name": f"scores-{uuid.uuid4().hex[:8]}",
            "modelType": "linear_regression",
            "taskType": "regression",
            "fileUrl": str(path),
            "targetColumn": "target",
            "featureColumns": ["x", "z"],
            "validationSplit": 0.2,
            **config,
        }
    )


@pytest.mark.asyncio
async def test_a_validation_split_run_stores_its_scores_and_says_how(tmp_path, registered):
    result = await _train(tmp_path, _regression_rows())

    assert result["scoring"] == {"method": "validation_split"}
    stored = registered[0]
    assert stored["scoring"] == {"method": "validation_split"}
    assert stored["r2_score"] > 0.9
    assert {"mse", "rmse", "mae", "r2_score"} <= stored.keys()


@pytest.mark.asyncio
async def test_a_run_with_no_validation_split_is_scored_by_cross_validation(tmp_path, registered):
    result = await _train(tmp_path, _regression_rows(), validationSplit=0)

    assert result["validation_samples"] == 0
    assert result["scoring"] == {"method": "cross_validation", "folds": 5}
    assert result["metrics"]["r2_score"] > 0.9
    stored = registered[0]
    assert stored["scoring"] == {"method": "cross_validation", "folds": 5}
    assert stored["r2_score"] == result["metrics"]["r2_score"]
    assert any("5-fold cross-validation" in warning for warning in result["warnings"])
    assert result["recipe"]["split"]["scored_by"] == {"method": "cross_validation", "folds": 5}


@pytest.mark.asyncio
async def test_a_tuned_run_with_no_split_says_its_scores_come_from_the_rows_it_was_tuned_on(tmp_path, registered):
    result = await _train(
        tmp_path, _regression_rows(), validationSplit=0, modelType="random_forest",
        modelParameters={"n_estimators": 10},
        hyperparameterOptimization="random_search", optimizationConfig={"nIter": 2, "cvFolds": 2},
    )

    assert result["scoring"] == {"method": "cross_validation", "folds": 5, "tuned": True}
    assert registered[0]["scoring"] == {"method": "cross_validation", "folds": 5, "tuned": True}
    assert any("the same rows its parameters were tuned on" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_a_classification_run_with_no_split_stores_the_same_kind_of_scores(tmp_path, registered):
    result = await _train(
        tmp_path,
        _classification_rows(),
        modelType="logistic_regression",
        taskType="classification",
        validationSplit=0,
    )

    stored = registered[0]
    assert stored["scoring"] == {"method": "cross_validation", "folds": 5}
    assert {"accuracy", "precision", "recall", "f1_score"} <= stored.keys()
    assert stored["accuracy"] > 0.8
    assert result["metrics"]["accuracy"] == stored["accuracy"]


@pytest.mark.asyncio
async def test_a_time_based_run_with_no_split_never_scores_a_row_from_later_rows(tmp_path, registered):
    df = _regression_rows(60)
    df["date"] = pd.date_range("2025-01-01", periods=len(df), freq="D").strftime("%Y-%m-%d")

    result = await _train(tmp_path, df, dateColumn="date", splitMethod="time_based", validationSplit=0)

    assert result["scoring"] == {"method": "cross_validation", "folds": 5}
    assert registered[0]["r2_score"] > 0.9


@pytest.mark.asyncio
async def test_too_few_rows_to_cross_validate_leaves_the_version_unscored_with_a_warning(tmp_path, registered):
    result = await _train(tmp_path, _regression_rows(3), validationSplit=0)

    assert result["metrics"] == {}
    assert "scoring" not in result
    assert registered[0] == {}
    assert any("too few training rows" in warning for warning in result["warnings"])


def test_cross_validation_scores_a_ratio_target_in_real_units():
    from sklearn.linear_model import LinearRegression

    rng = np.random.default_rng(5)
    X = pd.DataFrame({"x": rng.uniform(1, 2, size=50)})
    baseline = pd.Series(rng.uniform(100, 200, size=50))
    ratio = 0.5 * X["x"]
    model = LinearRegression().fit(X, ratio)

    scored = cross_validation.score_by_cross_validation(
        model, X, ratio, is_classification=False, random_seed=1, reconstruct_baseline=baseline
    )

    # Real units: an MAE in the size of the baseline, not of the ratio.
    real_target = ratio * baseline
    assert scored["metrics"]["r2_score"] > 0.99
    assert scored["metrics"]["mae"] < 0.01 * float(real_target.mean())
    assert scored["scoring"] == {"method": "cross_validation", "folds": 5}


class _FailsWithoutEveryClass:
    """A classifier that, like XGBoost, refuses training rows missing a class."""

    def __init__(self, classes=3):
        self.classes = classes

    def get_params(self, deep=True):
        return {"classes": self.classes}

    def set_params(self, **params):
        self.classes = params.get("classes", self.classes)
        return self

    def fit(self, X, y):
        if len(set(y)) < self.classes:
            raise ValueError("Invalid classes inferred from unique values of `y`")
        self.majority_ = pd.Series(y).mode()[0]
        return self

    def predict(self, X):
        return np.full(len(X), self.majority_)


def test_a_fold_that_fails_is_left_out_and_the_others_still_score():
    # Class 2 has a single row, so the folds aren't stratified and the fold
    # that holds it out of training fails, as XGBoost does.
    y = pd.Series([0] * 30 + [1] * 30 + [2])
    X = pd.DataFrame({"x": np.arange(len(y), dtype=float)})

    scored = cross_validation.score_by_cross_validation(
        _FailsWithoutEveryClass(), X, y, is_classification=True, random_seed=0
    )

    assert scored is not None
    assert scored["scoring"]["folds"] == 4
    assert "accuracy" in scored["metrics"]


class _RecordsFolds:
    """A model that records the rows each fold trains on and predicts."""

    def __init__(self, seen=None):
        self.seen = seen if seen is not None else []

    def get_params(self, deep=False):
        return {"seen": self.seen}

    def set_params(self, **params):
        self.seen = params["seen"]
        return self

    def fit(self, X, y):
        self.train_days = set(X["day"])
        return self

    def predict(self, X):
        self.seen.append((self.train_days, set(X["day"])))
        return np.zeros(len(X))


def test_time_folds_keep_shared_dates_together_and_leave_the_gap_out():
    # Two series per day, 30 days: every date is shared by two rows.
    days = np.repeat(np.arange(30), 2)
    X = pd.DataFrame({"day": days.astype(float)})
    y = pd.Series(np.arange(len(X), dtype=float))
    dates = pd.Series(pd.Timestamp("2025-01-01") + pd.to_timedelta(days, unit="D"))
    seen: list = []

    scored = cross_validation.score_by_cross_validation(
        _RecordsFolds(seen), X, y, is_classification=False, is_time_based=True, row_dates=dates, gap_days=3
    )

    assert scored["scoring"]["folds"] == 5
    for train_days, test_days in seen:
        # No date is on both sides, and the 3 days before each fold are left out.
        assert max(train_days) < min(test_days) - 3


@pytest.mark.asyncio
async def test_a_run_whose_folds_all_fail_says_so_and_not_that_it_had_too_few_rows(tmp_path, registered, monkeypatch):
    monkeypatch.setattr(cross_validation, "score_by_cross_validation", lambda *args, **kwargs: {"reason": cross_validation.FOLDS_FAILED}
    )

    result = await _train(tmp_path, _regression_rows(), validationSplit=0)

    assert "scoring" not in result
    assert any("couldn't be scored by cross-validation" in warning for warning in result["warnings"])
    assert not any("too few training rows" in warning for warning in result["warnings"])


def test_an_alert_says_when_scores_come_from_cross_validation():
    from app.services.ml_run_alerts import format_scores

    assert format_scores({"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5}}) == (
        "r2_score 0.9 (by cross-validation)"
    )
    assert format_scores({"r2_score": 0.9, "scoring": {"method": "validation_split"}}) == "r2_score 0.9"
    assert format_scores({"scoring": {"method": "cross_validation"}}) == "not scored"


def test_small_classes_still_get_stratified_folds():
    from sklearn.model_selection import StratifiedKFold

    splitter = cross_validation._splitter(True, False, pd.Series([0] * 40 + [1] * 3), 5, 0)
    assert isinstance(splitter, StratifiedKFold)
    assert splitter.n_splits == 3


def test_only_a_capped_number_of_rows_is_cross_validated(monkeypatch):
    from sklearn.linear_model import LinearRegression

    monkeypatch.setattr(cross_validation, "MAX_ROWS", 50)
    X = pd.DataFrame({"x": np.arange(200, dtype=float)})
    y = 2 * X["x"]

    scored = cross_validation.score_by_cross_validation(
        LinearRegression().fit(X, y), X, y, is_classification=False, random_seed=0
    )

    assert scored["scoring"] == {"method": "cross_validation", "folds": 5, "rows": 50}


def test_no_fold_starts_after_the_time_budget(monkeypatch):
    from sklearn.linear_model import LinearRegression

    monkeypatch.setattr(cross_validation, "TIME_BUDGET_SECONDS", -1)
    X = pd.DataFrame({"x": np.arange(50, dtype=float)})
    y = 2 * X["x"]

    scored = cross_validation.score_by_cross_validation(LinearRegression(), X, y, is_classification=False)
    assert scored == {"reason": cross_validation.OUT_OF_TIME}


@pytest.mark.parametrize(
    ("fit_seconds", "seconds_left", "scores"),
    [
        (1, None, True),  # outside a task
        (200, 7200, True),
        (400, 7200, False),  # two folds take longer than the budget
        (100, 420, False),  # not enough left once saving has its share
        (0.01, 200, False),  # only the time saving needs is left
    ],
)
def test_no_fold_starts_that_would_not_end_in_time(fit_seconds, seconds_left, scores):
    from sklearn.linear_model import LinearRegression

    X = pd.DataFrame({"x": np.arange(50, dtype=float)})
    scored = cross_validation.score_by_cross_validation(
        LinearRegression(), X, 2 * X["x"], is_classification=False, fit_seconds=fit_seconds, seconds_left=seconds_left
    )
    assert ("metrics" in scored) is scores
    assert scores or scored["reason"] == cross_validation.OUT_OF_TIME


def test_a_task_with_a_time_limit_tells_what_is_left_of_it():
    from app.core.utils.task_deadline import seconds_left
    from app.tasks.base import run_async_in_celery

    async def left():
        return seconds_left()

    assert 50 < run_async_in_celery(left(), timeout=60) <= 60
    assert run_async_in_celery(left()) is None
    assert seconds_left() is None


def test_rows_with_no_date_are_left_out_and_the_gap_still_applies():
    days = np.arange(60)
    X = pd.DataFrame({"day": days.astype(float)})
    dates = pd.Series(pd.Timestamp("2025-01-01") + pd.to_timedelta(days, unit="D"))
    dates[[5, 30, 59]] = pd.NaT
    seen: list = []

    scored = cross_validation.score_by_cross_validation(
        _RecordsFolds(seen), X, pd.Series(days, dtype=float), is_classification=False, is_time_based=True,
        row_dates=dates, gap_days=3,
    )

    assert scored["scoring"] == {"method": "cross_validation", "folds": 5, "rows": 57}
    assert scored["undated_rows"] == 3
    for train_days, test_days in seen:
        assert max(train_days) < min(test_days) - 3
        assert not {5, 30, 59} & (train_days | test_days)


@pytest.mark.parametrize("gap_days", [0, 100])
def test_too_few_dates_is_told_apart_from_failed_folds(gap_days):
    from sklearn.linear_model import LinearRegression

    days = np.arange(60) % (2 if gap_days == 0 else 30)
    X = pd.DataFrame({"x": np.arange(60, dtype=float)})
    scored = cross_validation.score_by_cross_validation(
        LinearRegression(), X, X["x"], is_classification=False, is_time_based=True, gap_days=gap_days,
        row_dates=pd.Series(pd.Timestamp("2025-01-01") + pd.to_timedelta(days, unit="D")),
    )
    assert scored == {"reason": cross_validation.TOO_FEW_DATES}


@pytest.mark.asyncio
async def test_the_warning_says_that_removed_outliers_and_undated_rows_were_not_scored(tmp_path, registered):
    df = _regression_rows()
    df.loc[3, "x"] = 500.0
    remove = [{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}]

    result = await _train(tmp_path, df, validationSplit=0, outlierHandling=remove)

    (warning,) = [w for w in result["warnings"] if "cross-validation" in w]
    assert "removed as outliers weren't scored" in warning


def test_fold_count_uses_fewer_folds_for_few_rows():
    assert cross_validation.fold_count(100) == 5
    assert cross_validation.fold_count(6) == 3
    assert cross_validation.fold_count(3) == 0


def test_the_scoring_method_is_kept_when_metrics_are_stored():
    stored = normalize_training_metrics(
        {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5, "extra": "x"}}
    )
    assert stored == {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5}}


def test_a_tuned_cross_validation_is_kept_only_as_true():
    assert normalize_training_metrics(
        {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5, "tuned": True}}
    )["scoring"] == {"method": "cross_validation", "folds": 5, "tuned": True}
    assert normalize_training_metrics(
        {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5, "tuned": "yes"}}
    )["scoring"] == {"method": "cross_validation", "folds": 5}


def test_a_scoring_method_with_no_scores_is_not_kept():
    assert normalize_training_metrics({"scoring": {"method": "cross_validation", "folds": 5}}) == {}


@pytest.mark.parametrize(
    ("metrics", "source", "note"),
    [
        ({"r2_score": 0.9, "scoring": {"method": "validation_split"}}, "training", None),
        ({"r2_score": 0.9}, "training", None),
        (
            {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 4}},
            "training",
            "Scored by 4-fold cross-validation (no validation split)",
        ),
        (
            {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5, "rows": 20000}},
            "training",
            "Scored by 5-fold cross-validation on 20,000 of the training rows (no validation split)",
        ),
        (
            {"r2_score": 0.9, "scoring": {"method": "cross_validation", "folds": 5, "tuned": True}},
            "training",
            "Scored by 5-fold cross-validation, the rows its parameters were tuned on (no validation split)",
        ),
        (None, "upload", "Uploaded, not scored"),
        ({}, "training", "Not scored: the training run couldn't score it (its warnings say why)"),
        (None, "edit", "Not scored: changed in the form, not trained"),
    ],
)
def test_a_version_says_how_it_was_scored_or_why_it_was_not(metrics, source, note):
    assert score_note(metrics, source) == note
