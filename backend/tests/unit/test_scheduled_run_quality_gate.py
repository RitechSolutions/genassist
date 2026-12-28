"""GEN-86 (item 1.5): with the ML redesign switch on, a scheduled run's candidate
is promoted automatically only when it beats the live version and the baseline
on the same validation rows, and never when its inputs changed."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import quality_gate as gate
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.tasks.ml_model_pipeline_tasks import _quality_gate_input
from tests.unit.test_register_trained_model_ratio_params import _make_node, _patch_dependencies


@pytest.fixture(autouse=True)
def any_improvement_on_any_rows(monkeypatch):
    """These tests are about the comparison itself, on a few rows. The limits, and
    leaving out rows a version was trained on, are in test_promotion_limits.py."""
    monkeypatch.setattr(settings, "ML_PROMOTION_MIN_VALIDATION_ROWS", 1)
    monkeypatch.setattr(settings, "ML_PROMOTION_MIN_RMSE_IMPROVEMENT", 0.0)
    monkeypatch.setattr(settings, "ML_PROMOTION_MIN_ACCURACY_GAIN", 0.0)

    async def every_row(self, live, ml_service, own_record, df, row_ids, *args):
        return np.ones(len(row_ids), dtype=bool), np.arange(len(row_ids)), None

    monkeypatch.setattr(TrainModelNode, "_rows_not_trained_on", every_row)


REGRESSION = dict(is_classification=False, has_live_version=True, rows=10)


# --- the decision -----------------------------------------------------------


def test_a_candidate_that_beats_the_live_version_and_the_baseline_is_promoted():
    result = gate.decide(
        **REGRESSION,
        candidate_metrics={"rmse": 8.0},
        live_metrics={"rmse": 9.0},
        baseline_metrics={"rmse": 12.0},
    )
    assert result["decision"] == gate.PROMOTED
    assert (result["metric"], result["candidate"], result["live"], result["baseline"]) == ("rmse", 8.0, 9.0, 12.0)


@pytest.mark.parametrize(
    "live, baseline, loser",
    [(7.0, 12.0, "the live version"), (9.0, 7.5, "the baseline"), (8.0, 12.0, "the live version")],
)
def test_a_candidate_that_does_not_beat_both_keeps_the_live_version(live, baseline, loser):
    result = gate.decide(
        **REGRESSION,
        candidate_metrics={"rmse": 8.0},
        live_metrics={"rmse": live},
        baseline_metrics={"rmse": baseline},
    )
    assert result["decision"] == gate.KEPT_LIVE
    assert loser in result["reason"]


def test_classification_compares_accuracy_where_higher_is_better():
    args = dict(is_classification=True, has_live_version=True, baseline_metrics={"accuracy": 0.6})
    assert gate.decide(**args, candidate_metrics={"accuracy": 0.9}, live_metrics={"accuracy": 0.8})[
        "decision"
    ] == gate.PROMOTED
    assert gate.decide(**args, candidate_metrics={"accuracy": 0.7}, live_metrics={"accuracy": 0.8})[
        "decision"
    ] == gate.KEPT_LIVE


def test_changed_inputs_are_never_promoted_automatically_even_when_better():
    result = gate.decide(
        **REGRESSION,
        candidate_metrics={"rmse": 1.0},
        live_metrics={"rmse": 9.0},
        baseline_metrics={"rmse": 12.0},
        inputs_changed=["features"],
    )
    assert result["decision"] == gate.KEPT_LIVE
    assert "inputs changed (features)" in result["reason"]


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(candidate_metrics={}, live_metrics={"rmse": 9.0}, baseline_metrics={"rmse": 12.0}),
        dict(candidate_metrics={"rmse": 1.0}, live_metrics={"rmse": 9.0}, baseline_metrics=None),
        dict(candidate_metrics={"rmse": 1.0}, live_metrics=None, baseline_metrics={"rmse": 12.0}, live_error="boom"),
        dict(candidate_metrics={"rmse": float("nan")}, live_metrics={"rmse": 9.0}, baseline_metrics={"rmse": 12.0}),
    ],
)
def test_what_the_gate_cannot_check_keeps_the_live_version(kwargs):
    assert gate.decide(**REGRESSION, **kwargs)["decision"] == gate.KEPT_LIVE


def test_a_model_with_no_live_version_only_has_to_beat_the_baseline():
    result = gate.decide(
        is_classification=False,
        has_live_version=False,
        candidate_metrics={"rmse": 8.0},
        baseline_metrics={"rmse": 12.0},
    )
    assert result["decision"] == gate.PROMOTED


def test_inputs_compare_feature_sets_not_their_order():
    live = gate.model_inputs("xgboost", ["a", "b"], "y", None)
    assert gate.changed_inputs(live, gate.model_inputs("XGBoost", ["b", "a"], "y", "")) == []
    assert gate.changed_inputs(live, gate.model_inputs("xgboost", ["a", "c"], "z", "base")) == [
        "features",
        "target",
        "ratio baseline column",
    ]


def test_validation_inputs_take_the_raw_rows_with_missing_values_as_none():
    df = pd.DataFrame({"a": [1.0, np.nan, 3.0], "b": ["x", "y", None]})
    assert gate.validation_inputs(df, np.array([2, 1]), ["a", "b"]) == {"a": [3.0, None], "b": [None, "y"]}


def test_labels_compare_across_types():
    # A target read as decimals in one training and as integers in another.
    scored = gate.score_on_live_rows(["1", "0", "1"], [1.0, 0.0, 0.0], None, True)
    assert scored["live"]["accuracy"] == pytest.approx(2 / 3)
    assert gate.label_key("yes") == "yes" and gate.label_key(1) == gate.label_key("1.0")


def test_live_and_candidate_are_compared_on_the_rows_the_live_version_scored():
    scored = gate.score_on_live_rows([1.0, None, 3.0], [1.0, 2.0, 1.0], [1.0, 9.0, 1.0], False)
    assert (scored["scored"], scored["skipped"]) == (2, 1)
    assert scored["live"]["rmse"] == pytest.approx(2 ** 0.5)
    assert scored["candidate"]["rmse"] == pytest.approx(0.0)


def test_a_live_version_that_scored_too_few_rows_keeps_the_candidate():
    result = gate.decide(
        **{**REGRESSION, "rows": 10},
        candidate_metrics={"rmse": 1.0},
        live_metrics={"rmse": 9.0},
        baseline_metrics={"rmse": 12.0},
        candidate_live_metrics={"rmse": 1.0},
        skipped_rows=6,
    )
    assert result["decision"] == gate.KEPT_LIVE
    assert "only 4 of its 10" in result["reason"]


def test_against_the_live_version_the_candidates_score_on_the_same_rows_decides():
    result = gate.decide(
        **{**REGRESSION, "rows": 10},
        candidate_metrics={"rmse": 1.0},
        live_metrics={"rmse": 5.0},
        baseline_metrics={"rmse": 12.0},
        candidate_live_metrics={"rmse": 6.0},
        skipped_rows=2,
    )
    assert result["decision"] == gate.KEPT_LIVE


# --- Train Model: scoring the live version on the same rows ------------------


def _live_model(**overrides):
    values = dict(
        id=uuid.uuid4(),
        model_type="linear_regression",
        features=["x"],
        target_variable="y",
        inference_params=None,
        pkl_file_id=str(uuid.uuid4()),
        pkl_file=None,
        active_version_id=uuid.uuid4(),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


async def _run_gate(node, live, metrics, baseline, predictions=None, error=None, process=None, **overrides):
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0], "y": [1.0, 2.0, 3.0, 4.0]})
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=live)
    inference = MagicMock()
    inference.process = AsyncMock(side_effect=process or error, return_value={"prediction": predictions})
    args = dict(
        target_model_id=str(live.id),
        model_type="linear_regression",
        feature_columns=["x"],
        target_column="y",
        target_transform=None,
        is_classification=False,
        metrics=metrics,
        baseline_result=baseline,
        df=df,
        val_row_ids=np.array([2, 3]),
        y_val=pd.Series([3.0, 4.0]),
        target_classes=None,
    )
    args.update(overrides)
    with patch("app.dependencies.injector.injector.get", return_value=ml_service), patch(
        "app.modules.workflow.engine.nodes.ml.ml_model_inference_node.MLModelInferenceNode",
        return_value=inference,
    ):
        result = await node._run_quality_gate(**args)
    return result, inference


@pytest.mark.asyncio
async def test_the_live_version_is_scored_on_the_runs_validation_rows():
    live = _live_model()
    result, inference = await _run_gate(_make_node(), live, {"rmse": 0.1}, {"rmse": 1.5}, predictions=[4.0, 5.0])
    assert inference.process.await_args.args[0]["inferenceInputs"] == {"x": [3.0, 4.0]}
    assert result["live"] == pytest.approx(1.0)
    assert result["decision"] == gate.PROMOTED
    assert result["rows"] == 2
    # The version it was compared with, which must still be live to promote.
    assert result["live_version_id"] == str(live.active_version_id)


@pytest.mark.asyncio
async def test_a_live_version_that_scores_better_on_the_same_rows_stays_live():
    result, _ = await _run_gate(
        _make_node(), _live_model(), {"rmse": 0.5}, {"rmse": 1.5}, predictions=[3.0, 4.0]
    )
    assert result["decision"] == gate.KEPT_LIVE
    assert result["live"] == 0.0


@pytest.mark.asyncio
async def test_changed_inputs_skip_scoring_the_live_version():
    result, inference = await _run_gate(
        _make_node(), _live_model(features=["x", "z"]), {"rmse": 0.1}, {"rmse": 1.5}
    )
    inference.process.assert_not_awaited()
    assert result["decision"] == gate.KEPT_LIVE
    assert result["changed_inputs"] == ["features"]


@pytest.mark.asyncio
async def test_a_live_version_inference_cannot_score_keeps_it_live():
    # Inference's detail can hold data values: it stays out of the saved
    # reason, which goes out in alerts.
    error = AppException(error_key=ErrorKey.ML_INFERENCE_INPUT_INVALID, error_detail="'Jane' is not allowed")
    result, _ = await _run_gate(_make_node(), _live_model(), {"rmse": 0.1}, {"rmse": 1.5}, error=error)
    assert result["decision"] == gate.KEPT_LIVE
    assert "Jane" not in result["reason"]


@pytest.mark.asyncio
async def test_a_row_with_a_category_the_live_version_never_saw_is_left_out():
    node = _make_node()
    # The candidate's own validation predictions: exact on both rows.
    node._validation_predictions = np.array([3.0, 4.0])
    calls = []

    async def process(payload):
        rows = payload["inferenceInputs"]["x"]
        calls.append(rows)
        if len(rows) > 1 or rows == [3.0]:
            raise AppException(error_key=ErrorKey.ML_INFERENCE_INPUT_INVALID, error_detail="unknown value")
        return {"prediction": [9.0]}

    result, _ = await _run_gate(node, _live_model(), {"rmse": 0.1}, {"rmse": 1.5}, process=process)
    # The batch is rejected, then each row is sent alone; the first is rejected.
    assert calls == [[3.0, 4.0], [3.0], [4.0]]
    assert result["skipped_rows"] == 1
    # On row 4 only: the candidate's 4.0 is exact, the live version's 9.0 is off.
    assert result["decision"] == gate.PROMOTED


@pytest.mark.asyncio
async def test_classification_scores_the_live_version_against_the_labels():
    result, _ = await _run_gate(
        _make_node(),
        _live_model(),
        {"accuracy": 1.0},
        {"accuracy": 0.5},
        predictions=["yes", "no"],
        is_classification=True,
        y_val=pd.Series([1, 1]),
        target_classes=["no", "yes"],
    )
    assert result["live"] == 0.5
    assert result["decision"] == gate.PROMOTED


@pytest.mark.asyncio
async def test_a_model_with_no_active_version_is_not_gated():
    # Nothing is live: the run's version goes Active as any first run's, and
    # no gate result is saved (it would read as kept).
    result, inference = await _run_gate(
        _make_node(), _live_model(active_version_id=None), {"rmse": 0.1}, {"rmse": 1.5}
    )
    assert result is None
    inference.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_model_that_cannot_be_read_is_not_gated():
    # Whether anything is live is unknown, so the run isn't reported as kept.
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(side_effect=RuntimeError("db gone"))
    with patch("app.dependencies.injector.injector.get", return_value=ml_service):
        result = await _make_node()._run_quality_gate(
            target_model_id=str(uuid.uuid4()), model_type="linear_regression", feature_columns=["x"],
            target_column="y", target_transform=None, is_classification=False, metrics={"rmse": 0.1},
            baseline_result={"rmse": 1.5}, df=pd.DataFrame({"x": [1.0]}), val_row_ids=np.array([0]),
            y_val=pd.Series([1.0]), target_classes=None,
        )
    assert result is None


@pytest.mark.asyncio
async def test_a_ratio_baseline_column_that_is_also_a_feature_is_sent_once():
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0], "y": [1.0, 2.0, 3.0, 4.0]})
    result, inference = await _run_gate(
        _make_node(),
        _live_model(inference_params={"ratioBaselineColumn": "x"}),
        {"rmse": 0.1},
        {"rmse": 1.5},
        predictions=[1.0, 1.0],
        target_transform={"type": "ratio", "baselineColumn": "x"},
        df=df,
    )
    assert inference.process.await_args.args[0]["inferenceInputs"] == {"x": [3.0, 4.0]}
    assert result["decision"] == gate.PROMOTED


def test_missing_validation_values_are_left_to_inference():
    # Inference fills them as it would for the live version in use, not with
    # the candidate's training fills.
    df = pd.DataFrame({"a": [np.float64(1.5), np.nan], "b": ["x", None]})
    inputs = gate.validation_inputs(df, np.array([0, 1]), ["a", "b", "a"])
    assert inputs == {"a": [1.5, None], "b": ["x", None]}
    assert type(inputs["a"][0]) is float


# --- the pipeline task promotes, after the run is saved as completed ---------


LIVE_ID = uuid.uuid4()


def _gate_run(decision=gate.PROMOTED, hold=True, after_train_model=False):
    """A completed run whose Train Model node saved a gate decision; ``hold``
    saves it as the task does with the run's COMPLETED status."""
    from app.tasks.ml_model_pipeline_tasks import _hold_gate_decision

    run = SimpleNamespace(id=uuid.uuid4(), model_id=uuid.uuid4(), pipeline_config_id=uuid.uuid4())
    train_output = {
        "success": True,
        "pkl_file_id": "file-1",
        "quality_gate": {"decision": decision, "reason": "It beat both.", "live_version_id": str(LIVE_ID)},
    }
    if after_train_model:
        execution_output = {
            "output": "Done",
            "state": {"nodeExecutionStatus": {"train": {"type": "trainModelNode", "output": train_output}}},
        }
    else:
        execution_output = {"output": train_output}
    if hold:
        _hold_gate_decision(execution_output)
    return run, execution_output


def _saved_gate(run, after_train_model=False):
    saved = run.execution_output
    if after_train_model:
        return saved["state"]["nodeExecutionStatus"]["train"]["output"]["quality_gate"]
    return saved["output"]["quality_gate"]


def _promotion_patches(version, live_id=LIVE_ID, promote=None):
    model = SimpleNamespace(active_version_id=live_id)
    configs = MagicMock()
    configs.unset_default_for_model = AsyncMock()
    configs.update = AsyncMock()
    return configs, [
        patch("app.repositories.ml_model_versions.MLModelVersionsRepository.lock_model", AsyncMock(return_value=model)),
        patch(
            "app.repositories.ml_model_versions.MLModelVersionsRepository.get_for_run", AsyncMock(return_value=version)
        ),
        patch("app.services.ml_model_versions.MLModelVersionsService.promote", promote or AsyncMock()),
        patch("app.repositories.ml_model_pipeline.MLModelPipelineConfigRepository", return_value=configs),
        patch("app.services.ml_model_manager.get_ml_model_manager"),
    ]


async def _promote_with(patches, session, run, execution_output):
    from app.tasks.ml_model_pipeline_tasks import _promote_if_gate_passed

    started = [p.start() for p in patches]
    try:
        await _promote_if_gate_passed(session, run, execution_output)
    finally:
        for p in reversed(patches):
            p.stop()
    return started


def test_a_passed_gate_reads_as_kept_until_the_promotion_is_saved():
    # If the worker dies before promoting, the run says it was kept, and why.
    from app.tasks.ml_model_pipeline_tasks import _hold_gate_decision

    _, execution_output = _gate_run(hold=False)
    assert _hold_gate_decision(execution_output) is True
    held = execution_output["output"]["quality_gate"]
    assert (held["decision"], held["promotion"]) == (gate.KEPT_LIVE, "pending")
    assert "did not finish" in held["reason"]
    _, kept = _gate_run(gate.KEPT_LIVE, hold=False)
    assert _hold_gate_decision(kept) is False


def _task_session():
    session = MagicMock()
    nested = MagicMock()
    nested.__aenter__ = AsyncMock(return_value=None)
    nested.__aexit__ = AsyncMock(return_value=False)
    session.begin_nested = MagicMock(return_value=nested)
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_a_passed_gate_promotes_the_runs_candidate_as_promote_on_the_run_does():
    run, execution_output = _gate_run()
    version = SimpleNamespace(id=uuid.uuid4(), stage="candidate")
    session = _task_session()
    configs, patches = _promotion_patches(version)
    _, get_for_run, promote, _, manager = await _promote_with(patches, session, run, execution_output)
    get_for_run.assert_awaited_once_with(run.model_id, run.id, "file-1")
    promote.assert_awaited_once_with(
        run.model_id, version.id, reason="It beat both.", pipeline_run_id=run.id, automatic=True
    )
    # The run's pipeline becomes the model's default, as Promote on the run does.
    configs.unset_default_for_model.assert_awaited_once_with(run.model_id)
    assert configs.update.await_args.args[0] == run.pipeline_config_id
    assert configs.update.await_args.args[1].is_default is True
    manager.return_value.invalidate_model.assert_called_once_with(run.model_id)
    saved = _saved_gate(run)
    assert (saved["decision"], saved["reason"]) == (gate.PROMOTED, "It beat both.")
    assert "promotion" not in saved
    session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_a_decision_in_train_models_own_output_is_promoted_when_nodes_follow_it():
    run, execution_output = _gate_run(after_train_model=True)
    version = SimpleNamespace(id=uuid.uuid4(), stage="candidate")
    _, patches = _promotion_patches(version)
    _, get_for_run, promote, _, _ = await _promote_with(patches, _task_session(), run, execution_output)
    get_for_run.assert_awaited_once_with(run.model_id, run.id, "file-1")
    promote.assert_awaited_once()
    assert _saved_gate(run, after_train_model=True)["decision"] == gate.PROMOTED


@pytest.mark.asyncio
async def test_a_version_made_live_while_the_run_trained_is_left_alone():
    run, execution_output = _gate_run()
    version = SimpleNamespace(id=uuid.uuid4(), stage="candidate")
    configs, patches = _promotion_patches(version, live_id=uuid.uuid4())
    _, _, promote, _, _ = await _promote_with(patches, _task_session(), run, execution_output)
    promote.assert_not_awaited()
    configs.update.assert_not_awaited()
    saved = _saved_gate(run)
    assert saved["decision"] == gate.KEPT_LIVE
    assert "another version has been made live" in saved["reason"]


@pytest.mark.asyncio
async def test_only_a_held_decision_promotes():
    # A kept decision, or a "promoted" the task didn't hold itself (one the
    # workflow's output carried), promotes nothing.
    for decision, hold in ((gate.KEPT_LIVE, True), (gate.PROMOTED, False)):
        run, execution_output = _gate_run(decision, hold=hold)
        _, patches = _promotion_patches(SimpleNamespace(id=uuid.uuid4(), stage="candidate"))
        _, _, promote, _, _ = await _promote_with(patches, _task_session(), run, execution_output)
        promote.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_refused_promotion_keeps_the_candidate_and_saves_why():
    run, execution_output = _gate_run()
    refused = AppException(error_key=ErrorKey.ML_PIPELINE_RUN_NOT_PROMOTABLE, status_code=409)
    _, patches = _promotion_patches(
        SimpleNamespace(id=uuid.uuid4(), stage="candidate"), promote=AsyncMock(side_effect=refused)
    )
    await _promote_with(patches, _task_session(), run, execution_output)
    saved = _saved_gate(run)
    # Saved on the run as kept, so the GEN-174 alert tells the team.
    assert saved["decision"] == gate.KEPT_LIVE
    assert "could not be promoted" in saved["reason"]


@pytest.mark.asyncio
async def test_promote_refuses_a_run_that_has_not_completed():
    # Why the task promotes only after the run is saved as completed: the real
    # Promote refuses a version whose run is still running.
    from app.services.ml_model_versions import MLModelVersionsService

    model = SimpleNamespace(id=uuid.uuid4(), active_version_id=uuid.uuid4())
    version = SimpleNamespace(id=uuid.uuid4(), version_number=2, stage="candidate", pipeline_run_id=uuid.uuid4())
    repository = MagicMock()
    repository.lock_model = AsyncMock(return_value=model)
    repository.get_for_model = AsyncMock(return_value=version)
    repository.is_failed_run_version = AsyncMock(return_value=True)
    with pytest.raises(AppException):
        await MLModelVersionsService(repository).promote(model.id, version.id, automatic=True)


@pytest.mark.asyncio
async def test_the_task_promotes_after_saving_the_run_as_completed():
    from app.tasks import ml_model_pipeline_tasks as module
    from tests.unit.test_ml_pipeline_run_user import _patch_run_dependencies, _run

    order = []
    run = _run(uuid.uuid4())
    engine = MagicMock(workflow_id=str(uuid.uuid4()))
    state = MagicMock(execution_id=None)
    state.format_state_as_response.return_value = {
        "output": {"success": True, "quality_gate": {"decision": gate.PROMOTED}}
    }
    engine.execute_from_node = AsyncMock(return_value=state)

    async def update_status(_run_id, status, **_):
        order.append(getattr(status, "value", status))

    async def promote(*_args):
        order.append("promote")

    async def alert(*_args):
        order.append("alert")

    patches = _patch_run_dependencies(module, run, engine) + [
        patch.object(module, "_commit_run_writes", AsyncMock(return_value=True)),
        patch.object(module, "_quality_gate_input", AsyncMock(return_value={gate.QUALITY_GATE_INPUT: True})),
        patch.object(module, "_promote_if_gate_passed", side_effect=promote),
        patch.object(module, "_alert_if_scheduled", side_effect=alert),
    ]
    for p in patches:
        p.start()
    try:
        module.MLModelPipelineRunRepository.return_value.update_status = AsyncMock(side_effect=update_status)
        await module.execute_pipeline_run_async(run.id, scheduled=True)
    finally:
        for p in reversed(patches):
            p.stop()
    assert order == ["running", "completed", "promote", "alert"]


# --- the pipeline task: only a scheduled run, with the ML redesign switch on --


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scheduled, flag_on, expected",
    [
        (True, True, {gate.QUALITY_GATE_INPUT: True}),
        (True, False, {}),
        (False, True, {}),
    ],
)
async def test_the_gate_runs_only_for_scheduled_runs_with_the_switch_on(scheduled, flag_on, expected):
    from app.services.feature_flag import ML_REDESIGN_FLAG

    with patch(
        "app.services.feature_flag.FeatureFlagService.is_enabled", AsyncMock(return_value=flag_on)
    ) as is_enabled:
        assert await _quality_gate_input(MagicMock(), scheduled) == expected
    if scheduled:
        is_enabled.assert_awaited_once_with(ML_REDESIGN_FLAG)
    else:
        is_enabled.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unreadable_switch_leaves_the_gate_off():
    with patch(
        "app.services.feature_flag.FeatureFlagService.is_enabled", AsyncMock(side_effect=RuntimeError("db"))
    ):
        assert await _quality_gate_input(MagicMock(), True) == {}
