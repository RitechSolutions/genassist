"""
GEN-81 (1.17): every trained model is scored next to a simple baseline on the
same validation rows - same time last week, the training average, or the
most common class.
"""

import uuid

import numpy as np
import pandas as pd
import pytest

from app.modules.workflow.engine.nodes.ml import baselines
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.workflow_state import WorkflowState
from tests.unit.ml_training_fixtures import training_sandbox


@pytest.fixture(autouse=True)
def _training_sandbox(monkeypatch, tmp_path):
    """Training reads and writes under tmp_path, like the other Train Model tests."""
    training_sandbox(monkeypatch, tmp_path)


def _hourly(weeks: int = 4, noise: float = 0.0, seed: int = 0) -> pd.DataFrame:
    """Hourly rows with a weekly pattern: the same hour last week is a strong guess."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2024-01-01", periods=weeks * 7 * 24, freq="h")
    weekly = 100 + 30 * np.sin(2 * np.pi * (dates.dayofweek * 24 + dates.hour) / (7 * 24))
    return pd.DataFrame(
        {
            "date": dates,
            "x": rng.normal(size=len(dates)),
            "target": weekly + rng.normal(scale=noise, size=len(dates)),
        }
    )


class TestScoreBaseline:
    def test_classification_uses_the_most_common_training_class(self):
        result = baselines.score_baseline(
            is_classification=True,
            y_train=pd.Series([0, 1, 1, 1]),
            y_val=pd.Series([1, 0, 1, 1]),
            model_metrics={"accuracy": 0.9},
        )
        assert result["method"] == "most_common_class"
        assert result["label"] == "Most common class"
        assert result["accuracy"] == 0.75
        assert result["improvement"]["text"] == "+15.0 accuracy points vs baseline"

    def test_regression_without_dates_uses_the_training_average(self):
        result = baselines.score_baseline(
            is_classification=False,
            y_train=pd.Series([1.0, 2.0, 3.0]),
            y_val=pd.Series([2.0, 4.0]),
            model_metrics={"rmse": 0.5},
        )
        assert result["method"] == "average"
        assert result["mae"] == 1.0  # predicts 2.0 for both
        assert result["improvement"]["metric"] == "rmse"
        assert result["improvement"]["text"].endswith("lower than baseline")

    def test_same_time_last_week_when_the_dates_give_one(self):
        df = _hourly()
        val_ids = np.arange(len(df) - 7 * 24, len(df))
        result = baselines.score_baseline(
            is_classification=False,
            y_train=df["target"].iloc[: -7 * 24],
            y_val=df["target"].iloc[-7 * 24:],
            model_metrics={"rmse": 1.0},
            full_target=df["target"],
            row_dates=df["date"],
            val_row_ids=val_ids,
        )
        assert result["method"] == "same_time_last_week"
        assert result["rmse"] == pytest.approx(0.0, abs=1e-9)  # an exact weekly pattern
        assert result["improvement"] is None  # a perfect baseline can't be improved on

    def test_a_validation_window_longer_than_a_week_reaches_back_to_training_weeks(self):
        """Daily rows, the default 20% validation (28 days): rows more than a week
        past the training rows take the same weekday from the last training week."""
        dates = pd.date_range("2024-01-01", periods=140, freq="D")
        target = pd.Series(100 + 10 * dates.dayofweek.to_numpy(dtype=float))
        val_ids = np.arange(112, 140)
        result = baselines.score_baseline(
            is_classification=False,
            y_train=target.iloc[:112],
            y_val=target.iloc[112:],
            model_metrics={"rmse": 1.0},
            full_target=target,
            row_dates=pd.Series(dates),
            val_row_ids=val_ids,
            train_row_ids=np.arange(112),
        )
        assert result["method"] == "same_time_last_week"
        assert result["rmse"] == pytest.approx(0.0, abs=1e-9)  # every weekday found

    def test_a_gap_of_a_week_or_more_still_finds_the_last_training_weeks(self):
        dates = pd.date_range("2024-01-01", periods=140, freq="D")
        target = pd.Series(dates.dayofweek.to_numpy(dtype=float))
        train_ids = np.arange(100)  # 12 days of gap before validation
        val_ids = np.arange(112, 140)
        found = baselines.same_time_last_week(target.reindex(train_ids), pd.Series(dates), val_ids)
        assert not np.isnan(found).any()
        assert (found == target.iloc[112:].to_numpy()).all()

    def test_shared_timestamps_fall_back_to_the_average(self):
        df = _hourly(weeks=2)
        doubled = pd.concat([df, df], ignore_index=True)  # e.g. two stores per hour
        val_ids = np.arange(len(doubled) - 24, len(doubled))
        result = baselines.score_baseline(
            is_classification=False,
            y_train=doubled["target"].iloc[:-24],
            y_val=doubled["target"].iloc[-24:],
            model_metrics={"rmse": 1.0},
            full_target=doubled["target"],
            row_dates=doubled["date"],
            val_row_ids=val_ids,
        )
        assert result["method"] == "average"

    def test_too_few_rows_a_week_back_fall_back_to_the_average(self):
        df = _hourly(weeks=1)  # validation rows have no week before them
        val_ids = np.arange(len(df) - 24, len(df))
        result = baselines.score_baseline(
            is_classification=False,
            y_train=df["target"].iloc[:-24],
            y_val=df["target"].iloc[-24:],
            model_metrics={"rmse": 1.0},
            full_target=df["target"],
            row_dates=df["date"],
            val_row_ids=val_ids,
        )
        assert result["method"] == "average"

    def test_nothing_to_score_without_validation_rows(self):
        assert baselines.score_baseline(
            is_classification=False, y_train=pd.Series([1.0]), y_val=pd.Series([], dtype=float), model_metrics={}
        ) is None

    def test_date_range_is_first_and_last_date_of_the_rows(self):
        dates = pd.Series(pd.to_datetime(["2024-03-01", "2024-01-05", "2024-02-10 13:30"], format="mixed"))
        assert baselines.date_range(dates, np.array([0, 1])) == {"start": "2024-01-05", "end": "2024-03-01"}
        assert baselines.date_range(dates, np.array([2])) == {
            "start": "2024-02-10T13:30:00",
            "end": "2024-02-10T13:30:00",
        }
        assert baselines.date_range(None, np.array([0])) is None


async def _train(tmp_path, df: pd.DataFrame, **config):
    csv_path = tmp_path / f"baseline_{uuid.uuid4().hex[:8]}.csv"
    df.to_csv(csv_path, index=False)
    node = TrainModelNode(node_id=str(uuid.uuid4()), node_config={}, state=WorkflowState(workflow={}))
    return await node.process(
        {
            "name": f"baseline-{uuid.uuid4().hex[:8]}",
            "fileUrl": str(csv_path),
            "targetColumn": "target",
            "featureColumns": ["x"],
            "validationSplit": 0.25,
            **config,
        }
    )


@pytest.mark.asyncio
async def test_time_split_model_is_scored_against_same_time_last_week(tmp_path):
    df = _hourly(weeks=4, noise=2.0)
    result = await _train(
        tmp_path, df, modelType="linear_regression", taskType="regression",
        splitMethod="time_based", dateColumn="date",
    )
    baseline = result["baseline"]
    assert baseline["method"] == "same_time_last_week"
    # x is noise, so the model can't beat last week's value
    assert baseline["rmse"] < result["metrics"]["rmse"]
    assert baseline["improvement"]["text"].endswith("higher than baseline")
    assert result["date_ranges"]["training"]["start"] == "2024-01-01"
    assert result["date_ranges"]["validation"]["end"] == "2024-01-28T23:00:00"
    assert result["date_ranges"]["training"]["end"] < result["date_ranges"]["validation"]["start"]


@pytest.mark.asyncio
async def test_baseline_uses_the_rows_left_after_outlier_removal(tmp_path):
    df = _hourly(weeks=4, noise=2.0)
    df.loc[[10, 20, 30], "x"] = 1000  # training outliers, removed
    result = await _train(
        tmp_path, df, modelType="linear_regression", taskType="regression",
        splitMethod="time_based", dateColumn="date",
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
    )
    assert result["baseline"]["method"] == "same_time_last_week"
    assert result["validation_samples"] == 168


@pytest.mark.asyncio
async def test_random_split_classification_uses_the_most_common_class(tmp_path):
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"x": rng.normal(size=200)})
    df["target"] = np.where(df["x"] > 0.5, "yes", "no")
    result = await _train(tmp_path, df, modelType="random_forest", taskType="classification")
    assert result["baseline"]["method"] == "most_common_class"
    assert result["baseline"]["accuracy"] < result["metrics"]["accuracy"]
    assert result["baseline"]["improvement"]["kind"] == "points"
    assert "date_ranges" not in result


def test_stored_training_metrics_keep_the_baseline():
    from app.services.ml_models import normalize_training_metrics

    stored = normalize_training_metrics(
        {
            "rmse": np.float64(4.0),
            "notes": "dropped",
            "baseline": {
                "method": "same_time_last_week",
                "label": "Same time last week",
                "rmse": 6.0,
                "r2_score": float("nan"),
                "improvement": {"metric": "rmse", "value": 0.33},
            },
        }
    )
    assert stored == {
        "rmse": 4.0,
        "baseline": {"method": "same_time_last_week", "label": "Same time last week", "rmse": 6.0},
    }
    assert normalize_training_metrics({"rmse": 1.0, "baseline": "x"}) == {"rmse": 1.0}
