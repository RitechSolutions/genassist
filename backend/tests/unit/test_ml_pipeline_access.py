"""A model's pipelines and runs keep a workflow from people who may not see it.

Runs the routes' own functions against a throwaway Postgres database with the real
schema and real users in two groups; skips when no Postgres is reachable. Synthetic
data only.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import HTTPException
from starlette_context import context, request_cycle_context

import app.db.events  # noqa: F401  (the group and soft delete filters)
from app.api.v1.routes import ml_model_pipeline as routes
from app.auth.utils import current_user_is_admin
from app.db.models.agent import AgentModel
from app.db.models.ml_model_pipeline import (
    ArtifactType,
    MLModelPipelineArtifact,
    MLModelPipelineConfig,
    MLModelPipelineRun,
    PipelineRunStatus,
)
from app.db.models.workflow import WorkflowModel
from app.repositories.ml_model_pipeline import (
    MLModelPipelineArtifactRepository,
    MLModelPipelineConfigRepository,
    MLModelPipelineRunRepository,
)
from app.repositories.ml_model_usage import MLModelUsageRepository
from app.repositories.ml_models import MLModelsRepository
from app.repositories.workflow import WorkflowRepository
from app.schemas.ml_model_pipeline import (
    MLModelPipelineArtifactRead,
    MLModelPipelineConfigCreate,
    MLModelPipelineConfigUpdate,
    MLModelPipelineRunCreate,
)
from app.services.ml_model_pipeline import (
    MLModelPipelineArtifactService,
    MLModelPipelineConfigService,
    MLModelPipelineRunService,
)
from app.services.ml_pipeline_access import HIDDEN_RUN_ERROR, pipeline_access, training_result
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    _create,
    _services,
    database_url,
    no_file_reads,
    sessions,
)

TRAINED = {
    "success": True,
    "model_name": "SECRET training step",
    "model_type": "linear_regression",
    "model_file_path": "ml_models/run/m_SECRET_training_step_lr.pkl",
    "pkl_file_id": "file-1",
    "feature_columns": ["a", "b"],
    "target_column": "y",
    "metrics": {"rmse": 1.5},
    "baseline": {"rmse": 2.5},
    "recipe": {"note": "SECRET recipe"},
    "warnings": ["SECRET warning"],
}
RUN_OUTPUT = {
    "status": "partial",
    "input": "SECRET input",
    "output": TRAINED,
    "failed_nodes": [{"name": "SECRET step", "error": "SECRET"}],
    "state": {"nodeExecutionStatus": {"n1": {"name": "SECRET step", "output": "SECRET rows"}}},
    "tool_events": ["SECRET tool"],
}


class _World:
    def __init__(self, session):
        self.session = session
        self.group_a, self.group_b = uuid.uuid4(), uuid.uuid4()
        self.owner, self.colleague, self.outsider = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        self.configs = MLModelPipelineConfigService(
            MLModelPipelineConfigRepository(session), MLModelsRepository(session), WorkflowRepository(session)
        )
        self.runs = MLModelPipelineRunService(
            run_repository=MLModelPipelineRunRepository(session),
            config_repository=MLModelPipelineConfigRepository(session),
            model_repository=MLModelsRepository(session),
            model_service=MagicMock(),
            model_manager=MagicMock(),
            workflow_repository=WorkflowRepository(session),
        )
        self.files = MLModelPipelineArtifactService(
            MLModelPipelineArtifactRepository(session),
            MLModelPipelineRunRepository(session),
            SimpleNamespace(is_enabled=AsyncMock(return_value=True)),
        )

    async def add(self, row):
        self.session.add(row)
        await self.session.flush()
        return row

    async def setup(self):
        for user, group in (
            (self.owner, self.group_a), (self.colleague, self.group_a), (self.outsider, self.group_b)
        ):
            await self.session.execute(
                sa.text(
                    "INSERT INTO users (id, username, email, hashed_password, is_active, user_type_id, group_id, is_deleted)"
                    " VALUES (:id, :name, :name, 'x', 1, :type, :group, 0)"
                ),
                {"id": user, "name": f"user-{user}", "type": uuid.uuid4(), "group": group},
            )
        self.model = await _services(self.session)[0].create(_create())
        self.agent = await self.add(
            AgentModel(name="SECRET agent", is_active=1, operator_id=uuid.uuid4(), created_by=self.owner)
        )
        self.workflow = await self.add(self._workflow(agent_id=self.agent.id))
        self.config = await self.add(
            MLModelPipelineConfig(model_id=self.model.id, workflow_id=self.workflow.id, is_default=True)
        )
        self.run = await self.add_run()
        return self

    def _workflow(self, **fields):
        return WorkflowModel(
            name="SECRET flow",
            version="1",
            nodes=[{"id": "n1", "type": "sqlNode", "data": {"name": "SECRET step", "query": "SECRET sql"}}],
            edges=[],
            settings={"key": "SECRET setting"},
            created_by=self.owner,
            **fields,
        )

    async def add_run(self, status=PipelineRunStatus.COMPLETED, output=RUN_OUTPUT, error=None):
        return await self.add(
            MLModelPipelineRun(
                model_id=self.model.id,
                pipeline_config_id=self.config.id,
                workflow_id=self.workflow.id,
                status=status,
                execution_output=output,
                error_message=error,
            )
        )

    async def add_file(self, kind, name):
        return await self.add(
            MLModelPipelineArtifact(
                pipeline_run_id=self.run.id, artifact_type=kind, artifact_path=f"/missing/{name}", artifact_name=name
            )
        )

    @contextmanager
    def signed_in(self, user, *, roles=("operator",), supervises=()):
        self.session.expunge_all()  # as a new request, which has loaded nothing yet
        with request_cycle_context():
            context["user_id"] = user
            context["group_id"] = {self.outsider: self.group_b}.get(user, self.group_a)
            context["supervised_group_ids"] = list(supervises)
            context["user_roles"] = [SimpleNamespace(name=role) for role in roles]
            yield

    async def access(self, permissions=("read:ml_model", "read:workflow")):
        user = SimpleNamespace(permissions=list(permissions))
        request = SimpleNamespace(state=SimpleNamespace(user=user))
        return await pipeline_access(request, MLModelUsageRepository(self.session))

    async def read_all(self, access=None):
        """The four reads of the ticket's criteria."""
        access = access or await self.access()
        model_id, config_id, run_id = self.ids
        return [
            *await routes.get_pipeline_configs(model_id, self.configs, access),
            await routes.get_pipeline_config(model_id, config_id, self.configs, access),
            *await routes.get_pipeline_runs(model_id, None, 50, 0, self.runs, access),
            await routes.get_pipeline_run(model_id, run_id, self.runs, access),
        ]

    @property
    def ids(self):
        return self._ids

    def keep_ids(self):
        self._ids = (self.model.id, self.config.id, self.run.id)
        self.workflow_id = self.workflow.id


@pytest_asyncio.fixture
async def world(sessions):  # noqa: F811
    async with sessions() as session:
        # Groups and operators are left out: only the users' group ids matter here.
        await session.execute(sa.text("SET session_replication_role = replica"))
        await session.execute(sa.text("TRUNCATE agents, users CASCADE"))
        world = await _World(session).setup()
        world.keep_ids()
        yield world
        await session.rollback()


def _assert_hidden(items):
    for item in items:
        assert item.workflow_hidden and item.workflow is None
        assert "SECRET" not in item.model_dump_json()


def _assert_shown(items):
    for item in items:
        assert not item.workflow_hidden
        assert item.workflow.name == "SECRET flow" and item.workflow.nodes and item.workflow.settings


class TestWhoSeesTheWorkflow:
    @pytest.mark.asyncio
    async def test_another_group_gets_the_pipelines_and_runs_without_the_workflow(self, world):
        with world.signed_in(world.outsider):
            items = await world.read_all()
        assert len(items) == 4
        _assert_hidden(items)
        # What the page needs to run the pipeline and to show and promote the run stays.
        assert {item.workflow_id for item in items} == {world.workflow_id}
        output = items[-1].execution_output["output"]
        assert output["metrics"] == {"rmse": 1.5} and output["baseline"] == {"rmse": 2.5}
        assert output["pkl_file_id"] == "file-1" and output["feature_columns"] == ["a", "b"]

    @pytest.mark.asyncio
    async def test_the_same_group_sees_everything_as_before(self, world):
        with world.signed_in(world.colleague):
            items = await world.read_all()
        _assert_shown(items)
        assert items[-1].execution_output == RUN_OUTPUT

    @pytest.mark.asyncio
    async def test_a_supervisor_of_the_group_sees_it(self, world):
        with world.signed_in(world.outsider, roles=("supervisor",), supervises=[world.group_a]):
            _assert_shown(await world.read_all())

    @pytest.mark.asyncio
    async def test_an_admin_sees_every_workflow_also_a_deleted_one(self, world):
        with world.signed_in(world.outsider, roles=("admin",)):
            assert current_user_is_admin()
            _assert_shown(await world.read_all())
        await world.session.execute(
            sa.text("UPDATE workflows SET is_deleted = 1 WHERE id = :id"), {"id": world.workflow_id}
        )
        with world.signed_in(world.outsider, roles=("admin",)):
            items = await world.read_all()
        assert not any(item.workflow_hidden for item in items)
        assert items[-1].execution_output == RUN_OUTPUT

    @pytest.mark.asyncio
    async def test_the_right_group_without_the_read_workflow_permission(self, world):
        with world.signed_in(world.colleague):
            _assert_hidden(await world.read_all(await world.access(["read:ml_model"])))

    @pytest.mark.asyncio
    async def test_a_workflow_without_an_agent_goes_by_its_creator(self, world):
        await world.session.execute(sa.text("UPDATE workflows SET agent_id = NULL"))
        with world.signed_in(world.outsider):
            _assert_hidden(await world.read_all())
        with world.signed_in(world.colleague):
            _assert_shown(await world.read_all())

    @pytest.mark.asyncio
    async def test_each_pipeline_of_a_model_is_judged_by_its_own_workflow(self, world):
        open_flow = WorkflowModel(name="Open flow", version="1", nodes=[], edges=[], created_by=world.outsider)
        await world.add(open_flow)
        await world.add(MLModelPipelineConfig(model_id=world.ids[0], workflow_id=open_flow.id))
        with world.signed_in(world.outsider):
            configs = await routes.get_pipeline_configs(world.ids[0], world.configs, await world.access())
        assert [(c.workflow and c.workflow.name, c.workflow_hidden) for c in configs] == [
            (None, True), ("Open flow", False)
        ]


class TestWrites:
    @pytest.mark.asyncio
    async def test_editing_or_running_the_pipeline_does_not_return_the_workflow(self, world):
        model_id, config_id, _ = world.ids
        with world.signed_in(world.outsider):
            access = await world.access()
            updated = await routes.update_pipeline_config(
                model_id, config_id, MLModelPipelineConfigUpdate(cron_schedule="0 0 * * *"), world.configs, access
            )
            run = await routes.create_pipeline_run(
                model_id,
                MLModelPipelineRunCreate(
                    model_id=model_id, pipeline_config_id=config_id, workflow_id=world.workflow_id
                ),
                MagicMock(),
                world.runs,
                access,
            )
        assert updated.cron_schedule == "0 0 * * *"
        _assert_hidden([updated, run])

    @pytest.mark.asyncio
    async def test_a_new_pipeline_returns_the_workflow_to_its_group(self, world):
        with world.signed_in(world.colleague):
            created = await routes.create_pipeline_config(
                world.ids[0],
                MLModelPipelineConfigCreate(model_id=world.ids[0], workflow_id=world.workflow_id),
                world.configs,
                await world.access(),
            )
        assert not created.workflow_hidden


class TestRunDetails:
    @pytest.mark.asyncio
    async def test_a_failed_run_says_only_that_it_failed(self, world):
        failed = await world.add_run(
            PipelineRunStatus.FAILED, {**RUN_OUTPUT, "output": {"success": False, "error": "SECRET"}}, "SECRET step: SECRET"
        )
        run_id = failed.id
        with world.signed_in(world.outsider):
            run = await routes.get_pipeline_run(world.ids[0], run_id, world.runs, await world.access())
        assert run.error_message == HIDDEN_RUN_ERROR and run.execution_output is None
        with world.signed_in(world.colleague):
            run = await routes.get_pipeline_run(world.ids[0], run_id, world.runs, await world.access())
        assert run.error_message == "SECRET step: SECRET"

    @pytest.mark.parametrize(
        "output",
        [
            None,
            "text",
            {},
            {"output": "a chat reply"},
            {"output": {"success": True, "rows": ["another step's data"]}},
            {"output": {"success": False, "error": "x", "model_file_path": "f"}},
        ],
    )
    def test_only_a_training_result_is_kept(self, output):
        assert training_result(output) is None

    def test_the_model_file_keeps_its_folder_but_not_its_name(self):
        assert training_result({"output": TRAINED})["output"]["model_file_path"] == "ml_models/run/model.pkl"

    @pytest.mark.asyncio
    async def test_the_hidden_file_downloads_without_its_name(self, world, tmp_path, monkeypatch):
        model_id, _, run_id = world.ids
        path = tmp_path / "m_SECRET_step.pkl"
        path.write_bytes(b"model")
        monkeypatch.setattr("app.services.ml_pipeline_run_files.is_run_file", lambda *_: True)
        record = SimpleNamespace(
            id=uuid.uuid4(),
            pipeline_run_id=run_id,
            artifact_type=ArtifactType.MODEL_FILE,
            artifact_path=str(path),
            artifact_name=path.name,
            file_size=5,
            created_at=datetime.now(),
        )
        service = SimpleNamespace(
            get_by_id=AsyncMock(return_value=MLModelPipelineArtifactRead.model_validate(record))
        )
        for user, name in ((world.outsider, "model.pkl"), (world.colleague, path.name)):
            with world.signed_in(user):
                response = await routes.download_artifact(model_id, run_id, record.id, service, await world.access())
            assert response.filename == name and str(response.path).endswith(path.name)

    @pytest.mark.asyncio
    async def test_only_the_model_file_is_listed_and_downloads(self, world):
        await world.add_file(ArtifactType.MODEL_FILE, "m_SECRET_step.pkl")
        data = await world.add_file(ArtifactType.DATA, "SECRET.csv")
        model_id, _, run_id = world.ids
        data_id = data.id

        async def names(access):
            files = await routes.get_pipeline_artifacts(model_id, run_id, False, world.files, access)
            return sorted(file.artifact_name for file in files)

        with world.signed_in(world.outsider):
            access = await world.access()
            assert await names(access) == ["model.pkl"]  # without its name, which holds the step's
            files = await routes.get_pipeline_artifacts(model_id, run_id, False, world.files, access)
            assert files[0].artifact_path == "/missing/model.pkl"
            with pytest.raises(HTTPException) as refused:
                await routes.download_artifact(model_id, run_id, data_id, world.files, access)
        assert refused.value.status_code == 404 and "on disk" not in refused.value.detail
        with world.signed_in(world.colleague):
            access = await world.access()
            assert await names(access) == ["SECRET.csv", "m_SECRET_step.pkl"]
            with pytest.raises(HTTPException) as missing:  # past the check: there is no such file here
                await routes.download_artifact(model_id, run_id, data_id, world.files, access)
        assert "on disk" in missing.value.detail


def test_every_pipeline_route_that_returns_a_workflow_applies_the_rule():
    for route in routes.router.routes:
        if "PipelineConfigRead" in str(route.response_model) or "PipelineRunRead" in str(route.response_model):
            assert pipeline_access in [dependency.call for dependency in route.dependant.dependencies], route.path
