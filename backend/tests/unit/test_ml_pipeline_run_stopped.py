"""
GEN-175: a pipeline run ended before it finished (its time limit) is "stopped":
saved as cancelled with the reason, and alerted when it was a scheduled run.
"""

import asyncio
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.models.ml_model_pipeline import PipelineRunStatus
from app.modules.workflow.engine.nodes.ml import training_progress
from app.services import ml_run_alerts as alerts
from app.tasks import ml_model_pipeline_tasks as tasks
from app.tasks import ml_training_job_tasks


@pytest.fixture
def env(monkeypatch):
    """The task with its database faked: `run` is the one row, changed by update_status."""
    run = SimpleNamespace(
        id=uuid4(), status=PipelineRunStatus.PENDING, created_by=uuid4(),
        workflow_id=uuid4(), model_id=uuid4(), error_message=None,
    )
    events = []

    async def update_status(_run_id, status, error_message=None, **_):
        run.status = status
        run.error_message = error_message
        events.append(status.value)

    repository = MagicMock()
    repository.get_by_id = AsyncMock(return_value=run)
    repository.update_status = AsyncMock(side_effect=update_status)

    @asynccontextmanager
    async def session_factory():
        yield AsyncMock()

    manager = MagicMock()
    manager.get_tenant_session_factory.return_value = session_factory
    workflows = MagicMock()
    workflows.get_by_id = AsyncMock(return_value=SimpleNamespace(nodes=[], edges=[]))
    models = MagicMock()
    models.get_by_id = AsyncMock(return_value=SimpleNamespace(name="demand_model"))

    async def retire(_session, _run_id):
        events.append("retired")

    async def alert(_session, _run_id):
        events.append(f"alert while {run.status.value}")

    alert_mock = AsyncMock(side_effect=alert)
    stop_worker = MagicMock(side_effect=lambda: events.append("worker stopped"))

    monkeypatch.setattr(tasks, "get_tenant_context", lambda: "tenant-a")
    monkeypatch.setattr(tasks, "multi_tenant_manager", manager)
    monkeypatch.setattr(tasks, "MLModelPipelineRunRepository", MagicMock(return_value=repository))
    monkeypatch.setattr(tasks, "MLModelPipelineArtifactRepository", MagicMock())
    monkeypatch.setattr(tasks, "WorkflowRepository", MagicMock(return_value=workflows))
    monkeypatch.setattr(tasks, "MLModelsRepository", MagicMock(return_value=models))
    monkeypatch.setattr(tasks, "record_run_files", AsyncMock(return_value=[]))
    monkeypatch.setattr(tasks, "_training_succeeded", lambda _output: True)
    monkeypatch.setattr(tasks, "_notify_run_failed", MagicMock())
    monkeypatch.setattr(tasks, "_retire_failed_run_candidates", retire)
    monkeypatch.setattr(alerts, "alert_scheduled_run", alert_mock)
    monkeypatch.setattr(ml_training_job_tasks, "_stop_worker", stop_worker)

    def workflow_does(behaviour):
        async def execute_from_node(**_):
            await behaviour()
            state = MagicMock(execution_id=None)
            state.format_state_as_response.return_value = {}
            return state

        engine = MagicMock(workflow_id=str(uuid4()))
        engine.execute_from_node = execute_from_node
        monkeypatch.setattr(
            "app.modules.workflow.engine.workflow_engine.WorkflowEngine", MagicMock(return_value=engine)
        )

    workflow_does(lambda: asyncio.sleep(5))
    return SimpleNamespace(
        run=run, events=events, repository=repository, alert=alert_mock,
        stop_worker=stop_worker, workflow_does=workflow_does,
    )


async def _run_until_limit(env, scheduled, limit=0.1):
    """Run the task as run_async_in_celery does, with a short time limit."""
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(tasks.execute_pipeline_run_async(env.run.id, scheduled=scheduled), limit)


@pytest.mark.asyncio
async def test_a_scheduled_run_at_its_time_limit_is_stopped_and_alerted_once(env):
    await _run_until_limit(env, scheduled=True)

    assert env.run.status == PipelineRunStatus.CANCELLED
    assert env.run.error_message == tasks.TIME_LIMIT_ERROR
    # Alerted after the outcome is saved, and never as failed.
    assert env.events == ["running", "cancelled", "retired", "alert while cancelled"]
    env.stop_worker.assert_not_called()


@pytest.mark.asyncio
async def test_a_manual_run_at_its_time_limit_is_stopped_without_an_alert(env):
    await _run_until_limit(env, scheduled=False)

    assert env.run.status == PipelineRunStatus.CANCELLED
    env.alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failing_alert_still_leaves_the_run_stopped(env):
    env.alert.side_effect = RuntimeError("smtp down")
    await _run_until_limit(env, scheduled=True)
    assert env.run.status == PipelineRunStatus.CANCELLED


@pytest.mark.asyncio
async def test_a_redelivered_stopped_run_is_not_run_or_alerted_again(env):
    env.run.status = PipelineRunStatus.CANCELLED
    await tasks.execute_pipeline_run_async(env.run.id, scheduled=True)
    assert env.events == []


@pytest.mark.asyncio
async def test_a_run_that_finished_just_before_the_limit_stays_completed(env):
    async def instantly():
        return None

    async def slow_alert(_session, _run_id):
        await asyncio.sleep(5)

    env.workflow_does(instantly)
    env.alert.side_effect = slow_alert
    await _run_until_limit(env, scheduled=True, limit=0.3)

    assert env.run.status == PipelineRunStatus.COMPLETED
    assert "cancelled" not in env.events


@pytest.mark.asyncio
async def test_a_fit_still_running_stops_the_worker_after_the_alert(env):
    release_fit = threading.Event()

    def fit():
        with training_progress.fitting():
            release_fit.wait(5)

    env.workflow_does(lambda: asyncio.to_thread(fit))
    try:
        await _run_until_limit(env, scheduled=True, limit=0.2)
    finally:
        release_fit.set()

    assert env.events[-2:] == ["alert while cancelled", "worker stopped"]


@pytest.mark.asyncio
async def test_a_step_cancelled_by_itself_is_a_failed_run(env):
    # Nothing stopped the run; a cancelled call inside one of its steps ended it.
    async def cancelled_step():
        raise asyncio.CancelledError()

    env.workflow_does(cancelled_step)
    await tasks.execute_pipeline_run_async(env.run.id, scheduled=True)

    assert env.run.status == PipelineRunStatus.FAILED
    assert env.run.error_message == "CancelledError"
    assert env.events[-1] == "alert while failed"


@pytest.mark.asyncio
async def test_a_tenant_without_the_run_changes_nothing(env):
    async def slow_lookup(_run_id):
        await asyncio.sleep(5)

    calls = []

    async def get_by_id(run_id):
        calls.append(run_id)
        if len(calls) == 1:
            await slow_lookup(run_id)
        raise AppException(error_key=ErrorKey.NOT_FOUND)

    env.repository.get_by_id.side_effect = get_by_id
    await _run_until_limit(env, scheduled=True)
    assert env.events == []


def test_the_stopped_alert_names_the_model_the_outcome_and_why():
    outcome = alerts.run_outcome(PipelineRunStatus.CANCELLED, None)
    alert = alerts.RunAlert(
        model_name="Churn", outcome=outcome, run_id="r-1",
        reason=alerts.run_reason(outcome, tasks.TIME_LIMIT_ERROR, None), url=None,
    )
    assert "Model: Churn" in alert.text
    assert "Outcome: stopped" in alert.text
    assert f"Why: {tasks.TIME_LIMIT_ERROR}" in alert.text


def test_a_candidate_the_quality_gate_refused_is_kept_not_stopped():
    refused = {"output": {"quality_gate": {"decision": "kept_live", "reason": "worse"}}}
    assert alerts.run_outcome("completed", refused, kept_candidate=True) == alerts.KEPT
