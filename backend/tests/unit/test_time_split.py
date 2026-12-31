"""
GEN-81 (2.21): data with a date column is split by time by default, with an
optional gap, and the training and validation dates are reported.
"""

import uuid

import numpy as np
import pandas as pd
import pytest

from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import ml_utils, training_checks
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.workflow_state import WorkflowState
from tests.unit.ml_training_fixtures import training_sandbox


@pytest.fixture(autouse=True)
def _training_sandbox(monkeypatch, tmp_path):
    training_sandbox(monkeypatch, tmp_path)


def _daily(days: int = 100) -> pd.DataFrame:
    rng = np.random.default_rng(3)
    dates = pd.date_range("2024-01-01", periods=days, freq="D")
    df = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "x": rng.normal(size=days)})
    df["target"] = 2 * df["x"] + rng.normal(scale=0.1, size=days)
    # Shuffled, so only sorting by date gives a time split
    return df.sample(frac=1, random_state=0).reset_index(drop=True)


def _true_last_week_mae(df: pd.DataFrame, result: dict) -> float:
    """MAE of "same time last week" as it should be (GEN-164): each validation
    row against the actual value exactly 7 days earlier, wherever that row is
    (training, gap or validation)."""
    target = pd.Series(df["target"].to_numpy(), index=pd.to_datetime(df["date"]))
    validation = target[target.index >= pd.Timestamp(result["date_ranges"]["validation"]["start"])]
    week_before = target.reindex(validation.index - pd.Timedelta(days=7)).to_numpy()
    return float(np.mean(np.abs(validation.to_numpy() - week_before)))


async def _train(tmp_path, df, **config):
    path = tmp_path / f"time_{uuid.uuid4().hex[:8]}.csv"
    df.to_csv(path, index=False)
    node = TrainModelNode(node_id=str(uuid.uuid4()), node_config={}, state=WorkflowState(workflow={}))
    return await node.process(
        {
            "name": f"time-{uuid.uuid4().hex[:8]}",
            "modelType": "linear_regression",
            "taskType": "regression",
            "fileUrl": str(path),
            "targetColumn": "target",
            "featureColumns": ["x"],
            "validationSplit": 0.2,
            **config,
        }
    )


@pytest.mark.asyncio
async def test_a_date_column_means_a_time_split_by_default(tmp_path):
    result = await _train(tmp_path, _daily(), dateColumn="date")
    assert result["date_ranges"] == {
        "training": {"start": "2024-01-01", "end": "2024-03-20"},
        "validation": {"start": "2024-03-21", "end": "2024-04-09"},
    }


@pytest.mark.asyncio
async def test_an_explicit_random_split_stays_random(tmp_path):
    result = await _train(tmp_path, _daily(), dateColumn="date", splitMethod="random")
    assert result["recipe"]["split"]["method"] == "random"
    assert result["validation_samples"] == 20
    # Shuffled, so both sides reach across the data: the periods overlap (GEN-170).
    ranges = result["date_ranges"]
    assert ranges["training"]["end"] > ranges["validation"]["start"]


@pytest.mark.asyncio
async def test_the_gap_leaves_out_training_rows_just_before_validation(tmp_path):
    result = await _train(tmp_path, _daily(), dateColumn="date", splitMethod="time_based", splitGapDays=7)
    assert result["date_ranges"]["training"]["end"] == "2024-03-13"
    assert result["date_ranges"]["validation"]["start"] == "2024-03-21"
    assert result["training_samples"] == 73
    assert any("Left out 7 training row(s)" in w for w in result["warnings"])


@pytest.mark.asyncio
async def test_a_gap_that_leaves_nothing_to_train_on_says_so(tmp_path):
    with pytest.raises(AppException) as exc_info:
        await _train(tmp_path, _daily(), dateColumn="date", splitMethod="time_based", splitGapDays=1000)
    assert "leaves no training rows" in exc_info.value.error_detail


@pytest.mark.parametrize("value,expected", [(None, None), ("", None), (0, None), (7, 7.0), ("0.25", 0.25)])
def test_gap_values(value, expected):
    assert training_checks.check_split_gap(value) == expected


@pytest.mark.parametrize("value", [-1, "a week", True, float("inf")])
def test_bad_gap_values(value):
    with pytest.raises(AppException):
        training_checks.check_split_gap(value)


@pytest.mark.parametrize(
    "values,expected",
    [
        (["2024-01-01", "2024-02-15", "2024-03-01"], True),
        (["01/02/2024 13:00", "15/02/2024 08:30", None], True),
        (["3 Jan 2024", "4 Feb 2024"], True),
        (["2024", "2023", "2022"], False),
        (["red", "green"], False),
        ([1.5, 2.5], False),
    ],
)
def test_looks_like_dates(values, expected):
    assert ml_utils.looks_like_dates(pd.Series(values)) is expected


@pytest.mark.parametrize(
    "values",
    [["08:00", "16:30", "12:15"], ["1-5", "6-10", "11-15"], ["3:2", "1:0", "2:2"], ["1.2.3", "1.4.0", "2.0.1"]],
)
def test_times_bands_scores_and_versions_are_not_dates(values):
    assert ml_utils.looks_like_dates(pd.Series(values)) is False


def test_mixed_date_formats_read_the_same_in_detection_and_training():
    values = pd.Series(["Jan 5 2024", "2024-01-06", "7 Jan 2024", "2024-01-08"])
    assert ml_utils.looks_like_dates(values) is True
    parsed = ml_utils.parse_date_column(values)
    assert parsed.notna().all()
    assert parsed.dt.day.tolist() == [5, 6, 7, 8]


@pytest.mark.asyncio
async def test_a_null_random_seed_uses_the_default(tmp_path):
    seeded = await _train(tmp_path, _daily(), splitMethod="random", randomSeed=42)
    unset = await _train(tmp_path, _daily(), splitMethod="random", randomSeed=None)
    assert unset["metrics"] == seeded["metrics"]


@pytest.mark.asyncio
async def test_past_the_first_validation_week_the_baseline_reads_last_weeks_validation_value(tmp_path):
    from tests.unit.test_baselines import _hourly

    # 2 weeks of validation: a row in the second week takes the actual value a
    # week earlier, in the first validation week, as lag_168 does - not the
    # last training week repeated (GEN-164). Growth makes the two differ.
    df = _hourly(weeks=6, noise=2.0, growth_per_week=10.0)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d %H:%M")
    result = await _train(
        tmp_path, df, splitMethod="time_based", dateColumn="date", validationSplit=2 / 6,
    )
    assert result["baseline"]["method"] == "same_time_last_week"
    assert result["baseline"]["mae"] == pytest.approx(_true_last_week_mae(df, result))


@pytest.mark.parametrize(
    "values",
    [
        ["Jan 2024", "Feb 2024", "Mar 2024"],
        ["January 5th, 2024", "February 12th, 2024", "March 3rd, 2024"],
        ["2024-01", "2024-02", "2024-03"],
        ["05.01.2024", "12.02.2024", "28.03.2024"],
        ["2024-01-05 08:00", "2024-01-05 09:00", "2024-01-05 10:00"],
    ],
)
def test_month_names_ordinals_and_year_months_are_dates(values):
    assert ml_utils.looks_like_dates(pd.Series(values)) is True


@pytest.mark.parametrize(
    "values",
    [
        ["1.2.30", "10.15.20", "2.11.24"],  # versions
        ["2024-1", "2024-2", "2024-3"],  # codes
        ["2000.25", "1999.50", "2010.75"],  # decimals as text
        ["Team 2024", "Room 1999", "Plan 2010"],  # a word and a year
    ],
)
def test_versions_codes_and_decimals_are_not_dates(values):
    assert ml_utils.looks_like_dates(pd.Series(values)) is False


@pytest.mark.asyncio
async def test_with_a_gap_the_baseline_reads_last_weeks_gap_value(tmp_path):
    from tests.unit.test_baselines import _hourly

    # One week of validation and a 7-day gap: every "last week" value is in
    # the gap. It is still a known actual value a week before the row, so the
    # baseline uses it rather than reaching back to the last training week.
    df = _hourly(weeks=5, noise=2.0, growth_per_week=10.0)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d %H:%M")
    result = await _train(
        tmp_path, df, splitMethod="time_based", dateColumn="date", validationSplit=0.2, splitGapDays=7,
    )
    assert result["baseline"]["method"] == "same_time_last_week"
    assert result["baseline"]["mae"] == pytest.approx(_true_last_week_mae(df, result))
