"""A model scored by cross-validation has every preparation step fit again inside
each fold, on that fold's training rows only. The scores are checked against
scikit-learn pipelines, which prepare each fold the same way on their own.
"""

import pickle

import numpy as np
import pandas as pd
import pytest
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import r2_score
from sklearn.model_selection import KFold, cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from app.modules.workflow.engine.nodes.ml import cross_validation
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from tests.unit.ml_training_fixtures import training_sandbox
from tests.unit.test_version_scores import PER_FOLD, _train

RIDGE = {"modelType": "ridge_regression", "modelParameters": {"alpha": 5.0}, "validationSplit": 0, "randomSeed": 3}
FOLDS = KFold(n_splits=5, shuffle=True, random_state=3)


@pytest.fixture(autouse=True)
def _training_sandbox(monkeypatch, tmp_path):
    training_sandbox(monkeypatch, tmp_path)


@pytest.fixture
def folds(monkeypatch):
    """Every fold prepared: the positions of its rows and the fold itself."""
    seen: list = []
    prepare = TrainModelNode._prepare_fold

    def record(self, X, y, baseline, train_rows, test_rows, **steps):
        fold = prepare(self, X, y, baseline, train_rows, test_rows, **steps)
        seen.append((train_rows, test_rows, fold))
        return fold

    monkeypatch.setattr(TrainModelNode, "_prepare_fold", record)
    return seen


def _rows(rows: int = 40) -> pd.DataFrame:
    """Few rows and a few extreme values, so a leak moves the score."""
    rng = np.random.default_rng(4)
    df = pd.DataFrame({"x": rng.standard_t(2, size=rows) * 10, "z": rng.normal(size=rows)})
    df["target"] = 0.3 * df["x"] + 4 * df["z"] + rng.normal(size=rows)
    return df


def _with_a_borderline_outlier(df: pd.DataFrame, column: str = "x", row: int = 30) -> float:
    """Puts one value just below the bound learned from every row, so that some folds keep it."""
    df[column] = np.linspace(1, 3.5, len(df))
    df.loc[row, column] = -100.0  # already the lowest, so moving it up leaves the quartiles as they are
    q1, q3 = df[column].quantile(0.25), df[column].quantile(0.75)
    # Few decimals, so the value is read back from the file exactly.
    df.loc[row, column] = np.floor((q1 - 1.5 * (q3 - q1)) * 1000) / 1000
    return float(df.loc[row, column])


@pytest.mark.asyncio
async def test_scaling_is_learned_inside_each_fold(tmp_path):
    df = _rows()
    features = df[["x", "z"]]
    pipeline = make_pipeline(StandardScaler(), Ridge(alpha=5.0))
    expected = r2_score(df["target"], cross_val_predict(pipeline, features, df["target"], cv=FOLDS))
    scaled_once = StandardScaler().fit_transform(features)
    leaked = r2_score(df["target"], cross_val_predict(Ridge(alpha=5.0), scaled_once, df["target"], cv=FOLDS))
    assert abs(expected - leaked) > 1e-4  # the data tells the two apart

    result = await _train(tmp_path, df, **RIDGE, scalingMethod="standard")

    assert result["scoring"] == PER_FOLD
    assert result["metrics"]["r2_score"] == pytest.approx(expected, abs=1e-9)


@pytest.mark.asyncio
async def test_fills_and_encoding_are_learned_inside_each_fold(tmp_path):
    df = _rows(60)
    df.loc[::4, "x"] = np.nan
    df["kind"] = ["a", "b", "c"] * 20
    df.loc[7, "kind"] = "only once"
    df["target"] += df["kind"].map({"a": 0, "b": 5, "c": -5}).fillna(20)
    numbers = make_pipeline(SimpleImputer(strategy="median"), StandardScaler())
    prepare = ColumnTransformer(
        [("n", numbers, ["x", "z"]), ("c", OneHotEncoder(drop="first", handle_unknown="ignore"), ["kind"])]
    )
    pipeline = make_pipeline(prepare, Ridge(alpha=5.0))
    expected = r2_score(df["target"], cross_val_predict(pipeline, df[["x", "z", "kind"]], df["target"], cv=FOLDS))

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="standard", featureColumns=["x", "z", "kind"],
        missingValueHandling=[{"columnName": "x", "strategy": "impute_median"}],
    )

    assert result["metrics"]["r2_score"] == pytest.approx(expected, abs=1e-9)


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["cap_outliers", "remove_outliers"])
async def test_outlier_bounds_are_learned_inside_each_fold(tmp_path, folds, strategy):
    df = _rows()
    df.loc[5, "x"] = 5000.0

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="none",
        outlierHandling=[{"columnName": "x", "strategy": strategy, "method": "iqr"}],
    )

    assert result["scoring"] == PER_FOLD
    # Every row is scored once, the outlier too.
    assert sorted(np.concatenate([test for _, test, _ in folds])) == list(range(len(df)))
    for train_rows, test_rows, fold in folds:
        x = df["x"].iloc[train_rows]
        q1, q3 = x.quantile(0.25), x.quantile(0.75)
        low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        held_out = df["x"].iloc[test_rows]
        assert len(fold.X_test) == len(test_rows)
        if strategy == "cap_outliers":
            np.testing.assert_allclose(fold.X_train["x"], x.clip(low, high))
            np.testing.assert_allclose(fold.X_test["x"], held_out.clip(low, high))
        else:
            np.testing.assert_allclose(fold.X_train["x"], x[x.between(low, high)])
            np.testing.assert_allclose(fold.X_test["x"], held_out)


@pytest.mark.asyncio
async def test_time_folds_prepare_from_earlier_rows_only(tmp_path, folds):
    # A trend: later rows would move every fill, mean and bin edge.
    df = pd.DataFrame({"x": np.arange(60, dtype=float) ** 2, "z": np.tile([1.0, 2.0, 3.0], 20)})
    df["target"] = df["x"] + df["z"]
    df.loc[::7, "x"] = np.nan
    df["date"] = pd.date_range("2025-01-01", periods=60, freq="D").strftime("%Y-%m-%d")
    rows = df.sample(frac=1, random_state=1)

    result = await _train(
        tmp_path, rows, **RIDGE, scalingMethod="standard", dateColumn="date", splitMethod="time_based",
        featureEngineering=[{"newColumnName": "bin", "strategy": "bin_numeric", "binColumn": "x", "numBins": 4}],
    )

    assert result["scoring"] == PER_FOLD
    assert len(folds) == 5
    for train_rows, test_rows, fold in folds:
        # Positions are in time order here, so earlier rows have lower ones.
        assert max(train_rows) < min(test_rows)
        x = df["x"].iloc[train_rows]
        filled = x.fillna(x.median())
        np.testing.assert_allclose(fold.X_train["x"], (filled - filled.mean()) / filled.std(ddof=0))
        held_out = df["x"].iloc[test_rows].fillna(x.median())
        np.testing.assert_allclose(fold.X_test["x"], (held_out - filled.mean()) / filled.std(ddof=0))
        # Later rows are past the last bin edge the fold knows.
        assert fold.X_test["bin"].nunique() <= 2


@pytest.mark.asyncio
async def test_classes_keep_the_codes_the_model_was_fit_on(tmp_path, folds):
    df = _rows(60)
    df["target"] = np.where(df["z"] > 0, "yes", "no")
    # Its only rows are outliers, so the model never learns this class.
    df.loc[[3, 4], ["x", "target"]] = [[9000.0, "a rare one"], [9000.0, "a rare one"]]

    result = await _train(
        tmp_path, df, modelType="logistic_regression", taskType="classification", validationSplit=0,
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
    )

    assert result["target_classes"] == ["no", "yes"]
    assert result["metrics"]["accuracy"] > 0.8
    assert {code for _, _, fold in folds for code in fold.y_test} == {0, 1}
    assert any("2 row(s) of a class the model wasn't trained on" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_a_step_that_cannot_be_fit_in_a_fold_leaves_only_that_fold_out(tmp_path, caplog):
    df = _rows(60)
    # The first rows by date have no x at all, so the first fold can't learn a fill for it.
    df["date"] = pd.date_range("2025-01-01", periods=60, freq="D").strftime("%Y-%m-%d")
    df.loc[:9, "x"] = np.nan

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="standard", dateColumn="date", splitMethod="time_based",
    )

    assert result["scoring"] == {**PER_FOLD, "folds": 4}
    assert "Cross-validation fold 1 could not be scored" in caplog.text


@pytest.mark.asyncio
async def test_scoring_leaves_the_saved_model_as_it_was_fit(tmp_path, monkeypatch):
    saved = {}
    save = TrainModelNode._save_model

    async def keep(self, **kwargs):
        saved.update(model=pickle.loads(pickle.dumps(kwargs["model"])), **kwargs["metadata"])
        return await save(self, **kwargs)

    monkeypatch.setattr(TrainModelNode, "_save_model", keep)
    df = _rows()

    await _train(tmp_path, df, **RIDGE, scalingMethod="standard")

    # Still prepared and fit on every row.
    scaler = StandardScaler().fit(df[["x", "z"]])
    np.testing.assert_allclose(saved["scaler"].mean_, scaler.mean_)
    expected = Ridge(alpha=5.0).fit(scaler.transform(df[["x", "z"]]), df["target"])
    np.testing.assert_allclose(saved["model"].coef_, expected.coef_)


@pytest.mark.asyncio
async def test_a_held_out_outlier_a_later_step_cannot_use_is_left_out_and_told(tmp_path):
    df = _rows(60)
    df["x"] = np.linspace(1, 9, 60)
    df.loc[::10, "x"] = -999.0  # a code for a bad reading, spread over the folds

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="standard",
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
        featureEngineering=[{"newColumnName": "log_x", "strategy": "log_transform", "sourceColumns": ["x"]}],
    )

    assert result["scoring"] == PER_FOLD
    (warning,) = [w for w in result["warnings"] if "cross-validation" in w]
    assert "6 row(s) that were also removed from training were left out of the scoring, as a later step can't use some of them" in warning


@pytest.mark.asyncio
@pytest.mark.parametrize("expression", ["x ** 0.5", "1 / (x + 999)"])
async def test_only_the_outliers_a_step_makes_unusable_are_left_out(tmp_path, folds, expression):
    df = _rows(60)
    df["x"] = df["x"].abs() + 1
    df.loc[::10, "x"] = -999.0
    df.loc[5, "x"] = 5000.0  # an outlier every step can take

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="none",
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
        featureEngineering=[{"newColumnName": "new", "strategy": "custom_expression", "expression": expression}],
    )

    assert result["scoring"] == PER_FOLD
    assert sum(fold.left_out_rows for _, _, fold in folds) == 6
    assert sum(len(fold.X_test) for _, _, fold in folds) == 54


@pytest.mark.asyncio
async def test_a_borderline_outlier_in_a_folds_training_rows_does_not_lose_the_fold(tmp_path):
    df = _rows(60)
    assert _with_a_borderline_outlier(df) < 0

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="none",
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
        featureEngineering=[{"newColumnName": "log_x", "strategy": "log_transform", "sourceColumns": ["x"]}],
    )

    assert result["scoring"] == PER_FOLD


@pytest.mark.asyncio
async def test_rows_with_an_empty_value_are_not_left_out_as_outliers(tmp_path, folds):
    df = _rows(60)
    df["x"] = np.linspace(1, 9, 60)
    df.loc[::10, "x"] = -999.0
    df["z"] = np.tile([1.0, 2.0, 3.0], 20)
    df.loc[1::4, "z"] = np.nan

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="none",
        outlierHandling=[{"columnName": c, "strategy": "remove_outliers", "method": "iqr"} for c in ("x", "z")],
        featureEngineering=[{"newColumnName": "log_x", "strategy": "log_transform", "sourceColumns": ["x"]}],
    )

    assert result["scoring"] == PER_FOLD
    assert any("6 row(s) that were also removed from training were left out" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_a_row_removed_for_an_empty_value_does_not_lose_the_fold(tmp_path):
    df = _rows(60)
    df["x"] = np.linspace(1, 9, 60)
    df["price"] = np.linspace(5, 6, 60)
    df.loc[::10, ["x", "price"]] = [np.nan, -999.0]  # broken records

    result = await _train(
        tmp_path, df, **RIDGE, scalingMethod="none", featureColumns=["x", "z", "price"],
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
        featureEngineering=[{"newColumnName": "log_p", "strategy": "log_transform", "sourceColumns": ["price"]}],
    )

    assert result["scoring"] == PER_FOLD


@pytest.mark.asyncio
async def test_a_removed_row_that_becomes_infinite_does_not_stop_a_folds_fit(tmp_path, folds):
    df = _rows(60)
    value = _with_a_borderline_outlier(df)

    result = await _train(
        tmp_path, df, modelType="random_forest", validationSplit=0, randomSeed=3, scalingMethod="none",
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
        featureEngineering=[
            {"newColumnName": "r", "strategy": "custom_expression", "expression": f"1 / (x - ({value!r}))"}
        ],
    )

    assert result["scoring"] == PER_FOLD
    assert all(np.isfinite(fold.X_train.to_numpy()).all() for _, _, fold in folds)
    kept = []
    for train_rows, _, _ in folds:
        x = df["x"].iloc[train_rows]
        q1, q3 = x.quantile(0.25), x.quantile(0.75)
        kept.append(30 in train_rows and value >= q1 - 1.5 * (q3 - q1))
    assert any(kept)  # some fold's own bounds did keep the row

@pytest.mark.asyncio
async def test_time_folds_cover_the_rows_the_model_is_fit_on(tmp_path, folds):
    df = _rows(100)
    df["date"] = pd.date_range("2025-01-01", periods=100, freq="D").strftime("%Y-%m-%d")
    df.loc[:69, "z"] = np.nan  # a sensor that starts late

    result = await _train(
        tmp_path, df, **RIDGE, dateColumn="date", splitMethod="time_based",
        missingValueHandling=[{"columnName": "z", "strategy": "drop_rows"}],
    )

    assert result["scoring"] == PER_FOLD
    assert len(folds) == 5
    assert all(max(train) < min(test) for train, test, _ in folds)


@pytest.mark.asyncio
async def test_the_row_cap_counts_the_rows_the_model_is_fit_on(tmp_path, monkeypatch):
    monkeypatch.setattr(cross_validation, "MAX_ROWS", 40)
    df = _rows(60)
    df.loc[::3, "z"] = np.nan
    drop = [{"columnName": "z", "strategy": "drop_rows"}]

    result = await _train(tmp_path, df, **RIDGE, missingValueHandling=drop)
    assert result["scoring"] == PER_FOLD  # 40 rows are left, so none is cut

    monkeypatch.setattr(cross_validation, "MAX_ROWS", 30)
    result = await _train(tmp_path, df, **RIDGE, missingValueHandling=drop)
    assert result["scoring"] == {**PER_FOLD, "rows": 30}


@pytest.mark.asyncio
async def test_expressions_mean_the_same_in_a_fold_that_misses_a_category(tmp_path, folds):
    df = _rows(60)
    df["date"] = pd.date_range("2025-01-01", periods=60, freq="D").strftime("%Y-%m-%d")
    # In code order: app 0, kiosk 1, shop 2, web 3. The first two only come at the end.
    df["channel"] = ["shop", "web"] * 25 + ["app", "kiosk"] * 5

    await _train(
        tmp_path, df, **RIDGE, scalingMethod="none", dateColumn="date", splitMethod="time_based",
        featureColumns=["x", "z", "channel"],
        categoricalEncoding=[{"columnName": "channel", "strategy": "label"}],
        featureEngineering=[
            {"newColumnName": "is_web", "strategy": "custom_expression", "expression": "(channel == 3) * 1.0"},
            {"newColumnName": "is_app", "strategy": "custom_expression", "expression": '(channel == "app") * 1.0'},
        ],
    )

    assert len(folds) == 5
    for train_rows, test_rows, fold in folds:
        for positions, split in ((train_rows, fold.X_train), (test_rows, fold.X_test)):
            channel = df["channel"].iloc[positions]
            assert split["is_web"].tolist() == (channel == "web").astype(float).tolist()
            assert split["is_app"].tolist() == (channel == "app").astype(float).tolist()
        new = ~df["channel"].iloc[test_rows].isin(df["channel"].iloc[train_rows]).to_numpy()
        assert (fold.X_test["channel"][new] == -1).all()


@pytest.mark.asyncio
async def test_only_rows_the_model_can_use_count_towards_the_folds(tmp_path):
    df = _rows()
    df["usual"] = 0.0
    df.loc[[3, 17, 30], "usual"] = 2.0

    result = await _train(
        tmp_path, df, **RIDGE, targetTransform={"type": "ratio", "baselineColumn": "usual"},
    )

    assert result["metrics"] == {}
    assert any("too few training rows" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_a_category_or_date_order_a_fold_cannot_tell_does_not_lose_the_fold(tmp_path):
    df = _rows(36)
    days = pd.date_range("2024-03-01", periods=36, freq="D")
    df["date"] = days.strftime("%Y-%m-%d")
    df["written"] = days.strftime("%d/%m/%Y")  # the first fold's days could be months
    df["channel"] = ["web", "shop"] * 12 + ["app", "web"] * 6  # "app" first appears late

    result = await _train(
        tmp_path, df, **RIDGE, dateColumn="date", splitMethod="time_based",
        featureColumns=["x", "z", "written", "channel"],
        categoricalEncoding=[{"columnName": "channel", "strategy": "label"}],
        featureEngineering=[
            {"newColumnName": "on", "strategy": "datetime_features", "datetimeColumn": "written"},
            {"newColumnName": "is_app", "strategy": "custom_expression", "expression": 'channel == "app"'},
        ],
    )

    assert result["scoring"] == PER_FOLD


@pytest.mark.asyncio
async def test_removed_rows_do_not_take_a_class_out_of_a_fold(tmp_path):
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"x": rng.normal(size=100), "z": rng.normal(size=100)})
    df["target"] = np.where(df["z"] > 0, "a", "b")
    df.loc[:9, "target"] = "rare"
    df.loc[:7, "x"] = 500.0  # only two rows of this class stay

    result = await _train(
        tmp_path, df, modelType="xgboost", taskType="classification", validationSplit=0,
        outlierHandling=[{"columnName": "x", "strategy": "remove_outliers", "method": "iqr"}],
    )

    assert result["target_classes"] == ["a", "b", "rare"]
    assert result["scoring"] == {**PER_FOLD, "folds": 2}


@pytest.mark.asyncio
async def test_parameters_tied_to_a_column_work_in_a_fold_that_misses_it(tmp_path, folds):
    df = _rows(60)
    df["kind"] = ["a", "b"] * 30
    df.loc[7, "kind"] = "rare"

    result = await _train(
        tmp_path, df, modelType="xgboost", validationSplit=0, featureColumns=["x", "z", "kind"],
        modelParameters={"monotone_constraints": {"kind_rare": 1}},
    )

    assert result["scoring"] == PER_FOLD
    assert len({tuple(fold.X_train.columns) for _, _, fold in folds}) == 1


def test_filling_does_not_touch_the_options_other_runs_use():
    before = pd.get_option("future.no_silent_downcasting")
    seen = []

    class Watched(pd.Series):
        def infer_objects(self, *args, **kwargs):
            seen.append(pd.get_option("future.no_silent_downcasting"))
            return super().infer_objects(*args, **kwargs)

    filled = TrainModelNode._fill_missing(Watched([True, None, False], dtype=object), True)
    assert filled.tolist() == [True, True, False]
    assert filled.dtype == bool
    assert set(seen) <= {before}
    assert TrainModelNode._fill_missing(pd.Series([1.0, np.nan]), 2).tolist() == [1.0, 2.0]
