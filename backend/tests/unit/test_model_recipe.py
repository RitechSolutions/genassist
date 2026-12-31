"""
GEN-87 (scope item 1.6): each trained version keeps a recipe - the data rows
and dates, the steps, the parameters, the library versions and the random
seed - so its result can be explained and repeated.
"""

import hashlib
import json
import uuid
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import train_test_split

from app.modules.workflow.engine.nodes.ml import ml_utils
from app.modules.workflow.engine.nodes.ml import recipe as recipe_module
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.workflow_state import WorkflowState
from app.schemas.ml_model import MLModelVersionRead
from tests.unit.ml_training_fixtures import training_sandbox


@pytest.fixture(autouse=True)
def _training_sandbox(monkeypatch, tmp_path):
    training_sandbox(monkeypatch, tmp_path)
    # The key the recipe's hashes of data values are derived from
    from app.core.config.settings import settings

    monkeypatch.setattr(settings, "FERNET_KEY", "test-key", raising=False)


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
        assert recipe["schema_version"] == 2
        assert recipe["trained_at"] == "2026-12-10T00:00:00+00:00"
        assert recipe["data"]["rows"]["received"] == 3
        assert recipe["data"]["split_periods"] == {}
        assert recipe["data"]["columns"] == ["x", "target"]
        assert recipe["model"]["parameters_given"] == {"n_estimators": 5}
        assert recipe["model"]["parameters_used"]["n_estimators"] == 5
        assert recipe["random_seed"] == {"split": 42, "model": 7}
        assert recipe["libraries"]["scikit-learn"].count(".") == 1  # major.minor only
        # Every setting, with values from the data only as a hash (GEN-171)
        [fill] = recipe["steps"]["missing_value_handling"]
        assert fill["columnName"] == "age" and fill["strategy"] == "impute_constant"
        assert fill["imputeValue"].startswith("hmac-sha256:") and "999" not in fill["imputeValue"]
        [derived] = recipe["steps"]["feature_engineering"]
        assert derived["newColumnName"] == "spend" and derived["strategy"] == "custom_expression"
        assert derived["expression"].startswith("hmac-sha256:") and "price" not in derived["expression"]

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
    assert recipe["split"] == {
        "method": "time_based",
        "validation_split": 0.25,
        "stratified": False,
        "scored_by": {"method": "validation_split"},
    }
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


@pytest.mark.asyncio
async def test_a_random_split_records_the_dates_of_the_rows_it_used(tmp_path):
    """GEN-170: the periods are those of each side's own rows."""
    df = _daily()
    result = await _train(tmp_path, df, splitMethod="random", dateColumn="date")
    used = df.dropna(subset=["target"])
    training, validation = train_test_split(used["date"], test_size=0.25, random_state=42)
    data = result["recipe"]["data"]
    assert data["date_column"] == "date"
    assert data["split_periods"] == {
        "training": {"start": training.min(), "end": training.max()},
        "validation": {"start": validation.min(), "end": validation.max()},
    }
    assert result["date_ranges"] == data["split_periods"]


@pytest.mark.asyncio
async def test_a_date_column_changes_nothing_else_about_a_random_split(tmp_path):
    plain = await _train(tmp_path, _daily(), splitMethod="random")
    dated = await _train(tmp_path, _daily(), splitMethod="random", dateColumn="date")
    assert dated["metrics"] == plain["metrics"]
    assert dated["baseline"] == plain["baseline"]
    assert dated["recipe"]["data"]["fingerprint"] == plain["recipe"]["data"]["fingerprint"]
    assert dated["recipe"]["split"] == plain["recipe"]["split"]
    assert dated["recipe"]["data"]["rows"] == plain["recipe"]["data"]["rows"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "date_column,reason",
    [(None, None), ("", None), ("missing", "no column 'missing'"), ("note", "doesn't hold dates"),
     ("x", "doesn't hold dates")],
)
async def test_a_random_split_without_usable_dates_leaves_them_out(tmp_path, date_column, reason):
    """No column, one that isn't in the data, text, or numbers: no dates, no
    error, and a warning when a column was chosen."""
    result = await _train(tmp_path, _daily(), splitMethod="random", dateColumn=date_column)
    assert result["success"] is True
    assert result["recipe"]["data"]["date_column"] is None
    assert result["recipe"]["data"]["split_periods"] == {}
    assert "date_ranges" not in result
    warnings = [w for w in result.get("warnings", []) if "dates were not recorded" in w]
    assert len(warnings) == (1 if reason else 0)
    assert reason is None or reason in warnings[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("space", ["", " "])
async def test_dates_that_could_be_day_or_month_first_are_not_guessed(tmp_path, space):
    """1 to 12 February written day first would read as January to December."""
    df = pd.concat([_daily(12).drop(columns="date")] * 5, ignore_index=True)
    df["date"] = [f"{space}{day:02d}/02/2024" for day in range(1, 13)] * 5
    result = await _train(tmp_path, df, splitMethod="random", dateColumn="date")
    assert result["recipe"]["data"]["split_periods"] == {}
    assert any("day-first or month-first" in w for w in result["warnings"])


@pytest.mark.asyncio
async def test_a_few_values_that_are_not_dates_are_left_out_with_a_warning(tmp_path):
    """pandas reads a time alone, or "now", as today."""
    df = _daily().dropna().reset_index(drop=True)
    df.loc[[20, 30, 40], "date"] = ["08:30", "now", "unknown"]
    result = await _train(tmp_path, df, splitMethod="random", dateColumn="date")
    periods = result["recipe"]["data"]["split_periods"]
    assert max(periods["training"]["end"], periods["validation"]["end"]) == "2024-02-29"
    assert any("3 value(s) in 'date' are not dates" in w for w in result["warnings"])


@pytest.mark.asyncio
async def test_a_column_that_stops_holding_dates_later_on_is_not_recorded(tmp_path):
    """Its first rows are dates, so a look at the first rows alone passes it."""
    df = pd.concat([_daily(300), _daily(300).assign(date="unknown")], ignore_index=True)
    result = await _train(tmp_path, df, splitMethod="random", dateColumn="date")
    assert result["recipe"]["data"]["split_periods"] == {}
    assert any("values in 'date' are not dates" in w for w in result["warnings"])


@pytest.mark.asyncio
async def test_only_the_rows_being_split_decide_whether_dates_are_recorded(tmp_path):
    """Rows without a target are dropped, so their dates don't matter."""
    df = _daily()
    unused = pd.DataFrame({"date": ["TBD"] * 20 + ["01/02/2024"], "x": 0.0, "note": "a", "target": np.nan})
    result = await _train(
        tmp_path, pd.concat([unused, df], ignore_index=True), splitMethod="random", dateColumn="date"
    )
    assert set(result["recipe"]["data"]["split_periods"]) == {"training", "validation"}
    assert not any("dates" in w for w in result.get("warnings", []))


@pytest.mark.asyncio
async def test_other_values_among_the_first_rows_dont_hide_a_column_of_dates(tmp_path):
    df = _daily(1000).dropna().reset_index(drop=True)
    df.loc[:24, "date"] = "unknown"
    result = await _train(tmp_path, df, splitMethod="random", dateColumn="date")
    assert set(result["recipe"]["data"]["split_periods"]) == {"training", "validation"}
    assert any("25 value(s)" in w for w in result["warnings"])


@pytest.mark.parametrize(
    "value",
    ["2024-01-05", "2024/1/5", "2024-01", "13/02/2024", "05.01.2024", "5 Jan 2024", "January 5th, 2024",
     "2024-01-05 08:30", "2024-01-05T08:30:00.123Z", "2024-01-05 08:30:00+01:00", "2024-01-05 08:30:00+00",
     "2024-01-05 08:30 GMT", "05-Jan-2024", "1/13/2024 8:30 PM"],
)
def test_one_clearly_written_date_counts_as_a_date(value):
    assert ml_utils.only_dates(pd.Series([value])).notna().all()


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", " 08:30 UTC", " 08:30 PM", " 08:30:00+00"])
async def test_year_first_dates_keep_their_month_in_a_day_first_column(tmp_path, suffix):
    """Read day first, 2024-01-05 08:30 UTC would be 1 May."""
    df = _daily(60).dropna().reset_index(drop=True)
    days = pd.to_datetime(df["date"])
    df["date"] = [f"{d:%Y-%m-%d}{suffix}" if i % 3 else f"{d:%d/%m/%Y}" for i, d in enumerate(days)]
    result = await _train(tmp_path, df, splitMethod="random", dateColumn="date")
    periods = result["recipe"]["data"]["split_periods"]
    assert min(p["start"] for p in periods.values())[:10] == "2024-01-01"
    assert max(p["end"] for p in periods.values())[:10] == "2024-02-29"


@pytest.mark.parametrize(
    "value",
    ["24-01-05", "05/01/24", "Thu 01/02/2024", "2024-01-08/2024-01-14", "08:30", "now", "1.2.3", "2024", "n/a"],
)
def test_a_value_that_could_be_misread_is_not_a_date(value):
    assert ml_utils.only_dates(pd.Series([value])).isna().all()


@pytest.mark.asyncio
async def test_repeated_row_labels_dont_fail_a_random_split(tmp_path):
    """A file whose rows have one more value than its header: pandas takes the
    first value as the row label, and labels can repeat."""
    df = _daily().dropna()
    path = tmp_path / "labels.csv"
    lines = [",".join(df.columns)]
    lines += [f"{i % 20}," + ",".join(str(v) for v in row) for i, row in enumerate(df.itertuples(index=False))]
    path.write_text("\n".join(lines) + "\n")
    result = await _train(tmp_path, df, fileUrl=str(path), splitMethod="random", dateColumn="date")
    assert result["success"] is True
    assert result["recipe"]["data"]["split_periods"] == {}
    assert any("row labels repeat" in w for w in result["warnings"])


@pytest.mark.asyncio
async def test_a_random_run_without_a_validation_split_records_the_training_dates_only(tmp_path):
    result = await _train(tmp_path, _daily(), splitMethod="random", dateColumn="date", validationSplit=0)
    assert result["recipe"]["data"]["split_periods"] == {
        "training": {"start": "2024-01-01", "end": "2024-02-29"},
    }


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


class TestStepSettings:
    """GEN-171: a recipe lists every step setting, so two versions trained with
    different settings show different recipes; only the settings that hold
    values from the data (imputeValue, ordinalMapping, expression) are hidden,
    as a keyed hash."""

    def test_every_setting_that_is_not_a_data_value_is_kept(self):
        steps = [
            {"columnName": "x", "strategy": "remove_outliers", "method": "zscore", "zScoreThreshold": 5},
            {"columnName": "y", "strategy": "cap_outliers", "iqrMultiplier": 2.0},
            {"newColumnName": "x_bin", "strategy": "bin_numeric", "binColumn": "x", "numBins": 7, "binStrategy": "quantile"},
            {"newColumnName": "p", "strategy": "polynomial", "polynomialColumns": ["a"], "polynomialDegree": 3},
            {"newColumnName": "pc", "strategy": "pca", "sourceColumns": ["a", "b"], "pcaComponents": 2,
             "pcaStandardize": False, "replaceSourceColumns": True},
            {"newColumnName": "q", "strategy": "quantile_transform", "sourceColumns": ["a"],
             "quantileOutputDistribution": "normal", "nQuantiles": 50, "replaceSourceColumns": False},
            {"newColumnName": "w", "strategy": "power_transform", "sourceColumns": ["a"], "powerMethod": "box-cox"},
            {"newColumnName": "m", "strategy": "math_transform", "sourceColumns": ["a"], "mathFunction": "sqrt"},
            {"newColumnName": "d", "strategy": "datetime_features", "datetimeColumn": "date", "datetimeParts": ["month"]},
            {"columnName": "c", "strategy": "one_hot", "dropFirst": True},
            {"type": "ratio", "baselineColumn": "last_week"},
        ]
        assert recipe_module.summarize_steps(steps) == steps

    def test_every_setting_train_model_reads_is_a_recipe_setting(self):
        import re
        from pathlib import Path

        from app.modules.workflow.engine.nodes.ml import train_model_node

        source = Path(train_model_node.__file__).read_text()
        read = set(re.findall(r'\b(?:item|target_transform)\.get\("(\w+)"', source))
        assert read, "no step settings found in train_model_node"
        assert read <= recipe_module._STEP_SETTINGS, read - recipe_module._STEP_SETTINGS

    def test_keys_come_out_sorted_whatever_the_config_order(self):
        a = {"zScoreThreshold": 5, "method": "zscore", "strategy": "remove_outliers", "columnName": "x"}
        b = {"columnName": "x", "strategy": "remove_outliers", "method": "zscore", "zScoreThreshold": 5}
        assert list(recipe_module.summarize_steps(a)) == sorted(a)
        assert json.dumps(recipe_module.summarize_steps(a)) == json.dumps(recipe_module.summarize_steps(b))

    @pytest.mark.parametrize(
        "step, key, secret",
        [
            ({"columnName": "c", "strategy": "impute_constant", "imputeValue": 999}, "imputeValue", "999"),
            ({"columnName": "c", "strategy": "ordinal", "ordinalMapping": {"low": 0, "high": 1}}, "ordinalMapping", "low"),
            ({"newColumnName": "c", "strategy": "custom_expression", "expression": "price * 12.5"}, "expression", "price"),
        ],
    )
    def test_a_data_value_is_shown_only_as_a_keyed_hash(self, step, key, secret, monkeypatch):
        [summary] = recipe_module.summarize_steps([step])
        assert summary["strategy"] == step["strategy"]
        assert summary[key].startswith("hmac-sha256:") and secret not in summary[key]
        # The same value gives the same hash, another value another one
        [again] = recipe_module.summarize_steps([dict(step)])
        [other] = recipe_module.summarize_steps([{**step, key: "something else"}])
        assert again[key] == summary[key] != other[key]
        # Keyed: a plain SHA-256 of the value doesn't give it, and another key another hash
        plain = hashlib.sha256(json.dumps(step[key], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        assert plain[:16] not in summary[key]
        from app.core.config.settings import settings

        monkeypatch.setattr(settings, "FERNET_KEY", "another-key", raising=False)
        [rekeyed] = recipe_module.summarize_steps([step])
        assert rekeyed[key] != summary[key]

    def test_without_a_server_key_a_data_value_is_left_out(self, monkeypatch):
        from app.core.config.settings import settings

        monkeypatch.setattr(settings, "FERNET_KEY", None, raising=False)
        [summary] = recipe_module.summarize_steps([{"columnName": "c", "strategy": "impute_constant", "imputeValue": 999}])
        assert summary == {"columnName": "c", "strategy": "impute_constant"}

    def test_the_whole_value_is_hashed_not_the_first_500_characters(self):
        head = "a + " * 200
        [one, two] = recipe_module.summarize_steps([
            {"strategy": "custom_expression", "expression": head + "b"},
            {"strategy": "custom_expression", "expression": head + "c"},
        ])
        assert one["expression"] != two["expression"]

    def test_keys_training_does_not_read_are_left_out(self):
        summary = recipe_module.summarize_steps(
            {"columnName": "r", "strategy": "impute_constant", "imputeValue": 1,
             "impute_value": "plain", "fill_value": "plain", "categories": ["plain"]}
        )
        assert set(summary) == {"columnName", "strategy", "imputeValue"}
        assert "plain" not in json.dumps(summary)

    def test_ids_counts_empty_values_and_unused_leftovers_are_left_out(self):
        steps = [
            # A dialog row: its id, and counts from the file analysed when set up
            {"id": "6f1c", "columnName": "x", "missingCount": 12, "missingPercentage": 4.0, "strategy": "impute_median",
             "imputeValue": 0},
            # Switched from custom_expression to PCA: the old expression is not used
            {"id": "a1", "newColumnName": "pc", "strategy": "pca", "expression": "", "sourceColumns": ["a", "b"],
             "pcaComponents": 2},
            {"newColumnName": "pc2", "strategy": "pca", "expression": "a*b", "sourceColumns": ["a"], "pcaComponents": 1},
            # Switched from zscore to iqr (the default method)
            {"columnName": "y", "strategy": "cap_outliers", "zScoreThreshold": 5, "iqrMultiplier": 1.5},
            # Switched from ordinal to one_hot
            {"columnName": "c", "strategy": "one_hot", "ordinalMapping": {"low": 0}},
        ]
        assert recipe_module.summarize_steps(steps) == [
            {"columnName": "x", "strategy": "impute_median"},
            {"newColumnName": "pc", "strategy": "pca", "sourceColumns": ["a", "b"], "pcaComponents": 2},
            {"newColumnName": "pc2", "strategy": "pca", "sourceColumns": ["a"], "pcaComponents": 1},
            {"columnName": "y", "strategy": "cap_outliers", "iqrMultiplier": 1.5},
            {"columnName": "c", "strategy": "one_hot"},
        ]

    def test_source_columns_and_no_action_outlier_settings_are_left_out_where_unused(self):
        steps = [
            # Switched from PCA to custom_expression: its source columns are not used
            {"newColumnName": "f", "strategy": "custom_expression", "expression": "a", "sourceColumns": ["a", "b"],
             "replaceSourceColumns": True},
            # normalize reads its source columns but doesn't replace them
            {"newColumnName": "n", "strategy": "normalize", "sourceColumns": ["a"], "replaceSourceColumns": True},
            # An outlier row left at no_action (explicit or by default) is skipped by training
            {"columnName": "x", "strategy": "no_action", "method": "zscore", "zScoreThreshold": 5},
            {"columnName": "y", "method": "iqr", "iqrMultiplier": 2},
        ]
        summary = recipe_module.summarize_steps(steps)
        assert set(summary[0]) == {"newColumnName", "strategy", "expression"}
        assert summary[1] == {"newColumnName": "n", "strategy": "normalize", "sourceColumns": ["a"]}
        assert summary[2] == {"columnName": "x", "strategy": "no_action"}
        assert summary[3] == {"columnName": "y"}

    @pytest.mark.parametrize("strategy", ["log_transform", "quantile_transform", "power_transform", "math_transform", "pca"])
    def test_every_column_transform_keeps_its_source_columns_and_replace_setting(self, strategy):
        from app.modules.workflow.engine.nodes.ml.ml_utils import COLUMN_TRANSFORM_STRATEGY_LABELS

        # The list above is every transform training has: a new one needs a row here
        assert strategy in COLUMN_TRANSFORM_STRATEGY_LABELS
        keep, replace = recipe_module.summarize_steps([
            {"newColumnName": "f", "strategy": strategy, "sourceColumns": ["a"], "replaceSourceColumns": False},
            {"newColumnName": "f", "strategy": strategy, "sourceColumns": ["b"], "replaceSourceColumns": True},
        ])
        assert keep["sourceColumns"] == ["a"] and keep["replaceSourceColumns"] is False
        assert replace["sourceColumns"] == ["b"] and replace["replaceSourceColumns"] is True
        assert keep != replace

    def test_every_column_transform_training_knows_is_covered(self):
        from app.modules.workflow.engine.nodes.ml.ml_utils import COLUMN_TRANSFORM_STRATEGY_LABELS

        for strategy in COLUMN_TRANSFORM_STRATEGY_LABELS:
            [summary] = recipe_module.summarize_steps(
                [{"newColumnName": "f", "strategy": strategy, "sourceColumns": ["a"], "replaceSourceColumns": True}]
            )
            assert summary.get("sourceColumns") == ["a"], strategy
            assert summary.get("replaceSourceColumns") is True, strategy

    def test_the_same_steps_with_other_row_ids_or_counts_give_the_same_summary(self):
        a = [{"id": "1", "columnName": "x", "missingCount": 3, "strategy": "drop_rows"}]
        b = [{"id": "2", "columnName": "x", "missingCount": 9, "strategy": "drop_rows"}]
        assert recipe_module.summarize_steps(a) == recipe_module.summarize_steps(b)


@pytest.mark.asyncio
async def test_two_runs_that_differ_only_in_the_outlier_threshold_show_different_recipes(tmp_path):
    df = _daily()
    recipes = [
        (await _train(
            tmp_path, df,
            outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "zscore", "zScoreThreshold": t}],
        ))["recipe"]
        for t in (3, 5)
    ]
    thresholds = [r["steps"]["outlier_handling"][0]["zScoreThreshold"] for r in recipes]
    assert thresholds == [3, 5]
    assert recipes[0]["steps"] != recipes[1]["steps"]


@pytest.mark.asyncio
async def test_a_trained_recipe_hashes_the_constant_fill_value(tmp_path):
    df = _daily()
    df.loc[[10, 11], "x"] = np.nan
    result = await _train(
        tmp_path, df,
        missingValueHandling=[{"columnName": "x", "strategy": "impute_constant", "imputeValue": 4242}],
    )
    [fill] = result["recipe"]["steps"]["missing_value_handling"]
    assert fill["strategy"] == "impute_constant"
    assert fill["imputeValue"].startswith("hmac-sha256:") and "4242" not in str(result["recipe"])


@pytest.mark.asyncio
async def test_two_runs_whose_log_transform_differs_show_different_recipes(tmp_path):
    df = _daily()
    df["z"] = df["x"].abs() + 1
    steps = []
    for columns, replace in ((["z"], False), (["x"], True)):
        result = await _train(
            tmp_path, df.assign(x=df["x"].abs() + 1),
            featureColumns=["x", "z"],
            featureEngineering=[{"newColumnName": "lg", "strategy": "log_transform",
                                 "sourceColumns": columns, "replaceSourceColumns": replace}],
        )
        [step] = result["recipe"]["steps"]["feature_engineering"]
        steps.append(step)
    assert steps[0]["sourceColumns"] == ["z"] and steps[0]["replaceSourceColumns"] is False
    assert steps[1]["sourceColumns"] == ["x"] and steps[1]["replaceSourceColumns"] is True
    assert steps[0] != steps[1]
