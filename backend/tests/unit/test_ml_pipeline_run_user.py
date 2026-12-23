"""An ML pipeline run writes its rows as the user the run belongs to"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.auth.utils import (
    get_acting_user_id,
    get_current_user_id,
    run_as_user,
    socket_user_id,
)


class TestRunAsUser:
    def test_sets_the_user_and_restores_the_previous_one(self):
        outer, inner = uuid4(), uuid4()
        with run_as_user(outer):
            with run_as_user(inner):
                assert get_current_user_id() == inner
            assert get_current_user_id() == outer
        assert get_current_user_id() is None

    def test_restores_the_previous_user_on_error(self):
        with pytest.raises(RuntimeError):
            with run_as_user(uuid4()):
                raise RuntimeError("job failed")
        assert get_current_user_id() is None

    def test_none_means_no_user(self):
        with run_as_user(None):
            assert get_current_user_id() is None

    def test_never_replaces_a_real_user(self):
        # Inside a request or socket call the acting user always wins.
        caller, owner = uuid4(), uuid4()
        token = socket_user_id.set(caller)
        try:
            with run_as_user(owner):
                assert get_current_user_id() == caller
                assert get_acting_user_id() == caller
        finally:
            socket_user_id.reset(token)

    def test_a_background_user_is_not_an_acting_user(self):
        # Audit rows use the acting user, so a job's changes stay unattributed.
        with run_as_user(uuid4()):
            assert get_acting_user_id() is None


def _session_factory(session):
    @asynccontextmanager
    async def factory():
        yield session

    return factory


def _patch_run_dependencies(module, run, engine):
    run_repository = MagicMock()
    run_repository.get_by_id = AsyncMock(return_value=run)
    run_repository.update_status = AsyncMock()
    model_repository = MagicMock()
    model_repository.get_by_id = AsyncMock(return_value=SimpleNamespace(name="demand_model"))
    workflow_repository = MagicMock()
    workflow_repository.get_by_id = AsyncMock(return_value=SimpleNamespace(nodes=[], edges=[]))
    session = AsyncMock()
    manager = MagicMock()
    manager.get_tenant_session_factory.return_value = _session_factory(session)
    return [
        patch.object(module, "get_tenant_context", return_value="tenant-a"),
        patch.object(module, "multi_tenant_manager", manager),
        patch.object(module, "MLModelPipelineRunRepository", return_value=run_repository),
        patch.object(module, "MLModelPipelineArtifactRepository", return_value=MagicMock()),
        patch.object(module, "WorkflowRepository", return_value=workflow_repository),
        patch.object(module, "MLModelsRepository", return_value=model_repository),
        patch.object(module, "record_run_files", AsyncMock(return_value=[])),
        patch.object(module, "_training_succeeded", return_value=True),
        patch.object(module, "_notify_run_failed"),
        patch("app.modules.workflow.engine.workflow_engine.WorkflowEngine", return_value=engine),
    ]


def _run(created_by):
    return SimpleNamespace(
        id=uuid4(), status="pending", created_by=created_by,
        workflow_id=uuid4(), model_id=uuid4(),
    )


class TestPipelineRunUser:
    @pytest.mark.asyncio
    async def test_the_workflow_runs_as_the_runs_user_and_the_user_is_cleared_after(self):
        from app.tasks import ml_model_pipeline_tasks as module

        owner = uuid4()
        seen = []

        async def execute_from_node(**_):
            seen.append(get_current_user_id())
            state = MagicMock(execution_id=None)
            state.format_state_as_response.return_value = {}
            return state

        engine = MagicMock(workflow_id=str(uuid4()))
        engine.execute_from_node = execute_from_node
        run = _run(owner)

        patches = _patch_run_dependencies(module, run, engine)
        for p in patches:
            p.start()
        try:
            await module.execute_pipeline_run_async(run.id)
        finally:
            for p in reversed(patches):
                p.stop()

        assert seen == [owner]
        assert get_current_user_id() is None

    @pytest.mark.asyncio
    async def test_the_user_is_cleared_when_the_run_fails(self):
        from app.tasks import ml_model_pipeline_tasks as module

        engine = MagicMock(workflow_id=str(uuid4()))
        engine.execute_from_node = AsyncMock(side_effect=RuntimeError("training failed"))
        run = _run(uuid4())

        patches = _patch_run_dependencies(module, run, engine)
        for p in patches:
            p.start()
        try:
            await module.execute_pipeline_run_async(run.id)
        finally:
            for p in reversed(patches):
                p.stop()

        assert get_current_user_id() is None


    @pytest.mark.asyncio
    async def test_an_abandoned_run_is_failed_as_the_runs_user(self):
        from app.tasks import ml_model_pipeline_tasks as module

        owner = uuid4()
        failed_as = []
        engine = MagicMock(workflow_id=str(uuid4()))
        run = _run(owner)
        run.status = "running"

        async def fail_abandoned(*_):
            failed_as.append(get_current_user_id())

        patches = _patch_run_dependencies(module, run, engine)
        patches.append(patch.object(module, "_fail_abandoned_run", fail_abandoned))
        for p in patches:
            p.start()
        try:
            await module.execute_pipeline_run_async(run.id)
        finally:
            for p in reversed(patches):
                p.stop()

        assert failed_as == [owner]
        assert get_current_user_id() is None


def _user_lookup(active_users):
    result = MagicMock()
    result.scalars.return_value.all.return_value = list(active_users)
    return result


async def _run_scheduler(config, active_users=()):
    """Run the scheduler for one due config; return the user each run was created as."""
    from app.tasks import ml_model_pipeline_tasks as module

    configs_result = MagicMock()
    configs_result.scalars.return_value.all.return_value = [config]
    last_run_result = MagicMock()
    last_run_result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    lookups = [_user_lookup(active_users)] if (config.updated_by or config.created_by) else []
    session.execute = AsyncMock(side_effect=[configs_result, last_run_result, *lookups])
    manager = MagicMock()
    manager.get_tenant_session_factory.return_value = _session_factory(session)

    created_as = []

    async def create(_run_data):
        created_as.append(get_current_user_id())
        return SimpleNamespace(id=uuid4())

    run_repository = MagicMock()
    run_repository.create = create

    with patch.object(module, "get_tenant_context", return_value="tenant-a"), \
            patch.object(module, "multi_tenant_manager", manager), \
            patch.object(module, "MLModelPipelineRunRepository", return_value=run_repository), \
            patch("app.repositories.ml_model_pipeline.MLModelPipelineConfigRepository"), \
            patch.object(module.execute_pipeline_run_task, "delay") as delay:
        await module.check_and_execute_scheduled_pipelines_async()

    delay.assert_called_once()
    # GEN-95: the run is marked scheduled, so its end can be alerted.
    assert delay.call_args.kwargs == {"scheduled": True}
    assert get_current_user_id() is None
    return created_as


def _config(created_by, updated_by=None):
    return SimpleNamespace(
        id=uuid4(), model_id=uuid4(), workflow_id=uuid4(),
        cron_schedule="* * * * *", created_by=created_by, updated_by=updated_by,
    )


class TestScheduledRunUser:
    @pytest.mark.asyncio
    async def test_a_scheduled_run_is_created_as_the_pipelines_owner(self):
        owner = uuid4()
        assert await _run_scheduler(_config(owner), active_users=[owner]) == [owner]

    @pytest.mark.asyncio
    async def test_the_last_editor_of_the_schedule_is_credited(self):
        owner, editor = uuid4(), uuid4()
        assert await _run_scheduler(_config(owner, editor), active_users=[owner, editor]) == [editor]

    @pytest.mark.asyncio
    async def test_an_inactive_last_editor_falls_back_to_the_active_creator(self):
        owner, editor = uuid4(), uuid4()
        assert await _run_scheduler(_config(owner, editor), active_users=[owner]) == [owner]

    @pytest.mark.asyncio
    async def test_an_inactive_or_removed_user_is_not_credited(self):
        assert await _run_scheduler(_config(uuid4())) == [None]

    @pytest.mark.asyncio
    async def test_inactive_creator_and_last_editor_runs_as_nobody(self):
        assert await _run_scheduler(_config(uuid4(), uuid4())) == [None]

    @pytest.mark.asyncio
    async def test_a_config_without_a_user_runs_as_nobody(self):
        assert await _run_scheduler(_config(None)) == [None]


# --- Workflow schedules run as their owner; webhook triggers credit nobody ---

def _engine(seen, error=None):
    async def execute_from_node(**_):
        seen.append(get_current_user_id())
        if error:
            raise error
        state = MagicMock(execution_id=None)
        state.format_state_as_response.return_value = {}
        return state

    engine = MagicMock()
    engine.execute_from_node = execute_from_node
    return engine


def _agent():
    return SimpleNamespace(workflow=SimpleNamespace(id=uuid4(), nodes=[{"id": "n1", "type": "webhookTriggerNode"}], edges=[]))


def _session(active_users):
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_user_lookup(active_users))
    return session


async def _run_schedule(schedule, active_users, engine):
    from app.tasks import workflow_schedule_tasks as module

    run = SimpleNamespace(id=uuid4(), status="pending", schedule_id=schedule.id)
    run_repository = MagicMock(get_by_id=AsyncMock(return_value=run), update_status=AsyncMock())
    schedule_repository = MagicMock(get_by_id=AsyncMock(return_value=schedule))
    agent_repository = MagicMock(get_by_id_full=AsyncMock(return_value=_agent()))
    manager = MagicMock()
    manager.get_tenant_session_factory.return_value = _session_factory(_session(active_users))
    with patch.object(module, "get_tenant_context", return_value="tenant-a"), \
            patch.object(module, "multi_tenant_manager", manager), \
            patch.object(module, "WorkflowScheduleRunRepository", return_value=run_repository), \
            patch.object(module, "WorkflowScheduleRepository", return_value=schedule_repository), \
            patch.object(module, "AgentRepository", return_value=agent_repository), \
            patch.object(module, "_notify_run_failed"), \
            patch("app.modules.workflow.engine.workflow_state.run_failure_message", return_value=None), \
            patch("app.modules.workflow.engine.workflow_engine.WorkflowEngine", return_value=engine):
        await module.execute_workflow_run_async(run.id)
    return run_repository


def _schedule(created_by, updated_by=None):
    return SimpleNamespace(
        id=uuid4(), agent_id=uuid4(), thread_id_mode="new", fixed_thread_id=None,
        input_data={}, created_by=created_by, updated_by=updated_by,
    )


class TestWorkflowScheduleRunUser:
    @pytest.mark.asyncio
    async def test_a_schedule_runs_as_its_last_editor(self):
        owner, editor = uuid4(), uuid4()
        seen = []
        await _run_schedule(_schedule(owner, editor), [owner, editor], _engine(seen))
        assert seen == [editor]
        assert get_current_user_id() is None

    @pytest.mark.asyncio
    async def test_an_inactive_owner_is_not_credited(self):
        seen = []
        await _run_schedule(_schedule(uuid4()), [], _engine(seen))
        assert seen == [None]

    @pytest.mark.asyncio
    async def test_the_user_is_cleared_when_the_schedule_run_fails(self):
        owner = uuid4()
        seen = []
        run_repository = await _run_schedule(_schedule(owner), [owner], _engine(seen, RuntimeError("node failed")))
        assert seen == [owner]
        assert get_current_user_id() is None
        assert run_repository.update_status.await_args.kwargs["error_message"] == "node failed"


async def _run_webhook(webhook, active_users, engine):
    from app.tasks import workflow_trigger_tasks as module

    run = SimpleNamespace(
        id=uuid4(), status="pending", webhook_id=webhook.id, agent_id=uuid4(),
        node_id="n1", input_data={}, thread_id=None,
    )
    run_repository = MagicMock(get_by_id=AsyncMock(return_value=run), update_status=AsyncMock())
    webhook_repository = MagicMock(get_by_id=AsyncMock(return_value=webhook))
    agent_repository = MagicMock(get_by_id_full=AsyncMock(return_value=_agent()))
    manager = MagicMock()
    manager.get_tenant_session_factory.return_value = _session_factory(_session(active_users))
    with patch.object(module, "get_tenant_context", return_value="tenant-a"), \
            patch.object(module, "multi_tenant_manager", manager), \
            patch.object(module, "WorkflowTriggerRunRepository", return_value=run_repository), \
            patch.object(module, "WebhookRepository", return_value=webhook_repository), \
            patch.object(module, "AgentRepository", return_value=agent_repository), \
            patch.object(module, "_notify_run_failed"), \
            patch("app.modules.workflow.engine.workflow_state.run_failure_message", return_value=None), \
            patch("app.modules.workflow.engine.workflow_engine.WorkflowEngine", return_value=engine):
        await module.execute_webhook_trigger_run_async(run.id)
    return run_repository


def _webhook(created_by, updated_by=None):
    return SimpleNamespace(id=uuid4(), is_active=1, created_by=created_by, updated_by=updated_by)


class TestWebhookTriggerRunUser:
    """A webhook's input comes from outside, so its run credits no person."""

    @pytest.mark.asyncio
    async def test_a_webhook_run_credits_nobody_even_with_an_active_owner(self):
        owner = uuid4()
        seen = []
        await _run_webhook(_webhook(owner, owner), [owner], _engine(seen))
        assert seen == [None]
        assert get_current_user_id() is None
