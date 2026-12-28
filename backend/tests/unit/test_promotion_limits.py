"""When a scheduled run's model is clearly better: by the minimum improvement, on
enough validation rows that neither it nor the live version was trained on.

The gate's other rules are in test_scheduled_run_quality_gate.py. Models here are
trained by the real Train Model node on synthetic rows, and the live version's
file is read by the real model manager. Only its predictions are stubbed.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from app.core.config.settings import ProjectSettings
from app.modules.workflow.engine.nodes.ml import baselines, training_rows
from app.modules.workflow.engine.nodes.ml import quality_gate as gate
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.workflow_state import WorkflowState
from app.services.ml_model_manager import MLModelManager, _load_pickle_sync
from tests.unit.ml_training_fixtures import training_sandbox

RMSE = dict(
    is_classification=False, has_live_version=True, rows=1000, unseen_rows=1000, different_rows=1000,
    min_rows=200, min_improvement=0.05,
)
ACCURACY = {**RMSE, "is_classification": True, "min_improvement": 0.02}


def _decide(args, candidate, live, baseline, **more):
    metric = "accuracy" if args["is_classification"] else "rmse"
    return gate.decide(
        **{**args, **more},
        candidate_metrics={metric: candidate},
        live_metrics=None if live is None else {metric: live},
        baseline_metrics=None if baseline is None else {metric: baseline},
    )


# --- the minimum improvement --------------------------------------------------


@pytest.mark.parametrize(
    "args, candidate, live, baseline, promoted",
    [
        (RMSE, 9.5, 10.0, 20.0, True),  # exactly 5% lower
        (RMSE, 9.51, 10.0, 20.0, False),
        (RMSE, 9.5, 20.0, 9.9, False),  # not enough against the baseline
        (ACCURACY, 0.82, 0.80, 0.5, True),  # exactly 2 points
        (ACCURACY, 0.819, 0.80, 0.5, False),
        (ACCURACY, 0.82, 0.5, 0.81, False),
        (RMSE, 0.0, 0.0, 1.0, False),  # a perfect live version can't be beaten
    ],
)
def test_it_must_beat_both_by_the_minimum(args, candidate, live, baseline, promoted):
    result = _decide(args, candidate, live, baseline)
    assert (result["decision"] == gate.PROMOTED) is promoted


def test_the_reason_says_what_was_needed():
    assert "beat the live version by less than the minimum of 5% lower rmse" in _decide(RMSE, 9.8, 10, 20)["reason"]
    assert (
        "beat the live version and the baseline by less than the minimum of 2 points higher accuracy"
        in _decide(ACCURACY, 0.81, 0.80, 0.80)["reason"]
    )


# --- enough rows --------------------------------------------------------------


def test_too_few_validation_rows():
    assert _decide(RMSE, 1, 10, 20, rows=199, unseen_rows=199, different_rows=199)["reason"] == (
        "It has only 199 validation rows; at least 200 are needed to compare it."
    )
    assert _decide(RMSE, 1, 10, 20, rows=200, unseen_rows=200, different_rows=200)["decision"] == gate.PROMOTED


def test_too_few_rows_neither_version_was_trained_on():
    result = _decide(RMSE, 1, None, 20, unseen_rows=400, different_rows=150)
    assert result["decision"] == gate.KEPT_LIVE
    assert "Only 150 different rows of its 1000 validation rows were not used to train either version" in result["reason"]


def test_too_few_of_them_that_the_live_version_could_score():
    result = _decide(RMSE, 1, 10, 20, unseen_rows=250, skipped_rows=60, candidate_live_metrics={"rmse": 1})
    assert "could score only 190 different rows of its 250 validation rows; at least 200" in result["reason"]


def test_a_cross_validation_score_is_not_compared():
    result = _decide(RMSE, 1, 10, 20, rows=0, unseen_rows=None, different_rows=None)
    assert result["decision"] == gate.KEPT_LIVE
    assert "cross-validation score is made differently" in result["reason"]


def test_the_limits_come_from_the_server_settings(monkeypatch):
    names = ("RMSE_IMPROVEMENT", "ACCURACY_GAIN", "VALIDATION_ROWS")
    for name in names:
        monkeypatch.delenv(f"ML_PROMOTION_MIN_{name}", raising=False)
    read = lambda: [getattr(ProjectSettings(_env_file=None), f"ML_PROMOTION_MIN_{name}") for name in names]  # noqa: E731
    assert read() == [0.05, 0.02, 200]
    monkeypatch.setenv("ML_PROMOTION_MIN_RMSE_IMPROVEMENT", "0.1")
    monkeypatch.setenv("ML_PROMOTION_MIN_VALIDATION_ROWS", "50")
    assert read() == [0.1, 0.02, 50]
    # 5 instead of 0.05 would never promote anything.
    monkeypatch.setenv("ML_PROMOTION_MIN_RMSE_IMPROVEMENT", "5")
    with pytest.raises(ValidationError):
        read()


# --- which rows a model was trained on ----------------------------------------


def _frame(**columns):
    return pd.DataFrame(columns)


def _known(before, after, columns=None):
    """Which rows of `after` a model trained on `before` is known to have seen."""
    columns = columns or list(before.columns)
    hashes = training_rows.row_hashes(after, after.index.to_numpy(), columns)
    known = training_rows.trained_on(training_rows.record(before, before.index.to_numpy(), columns), hashes, columns)
    return None if known is None else known.tolist()


def test_a_row_is_known_again_however_its_column_was_read():
    before = _frame(n=[1, 2, 0], t=["a", "b", "c"])
    after = _frame(t=["a", "b", "b", "c", "b"], n=["9", "2.0", "x", "-0.0", None])
    assert _known(before, after, ["n", "t"]) == [False, True, False, True, False]


@pytest.mark.parametrize(
    "before, after",
    [
        # One other value in the column changes how the rest is read or written.
        ([True, False], ["True", "False"]),
        (["2026-01-01", "2026-01-02"], ["2026-01-01 00:00:00", "2026-01-02 00:00:00"]),
        (["2026-01-01 05:00:00", "2026-01-01 05:00:10"], ["2026-01-01T05:00:00.000", "2026-01-01T05:00:10.000"]),
        (["2026-01-01 05:00:00.5", "2026-01-01 05:00:01"], ["2026-01-01 05:00:00.500000", "2026-01-01 05:00:01.0"]),
        (pd.to_datetime(["2026-01-01 00:00", "2026-01-02 03:00"]), ["2026-01-01", "2026-01-02 03:00:00"]),
        (["2026-01-01T05:00:00Z", "2026-01-02T00:00:00Z"], ["2026-01-01 05:00:00+00:00", "2026-01-02 00:00:00+00:00"]),
        (["2026-01-01T07:00:00+02:00", "2026-01-02"], ["2026-01-01 05:00:00+00:00", "2026-01-02"]),
        (np.array([0.1, 2.3], dtype="float32"), [0.1, 2.3]),
        (pd.array([1, None], dtype="Int64"), [1.0, np.nan]),
        (pd.Categorical(["a", "b"]), ["a", "b"]),
    ],
)
def test_the_same_values_read_another_way(before, after):
    before, after = _frame(a=before), _frame(a=after)
    assert _known(before, after) == [True, True]
    assert _known(after, before) == [True, True]


def test_different_times_are_different_rows():
    before = _frame(a=["2026-01-01 05:00:10", "2026-01-01"])
    assert _known(before, _frame(a=["2026-01-01 05:00:01", "2026-01-01 05:00:00", "2026-01-10"])) == [False] * 3


def test_long_whole_numbers_are_told_apart():
    before = _frame(a=[20260630120000, 1790000000000001])
    assert _known(before, _frame(a=[20260630120000, 20260630120010, 1790000000000002])) == [True, False, False]


def test_the_last_digit_of_a_decimal_does_not_make_a_row_new():
    values = np.random.default_rng(0).normal(size=1000) * 1e3
    before = _frame(a=values)
    assert np.mean(_known(before, _frame(a=np.nextafter(values, np.inf)))) > 0.99
    assert not any(_known(before, _frame(a=values * (1 + 1e-9))))


def test_missing_values_match_each_other_and_not_zero():
    after = _frame(n=[np.nan, 0.0, np.nan], t=[None, None, "None"])
    assert _known(_frame(n=[np.nan], t=[None]), after) == [True, False, False]


def test_values_swapped_between_columns_are_another_row():
    assert _known(_frame(a=[1], b=[2]), _frame(a=[2], b=[1])) == [False]


@pytest.mark.parametrize("saved", [None, {}, {"format": 99, "hashes": b""}, "x"])
def test_no_usable_record(saved):
    assert training_rows.trained_on(saved, np.zeros(1, dtype=np.uint64), ["a"]) is None


def test_a_record_of_other_columns_is_not_used():
    saved = training_rows.record(_frame(a=[1]), np.arange(1), ["a"])
    assert training_rows.trained_on(saved, np.zeros(1, dtype=np.uint64), ["a", "b"]) is None


def test_whole_number_dates_do_not_date_the_training():
    """20260630 is read as a moment in 1970, so every row would look later."""
    metadata = {"date_ranges": {"training": {"end": "1970-01-01"}}, "recipe": {"data": {"date_column": "day"}}}
    dates = pd.Series(pd.to_datetime([20260630, 20260701]))
    assert training_rows.dated_by_the_end_of_training(metadata, "day", dates, np.arange(2)) is None


def test_hashes_are_spread_out():
    grid = pd.DataFrame([(i, j) for i in range(300) for j in range(300)], columns=["a", "b"])
    assert len(np.unique(training_rows.row_hashes(grid, grid.index.to_numpy(), ["a", "b"]))) == len(grid)


# --- a real live version and a real run ---------------------------------------


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    manager = MLModelManager()
    for name in ("_cached_models", "_loading_locks", "_validated_files"):
        monkeypatch.setattr(manager, name, {})
    return training_sandbox(monkeypatch, tmp_path)


def _rows(n, seed, start="2026-01-01"):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=n)
    return pd.DataFrame(
        {"day": pd.date_range(start, periods=n, freq="h").astype(str), "x": x, "y": 3 * x + rng.normal(0, 0.1, n)}
    )


def _node():
    return TrainModelNode(node_id=str(uuid.uuid4()), node_config={}, state=WorkflowState(workflow={}))


async def _train(sandbox, df, node=None, **config):
    path = sandbox / "train" / f"{uuid.uuid4()}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    result = await (node or _node()).process(
        {
            "name": "m",
            "fileUrl": str(path),
            "modelType": "linear_regression",
            "targetColumn": "y",
            "featureColumns": ["x"],
            "validationSplit": 0.2,
            **config,
        }
    )
    assert result.get("success", True) is not False, result
    return result


def _saved_file(sandbox):
    return str(max((sandbox / "ml_models").rglob("*.pkl"), key=lambda p: p.stat().st_mtime_ns))


async def _gate(sandbox, df, live_file, live_error=1.0, **config):
    """A scheduled run of this data against that live file, whose predictions are
    off by live_error. Returns the run's gate decision and the rows it was asked for."""
    live = SimpleNamespace(
        id=uuid.uuid4(), name="m", model_type=config.get("modelType", "linear_regression"), features=["x"], target_variable="y",
        inference_params=None, pkl_file=live_file, pkl_file_id=None, active_version_id=uuid.uuid4(),
        updated_at=pd.Timestamp("2026-01-01", tz="UTC").to_pydatetime(),
    )
    service = MagicMock()
    service.get_by_id = AsyncMock(return_value=live)
    asked = []

    async def predict(payload):
        x = payload["inferenceInputs"]["x"]
        asked.extend(x)
        return {"prediction": [3 * value + live_error for value in x]}

    node = _node()
    node.state.initial_values = {
        gate.QUALITY_GATE_INPUT: True, "pipeline_run_id": str(uuid.uuid4()), "model_id": str(live.id),
    }
    real = TrainModelNode._run_quality_gate

    async def with_services(self, **kwargs):
        with patch("app.dependencies.injector.injector.get", return_value=service), patch(
            "app.modules.workflow.engine.nodes.ml.ml_model_inference_node.MLModelInferenceNode",
            return_value=SimpleNamespace(process=predict),
        ):
            return await real(self, **kwargs)

    module = "app.modules.workflow.engine.nodes.ml.train_model_node"
    with patch.object(TrainModelNode, "_run_quality_gate", with_services), patch(
        f"{module}._ml_redesign_on", AsyncMock(return_value=True)
    ):
        result = await _train(sandbox, df, node, **config)
    return result.get("quality_gate"), asked


@pytest.mark.asyncio
async def test_a_random_split_compares_only_on_rows_neither_was_trained_on(sandbox):
    old, new = _rows(1000, 1), _rows(1000, 2, "2027-01-01")
    await _train(sandbox, old)
    live_file = _saved_file(sandbox)
    record = _load_pickle_sync(live_file)["metadata"][training_rows.RECORD_KEY]
    trained = training_rows.trained_on(record, training_rows.row_hashes(old, old.index.to_numpy(), ["x", "y"]), ["x", "y"])
    assert trained.sum() == 800

    decision, asked = await _gate(sandbox, pd.concat([old, new], ignore_index=True), live_file)

    assert decision["decision"] == gate.PROMOTED, decision
    assert decision["rows"] == 400 and 200 <= decision["unseen_rows"] < 400
    assert len(asked) == decision["unseen_rows"]
    assert not set(np.round(old["x"][trained], 9)) & set(np.round(asked, 9))
    assert f"on the {len(asked)} of 400 validation rows neither version was trained on" in decision["reason"]


@pytest.mark.asyncio
async def test_a_random_split_with_little_new_data_keeps_the_live_version(sandbox):
    old = _rows(1000, 1)
    await _train(sandbox, old)
    decision, asked = await _gate(sandbox, old, _saved_file(sandbox), randomSeed=7)
    assert decision["decision"] == gate.KEPT_LIVE
    assert "were not used to train either version" in decision["reason"]
    assert asked == []


@pytest.mark.asyncio
async def test_a_live_version_scored_by_cross_validation_was_trained_on_every_row(sandbox):
    old = _rows(1500, 1)
    await _train(sandbox, old, validationSplit=0)
    decision, _ = await _gate(sandbox, old, _saved_file(sandbox))
    assert decision["decision"] == gate.KEPT_LIVE and decision["unseen_rows"] == 0


@pytest.mark.asyncio
async def test_a_run_without_a_validation_split_is_not_promoted(sandbox):
    old = _rows(1500, 1)
    await _train(sandbox, old)
    decision, _ = await _gate(sandbox, old, _saved_file(sandbox), validationSplit=0)
    assert decision["decision"] == gate.KEPT_LIVE
    assert "cross-validation" in decision["reason"]


@pytest.mark.asyncio
async def test_repeated_rows_do_not_count_as_unseen(sandbox):
    """The new rows repeat a few values, so its validation rows equal rows it was trained on."""
    await _train(sandbox, _rows(500, 1))
    live_file = _saved_file(sandbox)
    repeated = pd.concat([_rows(20, 5)] * 100, ignore_index=True)
    decision, _ = await _gate(sandbox, repeated, live_file)
    assert decision["rows"] == 400 and decision["unseen_rows"] == 0
    assert decision["decision"] == gate.KEPT_LIVE


def _without_record(live_file, monkeypatch):
    """The live file as one saved before rows were recorded."""
    load = MLModelManager._load_model_from_file

    async def older(self, path):
        payload = await load(self, path)
        payload["metadata"].pop(training_rows.RECORD_KEY)
        return payload

    manager = MLModelManager()
    monkeypatch.setattr(manager, "_load_model_from_file", older.__get__(manager))


@pytest.mark.asyncio
async def test_no_record_of_the_live_versions_rows_keeps_it(sandbox, monkeypatch):
    await _train(sandbox, _rows(1000, 1))
    live_file = _saved_file(sandbox)
    _without_record(live_file, monkeypatch)
    decision, asked = await _gate(sandbox, _rows(1500, 2), live_file)
    assert decision["decision"] == gate.KEPT_LIVE
    assert "no usable record of which rows it was trained on" in decision["reason"]
    assert asked == []


@pytest.mark.asyncio
async def test_an_older_time_split_version_is_known_by_its_last_training_date(sandbox, monkeypatch):
    time_split = dict(splitMethod="time_based", dateColumn="day")
    rows = _rows(3000, 1)
    await _train(sandbox, rows[:2000], **time_split)
    live_file = _saved_file(sandbox)
    _without_record(live_file, monkeypatch)

    decision, asked = await _gate(sandbox, rows, live_file, **time_split)
    assert decision["unseen_rows"] == 600 and len(asked) == 600
    assert decision["decision"] == gate.PROMOTED

    # On the same rows with a random split, nothing dates them.
    decision, _ = await _gate(sandbox, rows, live_file)
    assert "no usable record" in decision["reason"]


@pytest.mark.asyncio
async def test_a_time_split_tells_equal_values_on_other_days_apart(sandbox):
    time_split = dict(splitMethod="time_based", dateColumn="day")
    rows = _rows(3000, 1)
    # Ten different (x, y) in all, so without the date every row would look seen.
    rows["x"] = np.arange(3000) % 10
    rows["y"] = rows["x"] * 3.0
    await _train(sandbox, rows[:2000], **time_split)
    decision, _ = await _gate(sandbox, rows, _saved_file(sandbox), **time_split)
    assert decision["unseen_rows"] == 600 and decision["decision"] == gate.PROMOTED, decision


@pytest.mark.asyncio
async def test_copies_of_a_few_new_rows_are_not_enough_rows(sandbox):
    time_split = dict(splitMethod="time_based", dateColumn="day")
    rows = _rows(1500, 2)
    # The latest 300 rows are one reading exported again and again.
    rows.loc[1200:, ["day", "x", "y"]] = ["2027-01-01 00:00:00", 0.5, 1.5]
    live = _rows(500, 1)
    await _train(sandbox, live, **time_split)
    decision, _ = await _gate(sandbox, rows, _saved_file(sandbox), **time_split)
    assert decision["unseen_rows"] == 300 and decision["decision"] == gate.KEPT_LIVE
    assert "Only 1 different rows" in decision["reason"]


@pytest.mark.asyncio
async def test_a_column_dropped_for_missing_values_does_not_stop_the_check(sandbox):
    def with_gaps(rows):
        return rows.assign(gappy=np.where(np.arange(len(rows)) % 2, 1.0, np.nan))

    config = dict(
        featureColumns=["x", "gappy"], missingValueHandling=[{"columnName": "gappy", "strategy": "drop_column"}]
    )
    old = with_gaps(_rows(1000, 1))
    await _train(sandbox, old, **config)
    both = pd.concat([old, with_gaps(_rows(1000, 2))], ignore_index=True)
    decision, _ = await _gate(sandbox, both, _saved_file(sandbox), **config)
    assert decision["decision"] == gate.PROMOTED, decision


@pytest.mark.asyncio
async def test_copies_of_training_rows_do_not_carry_a_model_past_the_baseline(sandbox):
    """A forest knows the copies by heart, but does no better than the average on new rows."""
    forest = dict(modelType="random_forest")
    live = _rows(500, 1)
    live["y"] += 100
    await _train(sandbox, live, **forest)
    rows = _rows(4000, 2)
    rows["y"] = np.random.default_rng(3).normal(size=4000)
    copied = pd.concat([rows, rows[:2500], rows[:2500]], ignore_index=True)
    decision, _ = await _gate(sandbox, copied, _saved_file(sandbox), live_error=100, **forest)
    assert decision["unseen_rows"] < decision["rows"] / 2
    assert decision["decision"] == gate.KEPT_LIVE and "did not beat the baseline" in decision["reason"], decision


@pytest.mark.asyncio
async def test_a_time_split_tells_equal_values_in_other_groups_apart(sandbox):
    time_split = dict(splitMethod="time_based", dateColumn="day", groupColumn="place", featureColumns=["x"])
    hours = _rows(20, 1)["day"]
    rows = pd.DataFrame([(day, f"p{place}", i % 5, (i % 5) * 3.0) for i, day in enumerate(hours) for place in range(100)],
                        columns=["day", "place", "x", "y"])
    await _train(sandbox, rows[:1000], **time_split)
    decision, _ = await _gate(sandbox, rows, _saved_file(sandbox), **time_split)
    assert decision["unseen_rows"] == 400 and decision["decision"] == gate.PROMOTED, decision


def test_repeats_do_not_count_towards_the_rows_the_live_version_could_score():
    decision = _decide(
        RMSE, 1, 2, 20, unseen_rows=700, different_rows=210, skipped_rows=200, different_scored_rows=10,
        candidate_live_metrics={"rmse": 1},
    )
    assert decision["decision"] == gate.KEPT_LIVE
    assert "could score only 10 different rows of its 700" in decision["reason"]


def test_the_baseline_stays_the_same_one_on_fewer_rows():
    """Most rows have a value a week earlier, but not most of those it is scored on."""
    dates = pd.Series(pd.date_range("2026-01-01", periods=600, freq="h"))
    target = pd.Series(np.arange(600.0) % 168)
    target[300:340] = np.nan
    ids = np.arange(400, 600)
    args = dict(
        is_classification=False, y_train=target[:400].dropna(), y_val=target[ids], model_metrics={"rmse": 1.0},
        full_target=target, row_dates=dates, val_row_ids=ids,
    )
    only = np.isin(ids, np.arange(468, 518))
    whole, part = baselines.score_baseline(**args), baselines.score_baseline(**args, only=only)
    assert whole["method"] == part["method"] == baselines.SAME_TIME_LAST_WEEK
    assert part["rmse"] > whole["rmse"]


@pytest.mark.asyncio
async def test_a_live_version_as_good_stays_live(sandbox):
    old = _rows(1000, 1)
    await _train(sandbox, old)
    decision, _ = await _gate(
        sandbox, pd.concat([old, _rows(1000, 2)], ignore_index=True), _saved_file(sandbox), live_error=0.02
    )
    assert decision["decision"] == gate.KEPT_LIVE
    assert "beat the live version by less than the minimum of 5% lower rmse" in decision["reason"], decision["reason"]
