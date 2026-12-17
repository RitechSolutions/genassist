"""A Workflow schedule warns when its training would go Active.

With the ML redesign switch off, a Train Model retrain outside an ML Model
Pipeline goes Active as soon as it finishes, so saving a schedule whose
workflow has a Train Model node returns a warning. The schedule is still saved.
Reads return it too, since the workflow and the switch can change after a save.
With the switch on the run keeps a candidate, so there is nothing to say.
Repositories and the switch are stubbed; ids are synthetic.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.schemas.workflow_schedule import WorkflowScheduleCreate, WorkflowScheduleUpdate
from app.services.workflow_schedule import TRAINING_GOES_ACTIVE_WARNING, WorkflowScheduleService

TRAINING = [{"id": "a", "type": "trainDataSourceNode"}, {"id": "b", "type": "trainModelNode"}]
NO_TRAINING = [{"id": "a", "type": "chatInputNode"}, {"id": "b", "type": "agentNode"}]


def _executor(workflow_id):
    return {"id": f"run-{workflow_id}", "type": "workflowExecutorNode", "data": {"workflowId": str(workflow_id)}}


def _service(nodes, switch_on=False, flag_error=None, workflows=None):
    """nodes: the scheduled workflow's; workflows: {id: nodes} other workflows."""
    agent_id = uuid.uuid4()
    now = "2026-12-17T10:00:00Z"
    row = SimpleNamespace(
        id=uuid.uuid4(), name="synthetic schedule", agent_id=agent_id, cron_schedule="0 2 * * *",
        is_active=True, input_data={"message": ""}, thread_id_mode="per_run", fixed_thread_id=None,
        last_run_at=None, created_at=now, updated_at=now,
    )
    schedules = MagicMock(
        create=AsyncMock(return_value=row),
        get_by_id=AsyncMock(return_value=row),
        apply_update=AsyncMock(return_value=row),
    )
    runs = MagicMock(get_last_run=AsyncMock(return_value=None))
    agent = SimpleNamespace(workflow=SimpleNamespace(id=uuid.uuid4(), nodes=nodes) if nodes is not None else None)
    agents = MagicMock(get_by_id=AsyncMock(return_value=agent), get_by_id_full=AsyncMock(return_value=agent))
    flags = MagicMock(is_enabled=AsyncMock(return_value=switch_on, side_effect=flag_error))
    stored = {i: SimpleNamespace(id=i, nodes=n) for i, n in (workflows or {}).items()}
    workflow_repository = MagicMock(get_by_id=AsyncMock(side_effect=lambda i: stored.get(i)))
    service = WorkflowScheduleService(schedules, runs, agents, flags, workflow_repository)
    return service, agent_id, schedules


def _create(agent_id):
    return WorkflowScheduleCreate(name="synthetic schedule", agent_id=agent_id, cron_schedule="0 2 * * *")


@pytest.mark.asyncio
async def test_with_the_switch_off_a_training_workflow_is_saved_with_a_warning():
    service, agent_id, schedules = _service(TRAINING)

    created = await service.create(_create(agent_id))

    schedules.create.assert_awaited_once()
    assert created.warnings == [TRAINING_GOES_ACTIVE_WARNING]
    assert "ML Model Pipeline" in created.warnings[0]


@pytest.mark.asyncio
async def test_updating_it_warns_too():
    service, _, schedules = _service(TRAINING)

    updated = await service.update(uuid.uuid4(), WorkflowScheduleUpdate(cron_schedule="0 3 * * *"))

    schedules.apply_update.assert_awaited_once()
    assert updated.warnings == [TRAINING_GOES_ACTIVE_WARNING]


@pytest.mark.asyncio
async def test_with_the_switch_on_a_training_workflow_gets_no_warning():
    service, agent_id, _ = _service(TRAINING, switch_on=True)

    assert (await service.create(_create(agent_id))).warnings == []
    assert (await service.update(uuid.uuid4(), WorkflowScheduleUpdate(is_active=False))).warnings == []


@pytest.mark.asyncio
@pytest.mark.parametrize("nodes", [NO_TRAINING, [], None])
async def test_a_workflow_without_a_train_model_node_gets_no_warning(nodes):
    service, agent_id, _ = _service(nodes)

    assert (await service.create(_create(agent_id))).warnings == []


@pytest.mark.asyncio
async def test_a_train_model_node_in_a_workflow_it_runs_is_found():
    inner, middle = uuid.uuid4(), uuid.uuid4()
    service, agent_id, _ = _service(
        [_executor(middle)], workflows={middle: [_executor(inner)], inner: TRAINING}
    )

    assert (await service.create(_create(agent_id))).warnings == [TRAINING_GOES_ACTIVE_WARNING]


@pytest.mark.asyncio
async def test_workflows_that_run_each_other_without_training_get_no_warning():
    first, second = uuid.uuid4(), uuid.uuid4()
    service, agent_id, _ = _service(
        [_executor(first)], workflows={first: [_executor(second)], second: [_executor(first)]}
    )

    assert (await service.create(_create(agent_id))).warnings == []


@pytest.mark.asyncio
async def test_a_workflow_id_from_a_variable_or_deeper_than_three_levels_is_not_followed():
    ids = [uuid.uuid4() for _ in range(4)]
    chain = {ids[i]: [_executor(ids[i + 1])] for i in range(3)} | {ids[3]: TRAINING}
    deep, agent_id, _ = _service([_executor(ids[0])], workflows=chain)
    variable = {"id": "run", "type": "workflowExecutorNode", "data": {"workflowId": "{{chosen_workflow}}"}}
    templated, other_agent, _ = _service([variable])

    assert (await deep.create(_create(agent_id))).warnings == []
    assert (await templated.create(_create(other_agent))).warnings == []


@pytest.mark.asyncio
async def test_a_failed_check_never_fails_the_save():
    service, agent_id, schedules = _service(TRAINING, flag_error=RuntimeError("no database"))

    created = await service.create(_create(agent_id))

    schedules.create.assert_awaited_once()
    assert created.warnings == []


@pytest.mark.asyncio
async def test_reading_a_schedule_carries_the_warning():
    service, _, _ = _service(TRAINING)

    assert (await service.get_by_id(uuid.uuid4())).warnings == [TRAINING_GOES_ACTIVE_WARNING]


@pytest.mark.asyncio
async def test_a_workflow_that_gains_a_train_model_node_after_the_save_is_warned_about_on_read():
    service, agent_id, _ = _service(NO_TRAINING)
    assert (await service.create(_create(agent_id))).warnings == []

    service.agent_repository.get_by_id_full.return_value.workflow.nodes = TRAINING

    assert (await service.get_by_id(uuid.uuid4())).warnings == [TRAINING_GOES_ACTIVE_WARNING]


@pytest.mark.asyncio
async def test_a_schedule_saved_with_the_switch_on_is_warned_about_once_it_is_off():
    service, agent_id, _ = _service(TRAINING, switch_on=True)
    assert (await service.create(_create(agent_id))).warnings == []

    service.feature_flags.is_enabled.return_value = False

    assert (await service.get_by_id(uuid.uuid4())).warnings == [TRAINING_GOES_ACTIVE_WARNING]


@pytest.mark.asyncio
async def test_the_list_warns_on_each_row_and_checks_each_agent_once():
    service, _, schedules = _service(TRAINING)
    row = schedules.get_by_id.return_value
    other = SimpleNamespace(**{**vars(row), "id": uuid.uuid4()})
    schedules.list = AsyncMock(return_value=[row, other])

    listed = await service.list()

    assert [r.warnings for r in listed] == [[TRAINING_GOES_ACTIVE_WARNING]] * 2
    service.agent_repository.get_by_id_full.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_check_never_fails_a_read():
    service, _, _ = _service(TRAINING, flag_error=RuntimeError("no database"))

    assert (await service.get_by_id(uuid.uuid4())).warnings == []


@pytest.mark.asyncio
async def test_the_create_workflow_schedule_node_passes_the_warning_on(monkeypatch):
    from app.dependencies.injector import injector
    from app.modules.workflow.engine.nodes.create_workflow_schedule_node import CreateWorkflowScheduleNode
    from app.modules.workflow.engine.workflow_state import WorkflowState

    service, agent_id, _ = _service(TRAINING)
    get = injector.get
    monkeypatch.setattr(injector, "get", lambda cls: service if cls is WorkflowScheduleService else get(cls))
    node = CreateWorkflowScheduleNode(node_id="schedule", node_config={}, state=WorkflowState(workflow={}))

    output = await node.process({"agentId": str(agent_id), "cronSchedule": "0 2 * * *"})

    assert output["status"] == "success"
    assert output["warnings"] == [TRAINING_GOES_ACTIVE_WARNING]



@pytest.mark.asyncio
async def test_a_workflow_reached_by_two_routes_is_checked_at_its_shallowest_depth():
    # top runs A and C; A runs B, B runs C, C runs D, and D trains. Through A,
    # C is three levels down and D is past the limit; directly, D is two down.
    a, b, c, d = (uuid.uuid4() for _ in range(4))
    workflows = {a: [_executor(b)], b: [_executor(c)], c: [_executor(d)], d: TRAINING}
    service, agent_id, _ = _service([_executor(a), _executor(c)], workflows=workflows)

    assert await service._warnings(agent_id) == [TRAINING_GOES_ACTIVE_WARNING]



def _service_on_a_session(savepoint=None, begin_error=None):
    from sqlalchemy.ext.asyncio import AsyncSession

    service, agent_id, schedules = _service(TRAINING)
    session = MagicMock(spec=AsyncSession)
    session.begin_nested = AsyncMock(return_value=savepoint, side_effect=begin_error)
    service.agent_repository.db = session
    return service, agent_id, schedules


@pytest.mark.asyncio
async def test_a_savepoint_that_cannot_open_never_fails_the_save():
    service, agent_id, schedules = _service_on_a_session(begin_error=RuntimeError("connection dropped"))

    saved = await service.create(WorkflowScheduleCreate(name="synthetic", agent_id=agent_id, cron_schedule="0 2 * * *"))

    schedules.create.assert_awaited_once()
    assert saved.warnings == []


@pytest.mark.asyncio
async def test_a_savepoint_that_cannot_be_released_never_fails_the_save():
    savepoint = MagicMock(commit=AsyncMock(side_effect=RuntimeError("statement timeout")), rollback=AsyncMock())
    service, agent_id, schedules = _service_on_a_session(savepoint=savepoint)

    saved = await service.create(WorkflowScheduleCreate(name="synthetic", agent_id=agent_id, cron_schedule="0 2 * * *"))

    schedules.create.assert_awaited_once()
    assert saved.warnings == []
    savepoint.rollback.assert_awaited_once()


# A database error in the check rolls back only the check, on a
# throwaway Postgres (skipped when none is reachable).
from tests.unit.test_ml_model_versions_service import database_url, sessions  # noqa: E402,F401  (fixtures)


@pytest.mark.asyncio
async def test_a_database_error_in_the_check_leaves_the_request_transaction_usable(sessions):
    import sqlalchemy as sa

    async with sessions() as session:
        async def failing_lookup(agent_id):
            await session.execute(sa.text("select 1/0"))

        agents = MagicMock(db=session, get_by_id_full=AsyncMock(side_effect=failing_lookup))
        flags = MagicMock(is_enabled=AsyncMock(return_value=False))
        service = WorkflowScheduleService(MagicMock(), MagicMock(), agents, flags, MagicMock())

        await session.execute(sa.text("select 1"))  # the request's transaction is open
        assert await service._warnings(uuid.uuid4()) == []

        assert (await session.execute(sa.text("select 2"))).scalar() == 2
        await session.commit()
