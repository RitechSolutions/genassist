"""Where a model is used, and that a model in use can't be deleted.

Runs the services against a throwaway Postgres database with the real schema (the
fixtures of test_ml_model_versions_service); skips when no Postgres is reachable.
Synthetic models and workflows only.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.core.exceptions.error_messages import ErrorKey, get_error_message
from app.core.exceptions.exception_classes import AppException
from app.db.models.agent import AgentModel
from app.db.models.mcp_server import MCPServerModel, MCPServerWorkflowModel
from app.db.models.ml_model_pipeline import MLModelPipelineConfig
from app.db.models.workflow import WorkflowModel
from app.repositories import ml_model_usage as usage_module
from app.repositories.ml_model_usage import MLModelUsageRepository
from app.services.ml_model_usage import MLModelUsageService
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    _create,
    _services,
    database_url,
    no_file_reads,
    sessions,
)


def _inference(model_id, version_id=None, name="Predict"):
    data = {"name": name, "modelId": str(model_id)}
    if version_id is not None:
        data["modelVersionId"] = str(version_id)
    return {"id": f"node-{name}", "type": "mlModelInferenceNode", "data": data}


def _calls(workflow):
    return {"id": "call", "type": "workflowExecutorNode", "data": {"workflowId": str(workflow.id)}}


@pytest_asyncio.fixture
async def db(sessions):  # noqa: F811
    async with sessions() as session:
        # Agents, servers and their owners are bare rows here: their users don't matter.
        await session.execute(sa.text("SET session_replication_role = replica"))
        await session.execute(sa.text("TRUNCATE agents, mcp_servers CASCADE"))
        yield session
        await session.rollback()


class _World:
    def __init__(self, session):
        self.session = session
        self.models, _ = _services(session)
        self.usage = MLModelUsageService(MLModelUsageRepository(session))
        self.models.usage = self.usage
        # Removing the deleted model's files is covered with the file tests.
        self.models._delete_unused_files = AsyncMock()

    async def model(self):
        return await self.models.create(_create())

    async def add(self, row):
        self.session.add(row)
        await self.session.flush()
        return row

    async def workflow(self, *nodes, agent=None, version="1", current=False, name="flow", created_by=None):
        workflow = await self.add(
            WorkflowModel(
                name=name, version=version, nodes=list(nodes), edges=[], agent_id=agent and agent.id, created_by=created_by
            )
        )
        if current:
            agent.workflow_id = workflow.id
            await self.session.flush()
        return workflow

    async def agent(self, name="Helper", **fields):
        return await self.add(AgentModel(name=name, is_active=1, operator_id=uuid.uuid4(), **fields))

    async def refused(self, model):
        with pytest.raises(AppException) as refused:
            await self.models.delete(model.id)
        assert refused.value.status_code == 409
        assert refused.value.error_key == ErrorKey.ML_MODEL_IN_USE
        return refused.value.error_variables[0]


@pytest.fixture
def world(db):
    return _World(db)


class TestUsedBy:
    @pytest.mark.asyncio
    async def test_lists_each_workflow_and_node_with_the_version_it_uses(self, world):
        model, other = await world.model(), await world.model()
        agent = await world.agent()
        old = await world.workflow(_inference(model.id), agent=agent, version="1")
        live = await world.workflow(
            _inference(model.id, name="A"),
            _inference(model.id, model.active_version_id, name="B"),
            _inference(other.id, name="C"),
            agent=agent,
            version="2",
            current=True,
        )
        await world.workflow(_inference(other.id), agent=agent, version="3")

        used_by = await world.usage.used_by(model.id)

        assert [(w.workflow_id, w.in_use, w.agent_name) for w in used_by.workflows] == [
            (live.id, True, "Helper"),
            (old.id, False, "Helper"),
        ]
        assert [(n.name, n.version_id) for n in used_by.workflows[0].nodes] == [("A", None), ("B", model.active_version_id)]
        assert used_by.hidden == [] and used_by.pipelines == []

    @pytest.mark.asyncio
    async def test_the_id_elsewhere_or_in_a_deleted_workflow_is_not_a_use(self, world):
        model = await world.model()
        await world.workflow({"id": "t", "type": "templateNode", "data": {"template": str(model.id), "modelId": str(model.id)}})
        gone = await world.workflow(_inference(model.id))
        gone.is_deleted = 1
        await world.workflow({"id": "x", "type": "mlModelInferenceNode", "data": None}, "not a node")
        assert (await world.usage.used_by(model.id)).workflows == []


class TestDelete:
    @pytest.mark.asyncio
    async def test_the_version_an_agent_runs_blocks_and_is_named(self, world):
        model, agent = await world.model(), await world.agent("Forecaster")
        await world.workflow(_inference(model.id), agent=agent, version="7", current=True)
        assert await world.refused(model) == "Forecaster (version 7)"
        assert (await world.models.get_by_id(model.id)).is_deleted == 0

    @pytest.mark.asyncio
    async def test_a_node_pinned_to_any_version_blocks_too(self, world):
        model, agent = await world.model(), await world.agent()
        await world.workflow(_inference(model.id, uuid.uuid4()), agent=agent, current=True)
        await world.refused(model)

    @pytest.mark.asyncio
    async def test_saved_versions_nothing_runs_do_not_block(self, world):
        model, agent = await world.model(), await world.agent()
        await world.workflow(_inference(model.id), agent=agent)
        await world.workflow(agent=agent, version="2", current=True)
        await world.models.delete(model.id)

    @pytest.mark.asyncio
    async def test_a_model_nothing_uses_is_deleted(self, world):
        model = await world.model()
        await world.models.delete(model.id)
        with pytest.raises(AppException):
            await world.models.get_by_id(model.id)

    @pytest.mark.asyncio
    async def test_a_workflow_without_an_agent_blocks(self, world):
        model = await world.model()
        await world.workflow(_inference(model.id), name="Direct")
        assert await world.refused(model) == "Direct (version 1)"

    @pytest.mark.asyncio
    async def test_a_saved_version_blocks_when_a_workflow_in_use_calls_it(self, world):
        model, agent, caller_agent = await world.model(), await world.agent("Inner"), await world.agent("Outer")
        inner = await world.workflow(_inference(model.id), agent=agent)
        middle = await world.workflow(_calls(inner), agent=agent, version="2")
        # A loop of calls that nothing in use starts is not a use.
        middle.nodes = [_calls(inner), _calls(middle)]
        await world.session.flush()
        assert not (await world.usage.used_by(model.id)).workflows[0].in_use
        await world.workflow(_calls(middle), agent=caller_agent, current=True)
        assert await world.refused(model) == "Inner (version 1)"

    @pytest.mark.asyncio
    async def test_a_version_an_mcp_server_exposes_blocks(self, world):
        model, agent = await world.model(), await world.agent()
        workflow = await world.workflow(_inference(model.id), agent=agent)
        server = await world.add(MCPServerModel(name="tools", auth_values={}, user_id=uuid.uuid4()))
        await world.add(
            MCPServerWorkflowModel(mcp_server_id=server.id, workflow_id=workflow.id, tool_name="t", tool_description="t")
        )
        await world.refused(model)

    @pytest.mark.asyncio
    async def test_its_own_training_pipeline_is_listed_but_does_not_block(self, world):
        model, agent = await world.model(), await world.agent()
        workflow = await world.workflow(_inference(model.id), agent=agent, name="Retrain")
        await world.add(MLModelPipelineConfig(model_id=model.id, workflow_id=workflow.id, cron_schedule="0 1 * * *"))
        (pipeline,) = (await world.usage.used_by(model.id)).pipelines
        assert (pipeline.workflow_name, pipeline.scheduled) == ("Retrain", True)
        await world.models.delete(model.id)

    @pytest.mark.asyncio
    async def test_its_own_training_workflow_blocks_only_when_an_agent_runs_it(self, world):
        model, agent = await world.model(), await world.agent("Retrainer")
        workflow = await world.workflow(_inference(model.id), name="Retrain")
        await world.add(MLModelPipelineConfig(model_id=model.id, workflow_id=workflow.id))
        assert not (await world.usage.used_by(model.id)).workflows[0].in_use
        workflow.agent_id, agent.workflow_id = agent.id, workflow.id
        await world.session.flush()
        assert await world.refused(model) == "Retrainer (version 1)"

    @pytest.mark.asyncio
    async def test_a_deleted_agents_leftover_is_named_only_while_something_runs_it(self, world):
        model, gone, caller = await world.model(), await world.agent("Gone"), await world.agent("Caller")
        leftover = await world.workflow(_inference(model.id), agent=gone, name="Leftover")
        gone.is_deleted = 1
        await world.session.flush()
        used_by = await world.usage.used_by(model.id)
        assert used_by.workflows == [] and used_by.hidden == []
        await world.workflow(_calls(leftover), agent=caller, current=True)
        assert await world.refused(model) == "Leftover (version 1)"
        assert (await world.usage.used_by(model.id)).workflows[0].agent_id is None

    @pytest.mark.asyncio
    async def test_another_models_training_pipeline_that_predicts_with_it_blocks(self, world):
        model, other, agent = await world.model(), await world.model(), await world.agent()
        workflow = await world.workflow(_inference(model.id), agent=agent)
        await world.add(MLModelPipelineConfig(model_id=other.id, workflow_id=workflow.id))
        await world.refused(model)

    @pytest.mark.asyncio
    async def test_a_long_list_is_shortened(self, world):
        model = await world.model()
        for number in range(7):
            await world.workflow(_inference(model.id), name=f"Flow {number}")
        message = await world.refused(model)
        assert message.endswith("Flow 4 (version 1), 2 more")
        text = get_error_message(ErrorKey.ML_MODEL_IN_USE, error_variables=[message])
        assert "Flow 0 (version 1)" in text


class TestOtherGroups:
    @pytest.mark.asyncio
    async def test_a_workflow_outside_the_callers_groups_is_counted_and_never_named(self, world, monkeypatch):
        model, me = await world.model(), uuid.uuid4()
        mine = await world.agent("Mine", created_by=me)
        theirs = await world.agent("Secret agent", created_by=uuid.uuid4())
        await world.workflow(_inference(model.id), agent=mine, version="1", current=True)
        secret = await world.workflow(
            _inference(model.id, model.active_version_id), agent=theirs, name="Secret flow", current=True
        )
        await world.workflow(_inference(model.id), name="Secret direct", created_by=uuid.uuid4())
        await world.add(MLModelPipelineConfig(model_id=model.id, workflow_id=secret.id))
        monkeypatch.setattr(usage_module, "get_group_scope_clause", lambda table: table.created_by == me)

        used_by = await world.usage.used_by(model.id)

        assert [w.agent_name for w in used_by.workflows] == ["Mine"]
        assert sorted(h.version_ids[0] is None for h in used_by.hidden) == [False, True]
        assert used_by.pipelines[0].workflow_name is None
        assert "Secret" not in used_by.model_dump_json()
        assert await world.refused(model) == "Mine (version 1), 2 workflows you don't have access to"


    @pytest.mark.asyncio
    async def test_a_caller_who_may_not_read_workflows_sees_only_counts(self, world):
        model = await world.model()
        workflow = await world.workflow(_inference(model.id), name="Secret flow")
        await world.add(MLModelPipelineConfig(model_id=(await world.model()).id, workflow_id=workflow.id))
        used_by = await world.usage.used_by(model.id, may_read_workflows=False)
        assert used_by.workflows == [] and len(used_by.hidden) == 1
        with pytest.raises(AppException) as refused:
            await world.models.delete(model.id, may_read_workflows=False)
        assert refused.value.error_variables == ["1 workflow you don't have access to"]


def test_the_injector_gives_the_models_service_its_usage_check():
    """Without it a delete would go through unchecked."""
    from injector import Injector, InstanceProvider
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.ml_models import MLModelsService

    injector = Injector([lambda binder: binder.bind(AsyncSession, to=InstanceProvider(SimpleNamespace()))])
    assert isinstance(injector.get(MLModelsService).usage, MLModelUsageService)
