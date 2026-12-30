"""A pipeline run's training data is compared with the last completed run's before it trains."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from app.modules.workflow import training_jobs
from app.modules.workflow.engine.nodes.ml import data_checks as checks
from app.schemas.ml_model_pipeline import MLModelPipelineRunRead
from app.tasks import ml_model_pipeline_tasks as tasks
from tests.unit.test_register_trained_model_ratio_params import _pipeline_node

NOW = pd.Timestamp("2026-12-30", tz="UTC")


def frame(rows=1000, start="2026-01-01", seed=1, **changes):
    rng = np.random.default_rng(seed)
    data = pd.DataFrame({
        "day": pd.date_range(start, periods=rows, freq="h").strftime("%Y-%m-%d %H:%M:%S"),
        "n": rng.normal(10, 2, rows), "city": rng.choice(["a", "b", "c"], rows), "y": rng.normal(0, 1, rows),
    })
    return data.assign(**changes)


USED = ["n", "city", "y", "day"]


def compare(before, after, configured=None, used=USED, date="day"):
    old = json.loads(json.dumps(checks.profile(before, used, date, NOW)))  # as the database gives it back
    return checks.check(after, checks.profile(after, used, date, NOW), old, used, configured)


def names(found):
    return [(f["check"], f["action"], f["column"]) for f in found]


LATER = "2026-03-01"


def test_new_data_of_the_same_kind_finds_nothing():
    assert compare(frame(), frame(start=LATER, seed=2)) == []


def test_a_used_column_that_is_missing_stops_the_run_and_an_unused_one_does_not():
    after = frame(start=LATER, seed=2)
    found = compare(frame(), after.drop(columns="city"))
    assert names(found) == [("columns", "stop", "city")]
    assert (found[0]["expected"], found[0]["found"]) == ("in the data", "missing")
    assert compare(frame(extra=1), after) == []


def test_a_column_the_model_did_not_use_before_is_not_compared():
    before = checks.profile(frame(), ["n", "y"], None, NOW)
    after = frame(rows=990, seed=2)
    assert checks.check(after, checks.profile(after, ["n", "y", "city"], None, NOW), before, ["n", "y", "city"], None) == []


def test_a_changed_type_stops_the_run():
    after = frame(start=LATER, seed=2)
    found = compare(frame(), after.assign(n=after["n"].astype(str) + " km"))
    assert names(found) == [("types", "stop", "n")]
    assert (found[0]["expected"], found[0]["found"]) == ("numbers", "text")


@pytest.mark.parametrize("before, after, changed", [
    ([1, 2, 3], [1.5, 2.0, None], False),
    ([True, False, True], ["True", None, "False"], False),
    ([True, False, True], pd.array([True, None, False], dtype="boolean"), False),
    ([1, 2, 3], pd.array([1, None, 3], dtype="Int64"), False),
    (["2026-01-01", "2026-01-02", None], pd.to_datetime(["2026-01-03", "2026-01-04", None]), False),
    ([None, None, None], [1, 2, 3], False),
    ([1, 2, 3], ["1", "2", "x"], True),
    (["2026-01-01"] * 3, ["01/02/2026"] * 3, True),
])
def test_what_counts_as_the_same_type(before, after, changed):
    off = {c: {"action": "off"} for c in ("newDates", "duplicates", "missing", "shift")}
    found = compare(pd.DataFrame({"v": before}), pd.DataFrame({"v": after}), off, ["v"], None)
    assert bool(found) is changed


@pytest.mark.parametrize("rows, stopped", [(500, False), (499, True), (0, True), (5000, False)])
def test_rows_that_fell_by_more_than_half_stop_the_run(rows, stopped):
    found = compare(frame(), frame(rows=rows, start=LATER, seed=2))
    assert [f["check"] for f in found] == (["rows"] if stopped else [])
    if stopped:
        assert found[0]["expected"] == "at least 500 rows" and found[0]["found"] == f"{rows:,} rows"


def test_no_new_dates_stops_the_run():
    found = compare(frame(), frame(seed=2))
    assert names(found) == [("newDates", "stop", "day")]
    assert "2026-02-11 15:00" in found[0]["expected"] and "2026-02-11 15:00" in found[0]["found"]


def test_one_mistyped_date_far_ahead_does_not_hide_later_new_dates():
    before = frame()
    before.loc[5, "day"] = "2099-01-01 00:00:00"
    assert compare(before, frame(start=LATER, seed=2)) == []


def test_dates_written_day_first_are_checked_too():
    day_first = [f"{d:02d}/{m:02d}/2026" for m in (1, 2) for d in range(1, 29)]
    before = pd.DataFrame({"v": range(56), "day": day_first})
    assert [f["check"] for f in compare(before, before, None, ["v", "day"])] == ["newDates"]
    after = before.assign(day=[d.replace("/02/", "/03/") for d in day_first])
    assert compare(before, after, None, ["v", "day"]) == []


def test_planned_dates_do_not_make_an_unchanged_file_look_new():
    bookings = pd.DataFrame({"v": range(365), "day": pd.date_range("2026-01-01", periods=365).strftime("%Y-%m-%d")})
    march, later = pd.Timestamp("2026-03-01", tz="UTC"), pd.Timestamp("2026-03-06", tz="UTC")
    before = checks.profile(bookings, ["v"], "day", march)
    found = checks.check(bookings, checks.profile(bookings, ["v"], "day", later), before, ["v"], None)
    assert [f["check"] for f in found] == ["newDates"]
    more = pd.concat([bookings, pd.DataFrame({"v": [1], "day": ["2026-03-04"]})])
    assert checks.check(more, checks.profile(more, ["v"], "day", later), before, ["v"], None) == []


def test_a_date_column_nothing_can_read_is_said():
    data = pd.DataFrame({"v": range(5), "day": ["soon"] * 5})
    found = compare(data, data, None, ["v"])
    assert names(found) == [("newDates", "warn", "day")] and "not checked" in found[0]["message"]


def test_a_few_unreadable_dates_are_missing_dates_not_another_type():
    after = frame(start=LATER, seed=2)
    after.loc[3, "day"] = "unknown"
    assert compare(frame(), after) == []


def test_without_a_date_column_dates_are_not_checked():
    assert compare(frame(), frame(seed=2), used=["n", "city", "y"], date=None) == []


def test_more_copies_and_more_missing_values_warn():
    after = frame(start=LATER, seed=2)
    after = pd.concat([after.iloc[:850], after.iloc[:150]], ignore_index=True)
    after.loc[:149, "n"] = np.nan
    after.loc[850:, "n"] = np.nan
    found = compare(frame(), after)
    assert names(found) == [("duplicates", "warn", None), ("missing", "warn", "n")]
    assert (found[0]["expected"], found[0]["found"]) == ("below 10%", "15%")
    assert (found[1]["expected"], found[1]["found"]) == ("below 10%", "30%")
    assert checks.stop_message(found) is None


def test_values_that_moved_clearly_warn():
    after = frame(start=LATER, seed=2)
    found = compare(frame(), after.assign(n=after["n"] + 5, city=after["city"].replace("a", "new")))
    assert names(found) == [("shift", "warn", "n"), ("shift", "warn", "city")]
    assert "median" in found[0]["found"]


def test_a_few_rows_of_the_same_data_are_not_called_a_shift():
    rng = np.random.default_rng(7)
    for _ in range(300):
        a, b = (pd.DataFrame({"v": rng.normal(0, 1, 30)}) for _ in range(2))
        assert compare(a, b, None, ["v"], None) == []


@pytest.mark.parametrize("before, after", [
    ([1] * 475 + [0] * 25, [0] * 500), ([0] * 475 + [1] * 25, [1] * 500), ([5] * 500, [0] * 500),
])
def test_a_flag_that_flips_is_a_shift(before, after):
    off = {"duplicates": {"action": "off"}}
    found = compare(pd.DataFrame({"v": before}), pd.DataFrame({"v": after}), off, ["v"], None)
    assert names(found) == [("shift", "warn", "v")]


def test_a_constant_column_that_starts_to_vary_is_a_shift():
    before, after = pd.DataFrame({"v": [1.0] * 500}), pd.DataFrame({"v": np.arange(500.0)})
    off = {"duplicates": {"action": "off"}}
    assert names(compare(before, after, off, ["v"], None)) == [("shift", "warn", "v")]


def test_a_column_of_ids_is_not_a_shift():
    before = pd.DataFrame({"v": [f"id{i}" for i in range(500)]})
    after = pd.DataFrame({"v": [f"id{i}" for i in range(500, 1000)]})
    assert compare(before, after, None, ["v"], None) == []


def test_the_node_can_change_or_turn_off_each_check():
    after = frame(rows=400, start=LATER, seed=2)
    assert names(compare(frame(), after, {"rows": {"action": "warn"}})) == [("rows", "warn", None)]
    assert compare(frame(), after, {"rows": {"action": "stop", "limit": 70}}) == []
    assert compare(frame(), after, {"rows": {"action": "off"}}) == []


@pytest.mark.parametrize("configured", [None, [], {"rows": "off"}, {"rows": {"action": "x", "limit": "much"}},
                                        {"rows": {"limit": 0}}, {"rows": {"limit": 400}}, {"rows": {"limit": True}}])
def test_a_setting_that_makes_no_sense_keeps_the_default(configured):
    assert checks.settings(configured) == checks.DEFAULTS


def test_the_profile_holds_no_text_values():
    saved = json.dumps(checks.profile(frame(city="Jane Doe"), USED, "day", NOW))
    assert "Jane" not in saved


@pytest.mark.parametrize("node, column", [
    ({"dataChecks": {"dateColumn": "chosen"}, "dateColumn": "split"}, "chosen"),
    ({"dataChecks": {"dateColumn": "chosen", "newDates": {"action": "off"}}}, None),
    ({"dateColumn": "split"}, "split"),
    ({"featureEngineering": [{"strategy": "datetime_features", "datetimeColumn": "d"}]}, "d"),
    ({"featureEngineering": [{"strategy": "datetime_features", "datetimeColumn": c} for c in "de"]}, None),
    ({}, None),
])
def test_the_date_column(node, column):
    assert checks.date_column_for(node) == column


def test_a_first_run_saves_its_profile_and_finds_nothing():
    result = checks.run(frame(), USED, "day", None, {}, "n1")
    assert result["results"] == [] and result["compared_with"] is None and checks.usable(result["profile"])
    earlier = {"n1": {"run_id": "r", "profile": result["profile"]}}
    again = checks.run(frame(), USED, "day", None, earlier, "n1")
    assert again["compared_with"] == "r" and [r["check"] for r in again["results"]] == ["newDates"]
    # Another Train Model node of the workflow has its own data.
    assert checks.run(frame(), USED, "day", None, earlier, "n2")["results"] == []


# --- Train Model ------------------------------------------------------------


async def _process(node, df, earlier, **config):
    with patch("app.modules.workflow.engine.nodes.ml.training_data_storage.load_training_csv", AsyncMock(return_value=df)), \
            checks.checking_against(earlier):
        return await node.process({
            "name": "m", "modelType": "linear_regression", "fileUrl": "x.csv", "targetColumn": "y",
            "featureColumns": ["n", "city"], "validationSplit": 0.2, **config,
        })


def _recorded(node):
    recorded = {}
    node.state.annotate_node_execution = lambda node_id, **extra: recorded.update(extra)
    return recorded


@pytest.mark.asyncio
async def test_a_failed_check_ends_train_model_before_it_trains():
    node = _pipeline_node()
    recorded = _recorded(node)
    before = checks.profile(frame(), ["n", "city", "y"], None, NOW)
    earlier = {node.node_id: {"run_id": "r1", "profile": before}}
    with patch.object(node, "_is_classification_task", side_effect=AssertionError("it went on to train")):
        result = await _process(node, frame().drop(columns="city"), earlier)
    assert result["success"] is False and "model_file_path" not in result
    assert result["error"].startswith('Data check stopped this run before training: Column "city" is missing.')
    assert names(recorded["data_checks"]["results"]) == [("columns", "stop", "city")]
    assert recorded["data_checks"]["compared_with"] == "r1"


@pytest.mark.asyncio
async def test_warnings_are_kept_when_the_training_fails_after_them():
    node = _pipeline_node()
    recorded = _recorded(node)
    earlier = {node.node_id: {"run_id": "r1", "profile": checks.profile(frame(), ["n", "city", "y"], None, NOW)}}
    result = await _process(node, frame().drop(columns="city"), earlier, dataChecks={"columns": {"action": "warn"}})
    assert result["error"].startswith("Columns not found in data")
    assert names(recorded["data_checks"]["results"]) == [("columns", "warn", "city")]


@pytest.mark.asyncio
async def test_with_the_checks_off_nothing_is_recorded():
    node = _pipeline_node()
    recorded = _recorded(node)
    result = await _process(node, frame().drop(columns="city"), None)
    assert result["error"].startswith("Columns not found in data") and not recorded


# --- the run ----------------------------------------------------------------


def _run_output(checked, node="n1", success=True):
    entry = {"type": "trainModelNode", "output": {"success": success}, "data_checks": checked}
    return {"output": {"success": success}, "state": {"output": {"success": success}, "nodeExecutionStatus": {node: entry}}}


def test_a_stopped_node_fails_the_run_even_when_another_one_trained():
    found = [{"check": "rows", "action": "stop", "column": None, "message": "Fewer.", "expected": "5", "found": "1"}]
    output = _run_output({"results": found, "profile": {}})
    output["output"] = {"success": True, "model_file_path": "m.pkl"}
    assert tasks._training_succeeded(output) is False
    assert "Expected 5, found 1." in tasks._summarize_run_failure(output)
    warned = [{**found[0], "action": "warn"}]
    assert tasks._training_succeeded(_run_output({"results": warned, "profile": {}})) is True


def _session():
    session = MagicMock()
    session.begin_nested.return_value = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    return session


async def _earlier(outputs, switch=True):
    run = SimpleNamespace(pipeline_config_id=uuid4())
    repo = MagicMock(latest_completed_outputs=AsyncMock(return_value=outputs))
    with patch("app.services.feature_flag.FeatureFlagService.is_enabled", AsyncMock(return_value=switch)), \
            patch.object(tasks, "MLModelPipelineRunRepository", return_value=repo):
        return await tasks._earlier_run_for_data_checks(_session(), run)


@pytest.mark.asyncio
async def test_each_node_is_compared_with_the_last_run_that_saved_its_profile():
    old, newer, newest = uuid4(), uuid4(), uuid4()
    first, second = (checks.profile(frame(rows=n), USED, "day", NOW) for n in (10, 20))
    outputs = [
        (newest, {"output": {"success": True}}),
        (newer, _run_output({"results": [], "profile": second}, "b")),
        (old, {"state": {"nodeExecutionStatus": {n: {"data_checks": {"profile": first}} for n in "ab"}}}),
    ]
    assert await _earlier(outputs) == {
        "a": {"run_id": str(old), "profile": first}, "b": {"run_id": str(newer), "profile": second},
    }
    assert await _earlier([]) == {}
    assert await _earlier(outputs, switch=False) is None


def test_the_api_gives_the_checks_without_the_profile():
    output = _run_output({"results": [1], "compared_with": "r", "profile": {"rows": 1}})
    run = MLModelPipelineRunRead(
        id=uuid4(), model_id=uuid4(), pipeline_config_id=uuid4(), workflow_id=uuid4(), status="completed",
        execution_output=output, created_at=NOW, updated_at=NOW,
    )
    assert "profile" not in json.dumps(run.execution_output)
    assert training_jobs.data_check_results(run.execution_output) == {"n1": {"results": [1], "compared_with": "r"}}
    # What is stored is left as it was.
    assert training_jobs.data_check_results(output)["n1"]["profile"] == {"rows": 1}
