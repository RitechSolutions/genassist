"""The rows a version was scored on are kept with it: each one's number, date, actual
and predicted value. Scoring the saved rows again must give the saved scores."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from app.modules.workflow.engine.nodes.ml import baselines, train_model_node, validation_rows
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from tests.unit.ml_training_fixtures import training_sandbox
from tests.unit.test_version_scores import _classification_rows, _regression_rows, _train

VERSION = {"version_id": str(uuid.uuid4()), "version_number": 4, "version_stage": "candidate"}
RATIO = {"type": "ratio", "baselineColumn": "usual"}


@pytest.fixture
def saved(monkeypatch, tmp_path):
    """The rows each run saves; the switch is on and the version is registered."""
    training_sandbox(monkeypatch, tmp_path)

    async def register(self, **kwargs):
        self._registered_version = dict(VERSION)
        return "model", "file", None, []

    service = SimpleNamespace(save_validation_rows=AsyncMock())
    monkeypatch.setattr(TrainModelNode, "_register_trained_model", register)
    monkeypatch.setattr(train_model_node, "_ml_redesign_on", AsyncMock(return_value=True))
    monkeypatch.setattr("app.dependencies.injector.injector", SimpleNamespace(get=lambda _: service))
    return service.save_validation_rows


def _saved(save) -> tuple:
    (version_id, rows), _ = save.await_args
    assert str(version_id) == VERSION["version_id"]
    read = pd.DataFrame(validation_rows.read(rows.data))
    assert len(read) == rows.row_count
    return rows.scored_by, read


def _rescored(read: pd.DataFrame, is_classification: bool) -> dict:
    return baselines.score_predictions(read["actual"], read["predicted"], is_classification)


@pytest.mark.asyncio
@pytest.mark.parametrize("model_type", ["linear_regression", "xgboost", "catboost", "neural_network"])
@pytest.mark.parametrize("split", [0.2, 0])
async def test_scoring_the_saved_numbers_again_gives_the_saved_scores(tmp_path, saved, model_type, split):
    df = _regression_rows()
    result = await _train(tmp_path, df, modelType=model_type, validationSplit=split)

    scored_by, read = _saved(saved)
    assert scored_by == result["scoring"]["method"] == ("validation_split" if split else "cross_validation")
    assert len(read) == (result["validation_samples"] or len(df))
    assert _rescored(read, False) == pytest.approx(result["metrics"], rel=1e-6)
    # Each row is the one it says it is, in the order of the data.
    assert read["row"].is_monotonic_increasing and read["row"].is_unique
    np.testing.assert_allclose(read["actual"], df["target"].iloc[read["row"] - 1])
    assert "date" not in read


@pytest.mark.asyncio
@pytest.mark.parametrize("model_type", ["random_forest", "xgboost", "catboost"])
@pytest.mark.parametrize("split", [0.2, 0])
async def test_classes_are_saved_as_their_labels(tmp_path, saved, model_type, split):
    df = _classification_rows()
    result = await _train(tmp_path, df, modelType=model_type, taskType="classification", validationSplit=split)

    _, read = _saved(saved)
    assert set(read["predicted"]) <= {"yes", "no"}
    assert read["actual"].tolist() == df["target"].iloc[read["row"] - 1].tolist()
    assert _rescored(read, True) == pytest.approx(result["metrics"])


@pytest.mark.asyncio
async def test_true_false_labels_stay_true_and_false(tmp_path, saved):
    df = _classification_rows().assign(target=lambda d: d["target"] == "yes")
    await _train(tmp_path, df, modelType="random_forest", taskType="classification")
    assert {type(v) for v in _saved(saved)[1]["actual"]} <= {bool, np.bool_}


@pytest.mark.asyncio
@pytest.mark.parametrize("split", [0.2, 0])
async def test_a_ratio_target_is_saved_in_real_units(tmp_path, saved, split):
    rng = np.random.default_rng(5)
    df = pd.DataFrame({"x": rng.uniform(1, 2, size=60), "usual": rng.uniform(100, 200, size=60)})
    df["target"] = 0.5 * df["x"] * df["usual"]
    df.loc[[4, 9, 55, 58], "usual"] = [0, np.nan, 0, np.nan]  # can't be used as a ratio
    result = await _train(tmp_path, df, validationSplit=split, featureColumns=["x"], targetTransform=RATIO)

    _, read = _saved(saved)
    np.testing.assert_allclose(read["actual"], df["target"].iloc[read["row"] - 1])
    np.testing.assert_allclose(read["predicted"], read["actual"], rtol=0.05)
    assert _rescored(read, False) == pytest.approx(result["metrics"], rel=1e-6)
    assert not {5, 10, 56, 59} & set(read["row"])


@pytest.mark.asyncio
@pytest.mark.parametrize("split", [0.25, 0])
async def test_a_time_split_saves_dates_and_the_rows_own_numbers(tmp_path, saved, split):
    df = _regression_rows()
    df["day"] = pd.date_range("2026-01-01", periods=len(df)).strftime("%Y-%m-%d")
    df = df.sample(frac=1, random_state=1).reset_index(drop=True)  # training sorts them by date
    df.loc[3, "target"] = np.nan
    result = await _train(tmp_path, df, splitMethod="time_based", dateColumn="day", validationSplit=split)

    _, read = _saved(saved)
    source = df.iloc[read["row"] - 1]
    assert [d[:10] for d in read["date"]] == source["day"].tolist()
    np.testing.assert_allclose(read["actual"], source["target"])
    assert _rescored(read, False) == pytest.approx(result["metrics"], rel=1e-6)


@pytest.mark.asyncio
async def test_a_numeric_date_column_is_saved_as_it_was_written(tmp_path, saved):
    df = _regression_rows().assign(week=lambda d: 20240100 + np.arange(len(d)) // 7)
    await _train(tmp_path, df, splitMethod="time_based", dateColumn="week")
    _, read = _saved(saved)
    assert read["date"].tolist() == df["week"].iloc[read["row"] - 1].astype(str).tolist()


@pytest.mark.asyncio
async def test_the_date_of_date_time_features_is_saved_on_a_random_split(tmp_path, saved):
    df = _regression_rows()
    df["day"] = pd.date_range("2026-01-01", periods=len(df)).strftime("%Y-%m-%d")
    feature = {"strategy": "datetime_features", "datetimeColumn": "day", "newColumnName": "day_part", "parts": ["day_of_week"]}
    assert validation_rows.date_column_for("random", "ignored", [feature]) == "day"
    assert validation_rows.date_column_for("random", None, [feature, {**feature, "datetimeColumn": "b"}]) is None
    assert validation_rows.date_column_for("time_based", "when", [feature]) == "when"


@pytest.mark.asyncio
async def test_a_version_is_kept_with_a_warning_when_its_rows_cannot_be_saved(tmp_path, saved, caplog):
    saved.side_effect = RuntimeError("relation does not exist [parameters: SECRET]")
    result = await _train(tmp_path, _regression_rows())
    assert "Could not save the validation rows" in caplog.text and "SECRET" not in caplog.text
    assert result["success"] is True and result["ml_model_id"] == "model" and result["model_version"] == "v4"
    (warning,) = [w for w in result["warnings"] if "could not be saved" in w]
    assert "v4's validation rows" in warning and "relation" not in warning


@pytest.mark.asyncio
async def test_nothing_is_saved_with_the_switch_off_or_without_scores(tmp_path, saved, monkeypatch):
    await _train(tmp_path, _regression_rows(3), validationSplit=0)  # too few rows to score
    monkeypatch.setattr(train_model_node, "_ml_redesign_on", AsyncMock(return_value=False))
    result = await _train(tmp_path, _regression_rows())
    saved.assert_not_awaited()
    assert "validation rows" not in " ".join(result.get("warnings", []))


def _build(actual, predicted, classes=None):
    ids = np.arange(len(actual))
    scored = validation_rows.Scored(ids, np.asarray(actual), np.asarray(predicted))
    return validation_rows.build(scored, "validation_split", pd.Series(ids + 1), None, classes)


def test_labels_of_several_kinds_are_saved_as_text():
    rows = validation_rows.read(_build([0, 1], [1, 1], [1, "a"]).data)
    assert rows == [{"row": 1, "actual": "1", "predicted": "a"}, {"row": 2, "actual": "a", "predicted": "a"}]


def test_a_page_of_rows_and_values_json_cannot_hold():
    saved_rows = _build([1.0, 2.0, 3.0], [np.inf, np.nan, 3.5])
    assert [r["predicted"] for r in validation_rows.read(saved_rows.data)] == [None, None, 3.5]
    assert validation_rows.read(saved_rows.data, 2, 10) == [{"row": 3, "actual": 3.0, "predicted": 3.5}]
    assert validation_rows.read(saved_rows.data, 9, 10) == []


def test_a_row_takes_few_bytes():
    values = np.random.default_rng(1).normal(size=100_000)
    assert len(_build(values, values + 1).data) < 30 * 100_000
