"""
GEN-87 (scope item 1.6): each trained version keeps a recipe - the data rows
and dates, the steps, the parameters, the library versions and the random
seed - so its result can be explained and repeated.
"""

import uuid
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
from sklearn.ensemble import RandomForestRegressor

from app.modules.workflow.engine.nodes.ml import recipe as recipe_module
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.workflow_state import WorkflowState
from app.schemas.ml_model import MLModelVersionRead
from tests.unit.ml_training_fixtures import training_sandbox


@pytest.fixture(autouse=True)
def _training_sandbox(monkeypatch, tmp_path):
    training_sandbox(monkeypatch, tmp_path)


class TestRecipeParts:
    def test_library_versions_name_python_and_the_ml_libraries(self):
        versions = recipe_module.library_versions()
        assert versions["python"].count(".") == 2
        assert versions["scikit-learn"] and versions["pandas"] and versions["numpy"]
        assert recipe_module.library_versions(["not-a-real-package-xyz"])["not-a-real-package-xyz"] is None

    def test_the_fingerprint_changes_with_any_value_or_column(self):
        df = pd.DataFrame({"x": [1, 2, 3], "y": [0.5, 1.5, 2.5]})
        same = recipe_module.data_fingerprint(df.copy())
        assert recipe_module.data_fingerprint(df) == same
        changed = df.copy()
        changed.loc[1, "x"] = 9
        assert recipe_module.data_fingerprint(changed) != same
        assert recipe_module.data_fingerprint(df.rename(columns={"x": "z"})) != same
        assert len(same) == 64

    def test_parameters_become_json(self):
        assert recipe_module.json_safe(
            {"a": np.int64(3), "b": np.float64(0.5), "c": float("nan"), "d": None, "e": (1, "x"), "f": object}
        ) == {"a": 3, "b": 0.5, "c": "nan", "d": None, "e": [1, "x"], "f": "<class 'object'>"}

    def test_date_range(self):
        assert recipe_module.date_range(pd.Series(["2024-03-01", "2024-01-05", None])) == {
            "start": "2024-01-05",
            "end": "2024-03-01",
        }
        assert recipe_module.date_range(pd.Series(["not a date"])) is None

    def test_build_recipe_holds_every_part(self):
        model = RandomForestRegressor(n_estimators=5, random_state=7)
        data = pd.DataFrame({"x": [1.0, 2.0], "target": [3.0, 4.0]})
        recipe = recipe_module.build_recipe(
            source="sales.csv",
            rows={"received": 3, "with_target": 2, "training": 2, "validation": 0},
            fingerprint=recipe_module.data_fingerprint(data),
            columns=data.columns,
            date_column=None,
            date_ranges={"training": None},
            split={"method": "random", "validation_split": 0.2},
            steps={
                "scaling": {"requested": "auto", "used": "none"},
                "missing_value_handling": [{"columnName": "age", "strategy": "impute_constant", "imputeValue": 999}],
                "feature_engineering": [
                    {"newColumnName": "spend", "strategy": "custom_expression", "expression": "price * 12.5"}
                ],
            },
            model_type="random_forest",
            task_type="regression",
            parameters_given={"n_estimators": 5},
            model=model,
            tuning={"method": "none"},
            random_seed=42,
            run={"workflow_id": None, "node_id": "train"},
            trained_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        assert recipe["schema_version"] == 1
        assert recipe["trained_at"] == "2026-12-10T00:00:00+00:00"
        assert recipe["data"]["rows"]["received"] == 3
        assert recipe["data"]["split_periods"] == {}
        assert recipe["data"]["columns"] == ["x", "target"]
        assert recipe["model"]["parameters_given"] == {"n_estimators": 5}
        assert recipe["model"]["parameters_used"]["n_estimators"] == 5
        assert recipe["random_seed"] == {"split": 42, "model": 7}
        assert recipe["libraries"]["scikit-learn"].count(".") == 1  # major.minor only
        # Step types and columns, never values from the data
        assert recipe["steps"]["missing_value_handling"] == [{"columnName": "age", "strategy": "impute_constant"}]
        assert recipe["steps"]["feature_engineering"] == [{"newColumnName": "spend", "strategy": "custom_expression"}]

    def test_a_tuned_run_records_the_search_seed(self):
        recipe = recipe_module.build_recipe(
            source=None, rows={}, fingerprint="f", columns=[], date_column=None, date_ranges={},
            split={}, steps={}, model_type="xgboost", task_type="regression", parameters_given={},
            model=RandomForestRegressor(), tuning={"method": "grid_search"}, random_seed=42, run={},
        )
        assert recipe["random_seed"]["tuning"] == 42

    def test_the_fingerprint_covers_every_part(self):
        x = pd.DataFrame({"x": [1, 2]})
        y = pd.Series([3, 4], name="target")
        base = recipe_module.data_fingerprint(x, y, pd.Series([1.0, 2.0], name="baseline"))
        assert base != recipe_module.data_fingerprint(x, y, pd.Series([1.0, 9.0], name="baseline"))
        assert recipe_module.data_fingerprint(x, y, None) == recipe_module.data_fingerprint(x, y)


def _daily(days: int = 60) -> pd.DataFrame:
    rng = np.random.default_rng(5)
    dates = pd.date_range("2024-01-01", periods=days, freq="D")
    df = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "x": rng.normal(size=days), "note": "a"})
    df["target"] = 3 * df["x"] + rng.normal(scale=0.1, size=days)
    df.loc[[5, 6], "target"] = np.nan  # rows without a target are dropped
    return df


async def _train(tmp_path, df, **config):
    path = tmp_path / f"recipe_{uuid.uuid4().hex[:8]}.csv"
    df.to_csv(path, index=False)
    node = TrainModelNode(node_id="train-1", node_config={}, state=WorkflowState(workflow={}))
    return await node.process(
        {
            "name": f"recipe-{uuid.uuid4().hex[:8]}",
            "modelType": "random_forest",
            "taskType": "regression",
            "fileUrl": str(path),
            "targetColumn": "target",
            "featureColumns": ["x"],
            "validationSplit": 0.25,
            "modelParameters": {"n_estimators": 10},
            **config,
        }
    )


@pytest.mark.asyncio
async def test_a_time_split_run_records_rows_dates_steps_and_parameters(tmp_path):
    result = await _train(
        tmp_path, _daily(), splitMethod="time_based", dateColumn="date",
        outlierHandling=[{"columnName": "x", "strategy": "cap_outliers", "method": "iqr"}],
    )
    recipe = result["recipe"]
    data = recipe["data"]
    assert data["source"].startswith("recipe_") and "/" not in data["source"]  # no server path
    assert data["rows"] == {
        "received": 60, "with_target": 58, "training": 43, "validation": 15, "left_out_by_steps": 0,
    }
    assert data["date_column"] == "date"
    assert data["split_periods"]["training"]["start"] == "2024-01-01"
    assert data["split_periods"]["training"]["end"] < data["split_periods"]["validation"]["start"]
    assert data["columns"] == ["x", "target"]
    assert recipe["split"] == {"method": "time_based", "validation_split": 0.25, "stratified": False}
    assert recipe["steps"]["outlier_handling"] == [{"columnName": "x", "strategy": "cap_outliers", "method": "iqr"}]
    assert recipe["model"]["type"] == "random_forest"
    assert recipe["model"]["parameters_given"] == {"n_estimators": 10}
    assert recipe["model"]["parameters_used"]["n_estimators"] == 10
    assert recipe["random_seed"]["split"] is None  # a time split doesn't shuffle
    assert recipe["run"]["node_id"] == "train-1"


@pytest.mark.asyncio
async def test_the_same_data_and_settings_give_the_same_fingerprint_and_seed(tmp_path):
    first = (await _train(tmp_path, _daily()))["recipe"]
    second = (await _train(tmp_path, _daily()))["recipe"]
    assert first["data"]["fingerprint"] == second["data"]["fingerprint"]
    assert first["random_seed"]["split"] == 42
    assert first["split"]["method"] == "random"
    other = _daily()
    other.loc[0, "x"] = 100.0
    assert (await _train(tmp_path, other))["recipe"]["data"]["fingerprint"] != first["data"]["fingerprint"]


@pytest.mark.asyncio
async def test_the_recipe_records_the_seed_the_split_used(tmp_path):
    """With GEN-81's Random seed setting, the recipe holds the seed chosen,
    and the same seed repeats the same model, a different one doesn't."""
    seven = await _train(tmp_path, _daily(), randomSeed=7)
    assert seven["recipe"]["random_seed"]["split"] == 7
    again = await _train(tmp_path, _daily(), randomSeed=7)
    assert again["recipe"]["data"]["fingerprint"] == seven["recipe"]["data"]["fingerprint"]
    assert (await _train(tmp_path, _daily()))["recipe"]["random_seed"]["split"] == 42


@pytest.mark.asyncio
async def test_a_split_gap_shows_in_the_recipes_training_dates(tmp_path):
    """The recipe's training period is the rows actually trained on: with a
    gap, the days just before validation are left out (GEN-81)."""
    plain = (await _train(tmp_path, _daily(), splitMethod="time_based", dateColumn="date"))["recipe"]
    gapped = (await _train(tmp_path, _daily(), splitMethod="time_based", dateColumn="date", splitGapDays=3))["recipe"]
    plain_period, gap_period = plain["data"]["split_periods"], gapped["data"]["split_periods"]
    assert gap_period["validation"] == plain_period["validation"]
    assert gap_period["training"]["start"] == plain_period["training"]["start"]
    assert gap_period["training"]["end"] < plain_period["training"]["end"]


def test_the_api_returns_a_versions_recipe():
    assert "recipe" in MLModelVersionRead.model_fields


@pytest.mark.asyncio
async def test_tuning_keeps_the_given_parameters_apart_from_the_found_ones(tmp_path):
    recipe = (
        await _train(
            tmp_path, _daily(), modelParameters={"n_estimators": 10},
            hyperparameterOptimization="random_search", optimizationConfig={"nIter": 2, "cvFolds": 2},
        )
    )["recipe"]
    assert recipe["model"]["parameters_given"] == {"n_estimators": 10}
    assert recipe["tuning"]["best_parameters"]  # what the search chose
    assert not set(recipe["tuning"]["best_parameters"]) & set(recipe["model"]["parameters_given"])
    assert recipe["random_seed"]["tuning"] == 42


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model_type, parameters",
    [("linear_regression", {}), ("decision_tree", {"max_depth": 3, "min_samples_split": 2, "min_samples_leaf": 1, "max_features": None})],
)
async def test_a_search_with_nothing_to_tune_is_recorded_as_none(tmp_path, model_type, parameters):
    # Nothing left to tune: a plain fit, so no search method and no tuning seed.
    recipe = (
        await _train(
            tmp_path, _daily(), modelType=model_type, modelParameters=parameters,
            hyperparameterOptimization="grid_search", optimizationConfig={"cvFolds": 3, "gridPoints": 3},
        )
    )["recipe"]
    assert recipe["tuning"] == {"method": "none", "settings": {}, "best_parameters": None}
    assert "tuning" not in recipe["random_seed"]


@pytest.mark.asyncio
async def test_no_action_columns_that_were_filled_count_as_automatic_fills(tmp_path):
    df = _daily()
    df.loc[[1, 2], "x"] = np.nan
    recipe = (
        await _train(tmp_path, df, missingValueHandling=[{"columnName": "x", "strategy": "no_action"}])
    )["recipe"]
    assert recipe["steps"]["automatic_fills"] == ["x"]


@pytest.mark.asyncio
async def test_a_split_that_could_not_be_stratified_says_so(tmp_path):
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"x": rng.normal(size=40)})
    df["target"] = ["a"] * 20 + ["b"] * 19 + ["c"]  # "c" has one row: stratifying fails
    recipe = (await _train(tmp_path, df, modelType="random_forest", taskType="classification"))["recipe"]
    assert recipe["split"]["stratified"] is False

    df["target"] = ["a"] * 20 + ["b"] * 20
    recipe = (await _train(tmp_path, df, modelType="random_forest", taskType="classification"))["recipe"]
    assert recipe["split"]["stratified"] is True
