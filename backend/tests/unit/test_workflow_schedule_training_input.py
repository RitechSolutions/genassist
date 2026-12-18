"""A Workflow schedule's run is not an ML Model Pipeline run.

Train Model keeps a retrain as a candidate on a pipeline run whatever the ML
redesign switch says, and on any other run only with the switch on
(test_train_model_candidate_paths.py). These tests check what a schedule's run
hands the workflow engine: its saved input, a message and a thread id, and no
pipeline run. Repositories and the engine are stubbed; ids are synthetic.
"""

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.utils.enums.workflow_schedule_enum import ThreadIdMode, WorkflowScheduleRunStatus
from app.modules.workflow.engine import workflow_engine as engine_module
from app.modules.workflow.engine import workflow_state as state_module
from app.tasks import workflow_schedule_tasks as tasks


def _stub_run(monkeypatch, schedule_input):
    run_id, schedule_id, agent_id, workflow_id = (uuid.uuid4() for _ in range(4))
    nodes = [{"id": "train", "type": "trainModelNode", "data": {}}]
    schedule = SimpleNamespace(
        id=schedule_id, agent_id=agent_id, input_data=schedule_input,
        thread_id_mode=ThreadIdMode.PER_RUN.value, fixed_thread_id=None,
    )
    agent = SimpleNamespace(workflow=SimpleNamespace(id=workflow_id, nodes=nodes, edges=[]))
    run = SimpleNamespace(id=run_id, schedule_id=schedule_id, status=WorkflowScheduleRunStatus.PENDING)

    runs = MagicMock(get_by_id=AsyncMock(return_value=run), update_status=AsyncMock())
    schedules = MagicMock(get_by_id=AsyncMock(return_value=schedule))
    agents = MagicMock(get_by_id_full=AsyncMock(return_value=agent))
    monkeypatch.setattr(tasks, "WorkflowScheduleRunRepository", lambda session: runs)
    monkeypatch.setattr(tasks, "WorkflowScheduleRepository", lambda session: schedules)
    monkeypatch.setattr(tasks, "AgentRepository", lambda session: agents)
    monkeypatch.setattr(tasks, "get_tenant_context", lambda: "synthetic-tenant")
    monkeypatch.setattr(tasks, "should_execute_run", lambda *args: True)
    monkeypatch.setattr(tasks, "_redact_structure", lambda value: value)
    monkeypatch.setattr(tasks, "_notify_run_failed", lambda *args: None)

    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())

    @asynccontextmanager
    async def session_factory():
        yield session

    monkeypatch.setattr(tasks.multi_tenant_manager, "get_tenant_session_factory", lambda tenant: session_factory)

    engine = MagicMock()
    engine.execute_from_node = AsyncMock(
        return_value=MagicMock(execution_id=None, format_state_as_response=MagicMock(return_value={}))
    )
    monkeypatch.setattr(engine_module, "WorkflowEngine", lambda config: engine)
    monkeypatch.setattr(state_module, "run_failure_message", lambda state, output: None)
    return run_id, workflow_id, engine, runs


@pytest.mark.asyncio
async def test_a_schedule_runs_its_training_workflow_without_a_pipeline_run(monkeypatch):
    run_id, workflow_id, engine, runs = _stub_run(monkeypatch, {"message": "nightly retrain"})

    await tasks.execute_workflow_run_async(run_id)

    kwargs = engine.execute_from_node.await_args.kwargs
    assert kwargs.get("pipeline_run_id") is None
    assert set(kwargs["input_data"]) == {"message", "thread_id"}
    assert kwargs["input_data"]["message"] == "nightly retrain"
    assert kwargs["usage_context"].source == "schedule"
    assert runs.update_status.await_args.args[1] == WorkflowScheduleRunStatus.COMPLETED


@pytest.mark.asyncio
async def test_a_model_id_saved_on_the_schedule_reaches_train_model_unchanged(monkeypatch):
    # Train Model then retrains that model by id: a candidate with the switch on,
    # Active at once with it off (it is still not a pipeline run).
    model_id = str(uuid.uuid4())
    run_id, _, engine, _ = _stub_run(monkeypatch, {"message": "", "model_id": model_id})

    await tasks.execute_workflow_run_async(run_id)

    kwargs = engine.execute_from_node.await_args.kwargs
    assert kwargs["input_data"]["model_id"] == model_id
    assert "pipeline_run_id" not in kwargs["input_data"]
    assert kwargs.get("pipeline_run_id") is None
