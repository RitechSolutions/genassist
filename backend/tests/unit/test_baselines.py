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


def _hourly(weeks: int = 4, noise: float = 0.0, seed: int = 0, growth_per_week: float = 0.0) -> pd.DataFrame:
    """Hourly rows with a weekly pattern: the same hour last week is a strong
    guess. growth_per_week adds a steady upward trend."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2024-01-01", periods=weeks * 7 * 24, freq="h")
    weekly = 100 + 30 * np.sin(2 * np.pi * (dates.dayofweek * 24 + dates.hour) / (7 * 24))
    weekly = weekly + growth_per_week * np.arange(len(dates)) / (7 * 24)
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

    def test_a_validation_window_longer_than_a_week_uses_last_weeks_actual_value(self):
        """GEN-164: hourly rows growing steadily, ten weeks of validation. Every
        row is predicted with the actual value exactly 7 days earlier, from
        training and validation rows alike - not the last training week repeated."""
        df = _hourly(weeks=30, noise=2.0, growth_per_week=5.0)
        week = 7 * 24
        cut = len(df) - 10 * week
        val_ids = np.arange(cut, len(df))
        result = baselines.score_baseline(
            is_classification=False,
            y_train=df["target"].iloc[:cut],
            y_val=df["target"].iloc[cut:],
            model_metrics={"rmse": 1.0},
            full_target=df["target"],
            row_dates=df["date"],
            val_row_ids=val_ids,
        )
        week_before = df["target"].to_numpy()[val_ids - week]
        assert result["method"] == "same_time_last_week"
        assert result["label"] == "Same time last week"
        assert result["mae"] == pytest.approx(np.mean(np.abs(df["target"].to_numpy()[val_ids] - week_before)))
        repeated = df["target"].to_numpy()[cut - week + (np.arange(len(val_ids)) % week)]
        assert result["mae"] < np.mean(np.abs(df["target"].to_numpy()[val_ids] - repeated)) / 2

    def test_a_hole_in_the_data_is_left_empty_not_filled_from_an_older_week(self):
        """Only y(t - 7 days) counts: where that day has no value, the row gets
        NaN (and later the training average), never the value two weeks back."""
        dates = pd.date_range("2024-01-01", periods=140, freq="D")
        target = pd.Series(np.arange(140, dtype=float))
        known = target.drop(index=[105, 106])  # two days missing, a week before rows 112-113
        val_ids = np.arange(112, 140)
        found = baselines.same_time_last_week(known, pd.Series(dates), val_ids)
        assert np.isnan(found[:2]).all()
        assert (found[2:] == target.iloc[114:140].to_numpy() - 7).all()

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
        assert result["reason"] == baselines.REASON_SHARED_TIMESTAMPS

    def test_with_a_group_column_each_series_is_matched_with_its_own_last_week(self):
        # GEN-165: two locations per hour, on very different levels. Matched
        # within each location, last week's value is exact.
        a, b = _hourly(weeks=2), _hourly(weeks=2)
        b["target"] += 200
        both = pd.concat([a.assign(location="A"), b.assign(location="B")], ignore_index=True)
        both = both.sort_values(["date", "location"], ignore_index=True)
        val_ids = np.arange(len(both) - 48, len(both))  # the last day, both locations
        result = baselines.score_baseline(
            is_classification=False,
            y_train=both["target"].iloc[:-48],
            y_val=both["target"].iloc[-48:],
            model_metrics={"rmse": 1.0},
            full_target=both["target"],
            row_dates=both["date"],
            val_row_ids=val_ids,
            row_groups=both["location"],
        )
        assert result["method"] == "same_time_last_week"
        assert result["rmse"] == pytest.approx(0.0)
        assert "reason" not in result

    def test_a_timestamp_shared_within_a_group_still_falls_back_with_its_reason(self):
        df = _hourly(weeks=2)
        doubled = pd.concat([df, df], ignore_index=True).assign(location="A")
        val_ids = np.arange(len(doubled) - 24, len(doubled))
        result = baselines.score_baseline(
            is_classification=False,
            y_train=doubled["target"].iloc[:-24],
            y_val=doubled["target"].iloc[-24:],
            model_metrics={"rmse": 1.0},
            full_target=doubled["target"],
            row_dates=doubled["date"],
            val_row_ids=val_ids,
            row_groups=doubled["location"],
        )
        assert result["method"] == "average"
        assert result["reason"] == baselines.REASON_SHARED_TIMESTAMPS_IN_GROUP

    def test_one_repeated_hour_leaves_only_that_hour_without_a_value(self):
        """A duplicated record or a repeated daylight-saving hour doesn't switch
        the whole baseline to the average: only the ambiguous hour is unknown."""
        df = _hourly(weeks=3)
        repeated = pd.concat([df, df.iloc[[len(df) - 168 - 5]]], ignore_index=True)  # one hour, a week before validation
        val_ids = np.arange(len(df) - 24, len(df))
        result = baselines.score_baseline(
            is_classification=False,
            y_train=repeated["target"].iloc[: len(df) - 24],
            y_val=repeated["target"].iloc[val_ids],
            model_metrics={"rmse": 1.0},
            full_target=repeated["target"],
            row_dates=repeated["date"],
            val_row_ids=val_ids,
        )
        assert result["method"] == "same_time_last_week"
        assert "reason" not in result
        found = baselines.same_time_last_week(repeated["target"], repeated["date"], val_ids)
        assert np.isnan(found).sum() == 1

    def test_a_missing_group_is_a_series_of_its_own(self):
        df = _hourly(weeks=2)
        found = baselines.same_time_last_week(
            df["target"], df["date"], np.arange(len(df) - 24, len(df)), pd.Series([None] * len(df))
        )
        assert (found == df["target"].iloc[-192:-168].to_numpy()).all()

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
        assert result["reason"] == baselines.REASON_LOW_COVERAGE

    @pytest.mark.parametrize("duplicated", ["last hour", "first hour"])
    def test_one_duplicated_hour_does_not_hide_low_coverage(self, duplicated):
        """8 days of hourly data, most validation rows with no week before them,
        and one record written twice: the reason is still the low coverage, not
        shared timestamps, which a group column could not fix."""
        df = _hourly(weeks=2).iloc[: 8 * 24]  # 8 days
        row = len(df) - 1 if duplicated == "last hour" else 0
        repeated = pd.concat([df, df.iloc[[row]]], ignore_index=True)
        val_ids = np.arange(len(df) - 48, len(df))  # the last 2 days: only the last day has a week before it
        result = baselines.score_baseline(
            is_classification=False,
            y_train=repeated["target"].iloc[: len(df) - 48],
            y_val=repeated["target"].iloc[val_ids],
            model_metrics={"rmse": 1.0},
            full_target=repeated["target"],
            row_dates=repeated["date"],
            val_row_ids=val_ids,
        )
        assert result["method"] == "average"
        assert result["reason"] == baselines.REASON_LOW_COVERAGE

    def test_without_dates_the_average_needs_no_reason(self):
        result = baselines.score_baseline(
            is_classification=False,
            y_train=pd.Series([1.0, 2.0, 3.0]),
            y_val=pd.Series([2.0, 2.0]),
            model_metrics={"rmse": 1.0},
        )
        assert result["method"] == "average"
        assert "reason" not in result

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


def _two_locations(weeks: int = 6) -> pd.DataFrame:
    """Hourly rows for two locations per hour on different levels (GEN-165).
    is_b, the only feature, says which location a row is, so the model knows
    nothing of the weekly pattern."""
    a, b = _hourly(weeks=weeks, noise=2.0, seed=1), _hourly(weeks=weeks, noise=2.0, seed=2)
    b["target"] += 200
    both = pd.concat([a.assign(location="A", is_b=0), b.assign(location="B", is_b=1)], ignore_index=True)
    both["date"] = both["date"].dt.strftime("%Y-%m-%d %H:%M")
    return both.sample(frac=1, random_state=0).reset_index(drop=True)


@pytest.mark.asyncio
async def test_a_group_column_scores_each_series_against_its_own_last_week(tmp_path):
    result = await _train(
        tmp_path, _two_locations(), modelType="linear_regression", taskType="regression",
        featureColumns=["is_b"], splitMethod="time_based", dateColumn="date", groupColumn="location",
    )
    baseline = result["baseline"]
    assert baseline["method"] == "same_time_last_week"
    # Knowing only the location, the model is far behind last week's value.
    assert baseline["rmse"] < result["metrics"]["rmse"]
    assert baseline["improvement"]["text"].endswith("higher than baseline")


@pytest.mark.asyncio
async def test_several_series_without_a_group_column_say_why_the_average_is_used(tmp_path):
    result = await _train(
        tmp_path, _two_locations(), modelType="linear_regression", taskType="regression",
        featureColumns=["is_b"], splitMethod="time_based", dateColumn="date",
    )
    assert result["baseline"]["method"] == "average"
    assert result["baseline"]["reason"] == baselines.REASON_SHARED_TIMESTAMPS


@pytest.mark.asyncio
async def test_a_group_column_missing_from_the_data_is_reported(tmp_path):
    result = await _train(
        tmp_path, _two_locations(), modelType="linear_regression", taskType="regression",
        featureColumns=["is_b"], splitMethod="time_based", dateColumn="date", groupColumn="store",
    )
    assert result["success"] is False
    assert "store" in result["error"]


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


def test_stored_training_metrics_keep_why_the_average_was_used():
    """GEN-165: the grade shows why the baseline is the average, so the reason
    is kept with the model's metrics."""
    from app.services.ml_models import normalize_training_metrics

    stored = normalize_training_metrics(
        {
            "rmse": 2.0,
            "baseline": {
                "method": baselines.AVERAGE,
                "label": "Average of the training rows",
                "reason": baselines.REASON_SHARED_TIMESTAMPS,
                "rmse": 9.0,
            },
        }
    )
    assert stored["baseline"]["reason"] == baselines.REASON_SHARED_TIMESTAMPS
