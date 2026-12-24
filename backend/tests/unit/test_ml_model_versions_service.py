"""A model keeps a new version for every change to its file or inputs.

Runs MLModelsService and MLModelVersionsService against a throwaway Postgres
database with the real schema. Skips when no Postgres is reachable. The model
file check is switched off; synthetic models only.
"""

import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.db.models  # noqa: F401  (registers every table)
from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.base import Base
from app.db.models.ml_model import MLModel, MLModelVersion
from app.db.models.ml_model_pipeline import MLModelPipelineConfig, MLModelPipelineRun
from app.db.models.workflow import WorkflowModel
from app.repositories.ml_model_versions import MLModelVersionsRepository
from app.repositories.ml_models import MLModelsRepository
from app.schemas.ml_model import ML_MODELS_DIR, MLModelCreate, MLModelEvaluationRead, MLModelUpdate
from app.services import ml_model_versions as versions_module
from app.services import ml_models as models_module
from app.services.ml_model_versions import MLModelVersionsService, VersionOrigin, versioned_values
from app.services.ml_models import MLModelsService

SHA = "a" * 64


@pytest.fixture(scope="module")
def database_url():
    server = make_url(settings.DATABASE_URL_SYNC)
    name = f"test_versions_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(server.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except sa.exc.OperationalError as e:
        admin.dispose()
        pytest.skip(f"no Postgres to run the versions tests against: {e.orig}")
    sync = sa.create_engine(server.set(database=name))
    try:
        with sync.begin() as conn:
            conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            Base.metadata.create_all(conn)
        sync.dispose()
        yield make_url(settings.DATABASE_URL).set(database=name)
    finally:
        sync.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest_asyncio.fixture
async def sessions(database_url):
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(sa.text("TRUNCATE ml_models, ml_model_versions, workflows, files CASCADE"))
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def no_file_reads(monkeypatch, tmp_path):
    """No model file is opened or downloaded: the file check passes and checksums
    of uploaded files are a fixed value. Local files live in tmp_path."""
    monkeypatch.setattr(models_module, "validate_model_artifact_registration", AsyncMock(return_value=None))
    from app.services.ml_model_artifacts import sha256_of_file

    async def fake_checksum(pkl_file, pkl_file_id):
        # Uploaded files aren't downloaded; a local copy is really read.
        return SHA if pkl_file_id else sha256_of_file(pkl_file)

    checksum = AsyncMock(side_effect=fake_checksum)
    monkeypatch.setattr("app.services.ml_model_artifacts.artifact_sha256", checksum)
    local = tmp_path / "ml_models"
    local.mkdir()
    monkeypatch.setattr(
        versions_module,
        "resolve_model_path",
        lambda path: str(local / os.path.basename(path)) if path and path.startswith(ML_MODELS_DIR) else None,
    )
    monkeypatch.setattr(versions_module, "VERSION_FILES_DIR", str(tmp_path / "versions"))
    return {"checksum": checksum, "local": local}


def _services(session):
    versions = MLModelVersionsService(MLModelVersionsRepository(session))
    return MLModelsService(MLModelsRepository(session), versions), versions


def _create(**fields):
    return MLModelCreate(**{
        "name": f"synthetic {uuid.uuid4().hex[:8]}",
        "description": "synthetic",
        "model_type": "linear_regression",
        "features": ["a", "b"],
        "target_variable": "y",
        "pkl_file_id": str(uuid.uuid4()),
        **fields,
    })


async def _versions(session, model_id):
    result = await session.execute(
        sa.select(MLModelVersion).where(MLModelVersion.model_id == model_id).order_by(MLModelVersion.version_number)
    )
    return list(result.scalars().all())


def _assert_row_mirrors(model, version):
    assert model.active_version_id == version.id
    assert str(model.pkl_file_id or "") == str(version.pkl_file_id or "")
    assert model.features == version.features
    assert model.target_variable == version.target_variable
    assert model.inference_params == version.inference_params
    assert (model.training_metrics or None) == version.training_metrics
    assert getattr(model.model_type, "value", model.model_type) == getattr(version.model_type, "value", version.model_type)


class TestCreate:
    @pytest.mark.asyncio
    async def test_a_new_model_gets_an_active_v1(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            await session.commit()
            (v1,) = await _versions(session, model.id)

        assert v1.version_number == 1
        assert v1.stage == "candidate"
        assert v1.source == "upload"
        assert v1.score_status == "not_scored"
        assert v1.file_sha256 == SHA
        assert v1.pkl_file is None
        _assert_row_mirrors(model, v1)

    @pytest.mark.asyncio
    async def test_a_trained_model_records_its_scores_workflow_and_checksum(self, sessions, no_file_reads):
        async with sessions() as session:
            workflow = WorkflowModel(name="synthetic training", version="2.1", nodes=[], edges=[])
            session.add(workflow)
            await session.flush()
            service, _ = _services(session)
            model = await service.create(
                _create(),
                training_metrics={"r2": 0.9},
                trained_by=(workflow.id, "n2"),
                version_origin=VersionOrigin(source="training", trained_by=(workflow.id, "n2"), file_sha256="b" * 64),
            )
            await session.commit()
            (v1,) = await _versions(session, model.id)

        assert (v1.source, v1.score_status, v1.file_sha256) == ("training", "scored", "b" * 64)
        assert (v1.trained_by_workflow_id, v1.trained_by_workflow_version, v1.trained_by_node_id) == (
            workflow.id, "2.1", "n2"
        )
        no_file_reads["checksum"].assert_not_awaited()


    @pytest.mark.asyncio
    async def test_a_model_with_no_file_gets_no_version_until_it_has_one(self, sessions):
        """A pipeline's model before its first run has nothing to version."""
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None))
            await service.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 1}}))
            await session.commit()
            assert await _versions(session, model.id) == []
            assert model.active_version_id is None

            model = await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await session.commit()
            (v1,) = await _versions(session, model.id)

        assert v1.version_number == 1
        _assert_row_mirrors(model, v1)


class TestUpdate:
    @pytest.mark.asyncio
    async def test_name_and_description_make_no_version(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            await service.update(model.id, MLModelUpdate(name=f"renamed {uuid.uuid4().hex[:6]}", description="new"))
            await session.commit()
            assert len(await _versions(session, model.id)) == 1

    @pytest.mark.asyncio
    async def test_sending_the_same_values_back_makes_no_version(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(inference_params={"feature_defaults": {"a": 1}}))
            await service.update(model.id, MLModelUpdate(
                features=["a", "b"], target_variable="y", inference_params={"feature_defaults": {"a": 1}},
                pkl_file_id=model.pkl_file_id,
            ))
            await service.update(model.id, MLModelUpdate(), training_metrics={})
            await session.commit()
            assert len(await _versions(session, model.id)) == 1

    @pytest.mark.asyncio
    async def test_new_inference_settings_make_a_new_version_with_the_same_file(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            file_id = model.pkl_file_id
            model = await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": 2}}))
            await session.commit()
            v1, v2 = await _versions(session, model.id)

        assert (v1.stage, v2.stage) == ("retired", "candidate")
        assert (v2.version_number, v2.source) == (2, "edit")
        assert v2.pkl_file_id == v1.pkl_file_id == str(file_id)
        assert v1.inference_params is None
        assert v2.inference_params == {"feature_defaults": {"a": 2}}
        _assert_row_mirrors(model, v2)

    @pytest.mark.asyncio
    async def test_a_new_file_is_an_upload_version_and_clears_the_scores(self, sessions):
        new_file = str(uuid.uuid4())
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(), training_metrics={"r2": 0.8})
            model = await service.update(model.id, MLModelUpdate(pkl_file_id=new_file))
            await session.commit()
            v1, v2 = await _versions(session, model.id)

        assert (v1.score_status, v2.score_status) == ("scored", "not_scored")
        assert (v2.source, v2.pkl_file_id, v2.training_metrics) == ("upload", new_file, None)
        _assert_row_mirrors(model, v2)

    @pytest.mark.asyncio
    async def test_a_model_without_a_version_gets_one_on_its_next_change(self, sessions):
        """A model the migration skipped (its file was gone) starts at v1 once it changes."""
        async with sessions() as session:
            service, _ = _services(session)
            model = MLModel(name="synthetic legacy", description="", model_type="linear_regression",
                            features=["a"], target_variable="y")
            session.add(model)
            await session.flush()
            model = await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await session.commit()
            (v1,) = await _versions(session, model.id)

        assert v1.version_number == 1
        _assert_row_mirrors(model, v1)


class TestLocalFiles:
    @pytest.mark.asyncio
    async def test_a_local_only_file_gets_its_own_copy_and_checksum(self, sessions, no_file_reads):
        trained = no_file_reads["local"] / "synthetic.pkl"
        trained.write_bytes(b"first run")
        path = os.path.join(ML_MODELS_DIR, "synthetic.pkl")
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=path))
            await session.commit()
            (v1,) = await _versions(session, model.id)

        assert v1.source == "edit"
        assert v1.pkl_file != path and os.path.isfile(v1.pkl_file)
        assert model.pkl_file == v1.pkl_file
        assert v1.file_sha256 == hashlib.sha256(b"first run").hexdigest()
        # The next run writes the same name; the version's copy is unchanged.
        trained.write_bytes(b"second run")
        with open(v1.pkl_file, "rb") as copy:
            assert copy.read() == b"first run"


class TestActivateAndRetire:
    @pytest.mark.asyncio
    async def test_activating_an_older_version_puts_its_file_and_inputs_back(self, sessions):
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(), training_metrics={"r2": 0.7})
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4()), features=["a"]))
            v1, v2 = await _versions(session, model.id)
            await versions.activate(model.id, v1.id)
            await session.commit()
            model = await session.get(MLModel, model.id)

        assert (v1.stage, v2.stage) == ("candidate", "retired")
        _assert_row_mirrors(model, v1)

    @pytest.mark.asyncio
    async def test_the_active_version_cannot_be_retired(self, sessions):
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create())
            (v1,) = await _versions(session, model.id)
            with pytest.raises(AppException) as error:
                await versions.retire(model.id, v1.id)
        assert error.value.error_key is ErrorKey.ML_MODEL_VERSION_IS_ACTIVE

    @pytest.mark.asyncio
    async def test_a_version_of_another_model_is_not_found(self, sessions):
        async with sessions() as session:
            service, versions = _services(session)
            first, second = await service.create(_create()), await service.create(_create())
            (other,) = await _versions(session, second.id)
            with pytest.raises(AppException) as error:
                await versions.activate(first.id, other.id)
        assert error.value.error_key is ErrorKey.ML_MODEL_VERSION_NOT_FOUND


class TestVersionNumbers:
    @pytest.mark.asyncio
    async def test_two_changes_finishing_together_take_different_numbers(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            await session.commit()

        async def change(params):
            async with sessions() as session:
                service, _ = _services(session)
                await service.update(model.id, MLModelUpdate(inference_params=params))
                await asyncio.sleep(0.05)  # keep the lock while the other change waits
                await session.commit()

        await asyncio.gather(*(change({"feature_defaults": {"a": n}}) for n in range(3)))
        async with sessions() as session:
            versions = await _versions(session, model.id)
            model = await session.get(MLModel, model.id)

        assert [v.version_number for v in versions] == [1, 2, 3, 4]
        assert [v.stage for v in versions] == ["retired"] * 3 + ["candidate"]
        assert model.active_version_id == versions[-1].id


class TestFileProtection:
    @pytest.mark.asyncio
    async def test_a_retired_versions_file_still_counts_as_used(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            old_file = uuid.UUID(model.pkl_file_id)
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            repository = MLModelsRepository(session)
            assert await repository.is_file_referenced(old_file)
            await service.repository.delete(model.id)
            assert not await repository.is_file_referenced(old_file)


async def _pipeline_run(session, model_id):
    from app.db.models.ml_model_pipeline import MLModelPipelineConfig, MLModelPipelineRun, PipelineRunStatus

    workflow = WorkflowModel(name=f"synthetic pipeline {uuid.uuid4().hex[:6]}", version="1", nodes=[], edges=[])
    session.add(workflow)
    await session.flush()
    config = MLModelPipelineConfig(model_id=model_id, workflow_id=workflow.id)
    session.add(config)
    await session.flush()
    run = MLModelPipelineRun(
        model_id=model_id, pipeline_config_id=config.id, workflow_id=workflow.id, status=PipelineRunStatus.COMPLETED
    )
    session.add(run)
    await session.flush()
    return run


class TestPipelineRuns:
    @pytest.mark.asyncio
    async def test_a_version_trained_by_a_pipeline_run_names_the_run(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=str(uuid.uuid4())),
                version_origin=VersionOrigin(source="training", pipeline_run_id=run.id, file_sha256=SHA),
            )
            await session.commit()
            _, v2 = await _versions(session, model.id)
        assert v2.pipeline_run_id == run.id

    @pytest.mark.asyncio
    async def test_a_trained_version_stores_its_recipe_and_a_promoted_run_keeps_it(self, sessions):
        recipe = {"schema_version": 1, "random_seed": {"split": 42}, "data": {"rows": {"training": 80}}}
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            run_file = str(uuid.uuid4())
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=run_file),
                version_origin=VersionOrigin(
                    source="training", pipeline_run_id=run.id, file_sha256=SHA, recipe=recipe
                ),
            )
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=run_file),
                version_origin=VersionOrigin(
                    source="training", trained_by=(run.workflow_id, None), pipeline_run_id=run.id, promoted_run=True
                ),
            )
            await session.commit()
            first, trained, uploaded, promoted = await _versions(session, model.id)
        assert first.recipe is None  # created, not trained
        assert trained.recipe == recipe
        assert uploaded.recipe is None  # an upload says nothing of how it was trained
        assert promoted.recipe == recipe  # the run's recipe, from the version it trained

    @pytest.mark.asyncio
    async def test_an_edit_that_keeps_the_file_keeps_its_recipe(self, sessions):
        recipe = {"schema_version": 1, "random_seed": {"split": 42}}
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            trained_file = str(uuid.uuid4())
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=trained_file),
                version_origin=VersionOrigin(source="training", file_sha256=SHA, recipe=recipe),
            )
            await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": 2}}))
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await session.commit()
            _, trained, edited, uploaded = await _versions(session, model.id)
        assert (edited.source, edited.pkl_file_id) == ("edit", trained_file)
        assert edited.recipe == recipe  # same file, so the same training
        assert uploaded.recipe is None  # a new file says nothing of how it was trained

    @pytest.mark.asyncio
    async def test_a_promoted_run_with_no_recorded_version_keeps_its_own_recipe(self, sessions):
        recipe = {"schema_version": 1, "random_seed": {"split": 42}}
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=str(uuid.uuid4())),
                version_origin=VersionOrigin(
                    source="training", trained_by=(run.workflow_id, None), pipeline_run_id=run.id,
                    promoted_run=True, recipe=recipe,
                ),
            )
            await session.commit()
            *_, promoted = await _versions(session, model.id)
        assert promoted.recipe == recipe

    @pytest.mark.asyncio
    async def test_a_run_of_another_model_is_not_recorded(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model, other = await service.create(_create()), await service.create(_create())
            run = await _pipeline_run(session, other.id)
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=str(uuid.uuid4())),
                version_origin=VersionOrigin(source="training", pipeline_run_id=run.id, file_sha256=SHA),
            )
            await session.commit()
            _, v2 = await _versions(session, model.id)
        assert v2.pipeline_run_id is None


    @pytest.mark.asyncio
    async def test_promoting_an_earlier_run_keeps_the_workflow_version_that_trained_it(self, sessions):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            workflow = await session.get(WorkflowModel, run.workflow_id)
            run_file = str(uuid.uuid4())
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=run_file),
                version_origin=VersionOrigin(
                    source="training", trained_by=(workflow.id, "train"), pipeline_run_id=run.id, file_sha256=SHA
                ),
            )
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            workflow.version = "2"  # saved as a newer version after the run
            await session.flush()
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=run_file),
                version_origin=VersionOrigin(
                    source="training", trained_by=(workflow.id, None), pipeline_run_id=run.id, promoted_run=True
                ),
            )
            await session.commit()
            *_, trained, _, promoted = await _versions(session, model.id)

        assert trained.trained_by_workflow_version == "1"
        assert (promoted.pipeline_run_id, promoted.trained_by_workflow_version, promoted.trained_by_node_id) == (
            run.id, "1", "train"
        )
        assert model.active_version_id == promoted.id

    @pytest.mark.asyncio
    async def test_a_promoted_run_with_no_recorded_version_has_no_workflow_version(self, sessions):
        """A run from before versions recorded nothing; today's label would be a guess."""
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            await service.update(
                model.id,
                MLModelUpdate(pkl_file_id=str(uuid.uuid4())),
                version_origin=VersionOrigin(
                    source="training", trained_by=(run.workflow_id, None), pipeline_run_id=run.id, promoted_run=True
                ),
            )
            await session.commit()
            _, promoted = await _versions(session, model.id)

        assert promoted.pipeline_run_id == run.id
        assert promoted.trained_by_workflow_id == run.workflow_id
        assert promoted.trained_by_workflow_version is None


class TestSavesThatRace:
    @pytest.mark.asyncio
    async def test_a_save_compares_with_the_active_version_not_its_own_earlier_read(self, sessions):
        """A save that read the row before another save changed it still leaves the
        row mirroring its Active version."""
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create())
            await session.commit()
            stale_before = versioned_values(model)
            # Another save made v2 with new settings; this save then put the old ones back.
            await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": 2}}))
            model.inference_params = None
            await session.flush()
            await versions.record_if_changed(model.id, stale_before, VersionOrigin(source="edit"))
            await session.commit()
            v1, v2, v3 = await _versions(session, model.id)
            model = await session.get(MLModel, model.id)

        assert v3.inference_params is None
        _assert_row_mirrors(model, v3)

    @pytest.mark.asyncio
    async def test_a_save_that_matches_the_active_version_makes_none(self, sessions):
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create())
            stale_before = {**versioned_values(model), "features": ["old"]}
            assert await versions.record_if_changed(model.id, stale_before, VersionOrigin(source="edit")) is None
            assert len(await _versions(session, model.id)) == 1


class TestFailedVersion:
    @pytest.mark.asyncio
    async def test_a_version_that_cannot_be_saved_leaves_the_model_as_it_was(self, sessions, monkeypatch):
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create())
            model_id, old_file = model.id, model.pkl_file_id
            monkeypatch.setattr(versions, "record_version", AsyncMock(side_effect=OSError("disk full")))
            with pytest.raises(OSError):
                await service.update(model_id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await session.commit()
            model = await session.get(MLModel, model_id, populate_existing=True)
            (v1,) = await _versions(session, model_id)

        assert model.pkl_file_id == old_file
        _assert_row_mirrors(model, v1)

    @pytest.mark.asyncio
    async def test_a_model_whose_v1_cannot_be_saved_is_not_created(self, sessions, monkeypatch):
        async with sessions() as session:
            service, versions = _services(session)
            monkeypatch.setattr(versions, "record_version", AsyncMock(side_effect=OSError("disk full")))
            created = _create()
            with pytest.raises(OSError):
                await service.create(created)
            await session.commit()
            assert await service.repository.get_by_name(created.name) is None


class TestFileWork:
    @pytest.mark.asyncio
    async def test_a_settings_edit_reuses_the_files_checksum(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            no_file_reads["checksum"].reset_mock()
            await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": 3}}))
            await session.commit()
            v1, v2 = await _versions(session, model.id)

        no_file_reads["checksum"].assert_not_awaited()
        assert v2.file_sha256 == v1.file_sha256 == SHA

    @pytest.mark.asyncio
    async def test_a_new_upload_is_checksummed_before_the_save(self, sessions, no_file_reads, monkeypatch):
        order = []
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            checksum = no_file_reads["checksum"].side_effect

            async def tracked_checksum(*args):
                order.append("checksum")
                return await checksum(*args)

            no_file_reads["checksum"].side_effect = tracked_checksum
            update = service.repository.update

            async def tracked_update(*args):
                order.append("save")
                return await update(*args)

            monkeypatch.setattr(service.repository, "update", tracked_update)
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await session.commit()
            _, v2 = await _versions(session, model.id)

        assert order == ["checksum", "save"]
        assert v2.file_sha256 == SHA

    @pytest.mark.asyncio
    async def test_a_local_file_is_copied_once_while_it_is_unchanged(self, sessions, no_file_reads):
        (no_file_reads["local"] / "synthetic.pkl").write_bytes(b"run")
        path = os.path.join(ML_MODELS_DIR, "synthetic.pkl")
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=path))
            for n in range(2):
                await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": n}}))
            await session.commit()
            versions = await _versions(session, model.id)

        assert len(versions) == 3
        assert {v.pkl_file for v in versions} == {versions[0].pkl_file}
        assert len(os.listdir(os.path.dirname(versions[0].pkl_file))) == 1


class TestDelete:
    @pytest.mark.asyncio
    async def test_deleting_a_model_removes_its_earlier_versions_files(self, sessions, no_file_reads, monkeypatch):
        from app.dependencies import injector as injector_module

        file_manager = AsyncMock()
        monkeypatch.setattr(injector_module.injector, "get", lambda cls: file_manager)
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            first_file = model.pkl_file_id
            shared = await service.create(_create(pkl_file_id=first_file))  # another model uses it too
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            second_file = model.pkl_file_id
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))
            await service.delete(model.id)
            await session.commit()

        deleted = [call.args[0] for call in file_manager.delete_file.await_args_list]
        assert str(second_file) in deleted  # only an earlier version used it
        # Its stored object goes only when the delete commits.
        assert all(call.kwargs == {"storage_after_commit": True} for call in file_manager.delete_file.await_args_list)
        assert str(first_file) not in deleted  # still the other model's file
        assert shared.pkl_file_id == first_file

    @pytest.mark.asyncio
    async def test_deleting_a_model_keeps_its_file_when_another_models_version_uses_it(
        self, sessions, no_file_reads, monkeypatch
    ):
        from app.dependencies import injector as injector_module

        file_manager = AsyncMock()
        monkeypatch.setattr(injector_module.injector, "get", lambda cls: file_manager)
        async with sessions() as session:
            service, _ = _services(session)
            keep = await service.create(_create(name="keep"))
            file_a = keep.pkl_file_id
            await service.update(keep.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))  # v1 retired with A
            gone = await service.create(_create(name="gone", pkl_file_id=file_a))
            await service.delete(gone.id)
            await session.commit()
            v1 = next(v for v in await _versions(session, keep.id) if v.version_number == 1)

        deleted = [call.args[0] for call in file_manager.delete_file.await_args_list]
        assert str(file_a) not in deleted  # keep's retired v1 still uses it
        assert str(v1.pkl_file_id) == str(file_a)

    @pytest.mark.asyncio
    async def test_deleting_a_model_keeps_a_file_another_live_model_uses(self, sessions, no_file_reads, monkeypatch):
        from app.dependencies import injector as injector_module

        file_manager = AsyncMock()
        monkeypatch.setattr(injector_module.injector, "get", lambda cls: file_manager)
        async with sessions() as session:
            service, _ = _services(session)
            first = await service.create(_create(name="first"))
            await service.create(_create(name="second", pkl_file_id=first.pkl_file_id))
            await service.delete(first.id)
            await session.commit()

        assert file_manager.delete_file.await_count == 0

    @pytest.mark.asyncio
    async def test_deleting_a_model_removes_a_file_nothing_else_uses(self, sessions, no_file_reads, monkeypatch):
        from app.dependencies import injector as injector_module

        file_manager = AsyncMock()
        monkeypatch.setattr(injector_module.injector, "get", lambda cls: file_manager)
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(name="alone"))
            await service.delete(model.id)
            await session.commit()

        deleted = [call.args[0] for call in file_manager.delete_file.await_args_list]
        assert deleted == [str(model.pkl_file_id)]

    @pytest.mark.asyncio
    async def test_deleting_a_local_model_removes_its_version_copies(self, sessions, no_file_reads):
        (no_file_reads["local"] / "synthetic.pkl").write_bytes(b"run")
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=os.path.join(ML_MODELS_DIR, "synthetic.pkl")))
            folder = os.path.dirname(model.pkl_file)
            assert os.path.isdir(folder)
            await service.delete(model.id)
            await session.commit()
        assert not os.path.exists(folder)

    @pytest.mark.asyncio
    async def test_a_delete_that_rolls_back_keeps_the_version_copies(self, sessions, no_file_reads):
        (no_file_reads["local"] / "synthetic.pkl").write_bytes(b"run")
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=os.path.join(ML_MODELS_DIR, "synthetic.pkl")))
            await session.commit()
            folder = os.path.dirname(model.pkl_file)
            await service.delete(model.id)
            await session.rollback()
        assert os.path.isdir(folder)


    @pytest.mark.asyncio
    async def test_deleting_a_local_model_removes_the_file_it_was_registered_from(
        self, sessions, no_file_reads, monkeypatch
    ):
        monkeypatch.setattr(models_module, "is_in_ml_models_dir", lambda path: True)
        registered = no_file_reads["local"] / "synthetic.pkl"
        registered.write_bytes(b"run")
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=os.path.join(ML_MODELS_DIR, "synthetic.pkl")))
            (v1,) = await _versions(session, model.id)
            assert v1.source_pkl_file == str(registered)
            await session.commit()
            model_id = model.id
            await service.delete(model_id)
            await session.rollback()
            assert registered.exists()  # a delete that rolls back keeps it
            await service.delete(model_id)
            await session.commit()
        assert not registered.exists()

    @pytest.mark.asyncio
    async def test_a_registered_file_another_model_was_saved_from_is_kept(self, sessions, no_file_reads, monkeypatch):
        monkeypatch.setattr(models_module, "is_in_ml_models_dir", lambda path: True)
        registered = no_file_reads["local"] / "synthetic.pkl"
        registered.write_bytes(b"run")
        path = os.path.join(ML_MODELS_DIR, "synthetic.pkl")
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=path))
            await service.create(_create(pkl_file_id=None, pkl_file=path))
            await service.delete(model.id)
            await session.commit()
        assert registered.exists()


    @pytest.mark.asyncio
    async def test_a_version_copy_another_model_points_at_is_kept(self, sessions, no_file_reads, monkeypatch):
        """The model's versions folder isn't removed whole while another model uses a file in it."""
        monkeypatch.setattr(models_module, "is_in_ml_models_dir", lambda path: True)
        (no_file_reads["local"] / "synthetic.pkl").write_bytes(b"run")
        path = os.path.join(ML_MODELS_DIR, "synthetic.pkl")
        async with sessions() as session:
            service, _ = _services(session)
            first = await service.create(_create(pkl_file_id=None, pkl_file=path))
            copy = first.pkl_file
            other = await service.create(_create(pkl_file_id=None, pkl_file=path))
            # e.g. a model whose own copy couldn't be written keeps pointing at this one
            await session.execute(sa.update(MLModel).where(MLModel.id == other.id).values(pkl_file=copy))
            await service.delete(first.id)
            await session.commit()
        assert os.path.isfile(copy)

    @pytest.mark.asyncio
    async def test_an_upload_another_model_names_only_by_path_is_kept(self, sessions, no_file_reads, monkeypatch, tmp_path):
        from types import SimpleNamespace
        from app.dependencies import injector as injector_module

        upload_id = uuid.uuid4()
        stored = SimpleNamespace(id=upload_id, storage_provider="local", storage_path=str(tmp_path), path="ml_models/u.pkl")
        file_manager = AsyncMock()
        file_manager.get_file_by_id.return_value = stored
        monkeypatch.setattr(injector_module.injector, "get", lambda cls: file_manager)
        async with sessions() as session:
            service, _ = _services(session)
            first = await service.create(_create(pkl_file_id=str(upload_id)))
            other = await service.create(_create())
            await session.execute(
                sa.update(MLModel).where(MLModel.id == other.id)
                .values(pkl_file=f"{tmp_path}/ml_models/u.pkl", pkl_file_id=None)
            )
            await service.delete(first.id)
            await session.commit()

        deleted = [str(call.args[0]) for call in file_manager.delete_file.await_args_list]
        assert str(upload_id) not in deleted


class TestCopyFailure:
    @pytest.mark.asyncio
    async def test_a_failed_copy_still_saves_the_model_with_its_file_in_place(self, sessions, no_file_reads, monkeypatch):
        (no_file_reads["local"] / "synthetic.pkl").write_bytes(b"run")
        path = os.path.join(ML_MODELS_DIR, "synthetic.pkl")

        def disk_full(*_):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(versions_module.shutil, "copyfile", disk_full)
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(pkl_file_id=None, pkl_file=path))
            await session.commit()
            [version] = await versions.list_versions(model.id)

        assert model.pkl_file == path
        assert version.pkl_file == path


def _training(run=None, sha=SHA):
    return VersionOrigin(source="training", pipeline_run_id=run.id if run else None, file_sha256=sha)


class TestCandidates:
    """A pipeline run keeps its result as a candidate; only activating it changes the model."""

    @pytest.mark.asyncio
    async def test_retrains_add_candidates_and_leave_the_active_version_and_row(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(), training_metrics={"r2": 0.7})
            await session.commit()
            served = (model.pkl_file_id, model.updated_at, model.active_version_id)
            for r2 in (0.8, 0.6):
                await service.register_candidate(
                    model.id,
                    MLModelUpdate(features=["a", "b"], target_variable="y", pkl_file_id=str(uuid.uuid4()), pkl_file=None),
                    _training(await _pipeline_run(session, model.id)),
                    training_metrics={"r2": r2},
                )
                await session.commit()
            model = await service.get_by_id(model.id)
            await session.refresh(model)
            v1, v2, v3 = await _versions(session, model.id)

        assert (model.pkl_file_id, model.updated_at, model.active_version_id) == served
        assert model.training_metrics == {"r2": 0.7}
        assert [v.version_number for v in (v1, v2, v3)] == [1, 2, 3]
        assert [v.stage for v in (v1, v2, v3)] == ["candidate"] * 3
        assert (v2.training_metrics, v3.training_metrics) == ({"r2": 0.8}, {"r2": 0.6})
        assert (v2.source, v2.score_status) == ("training", "scored")
        _assert_row_mirrors(model, v1)

    @pytest.mark.asyncio
    async def test_a_candidate_takes_unchanged_inputs_from_the_model(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(inference_params={"feature_defaults": {"a": 1}}))
            new_file = str(uuid.uuid4())
            run = await _pipeline_run(session, model.id)
            candidate = await service.register_candidate(model.id, MLModelUpdate(pkl_file_id=new_file), _training(run))
            await session.commit()

        assert (str(candidate.pkl_file_id), candidate.features, candidate.target_variable) == (new_file, ["a", "b"], "y")
        assert candidate.inference_params == {"feature_defaults": {"a": 1}}
        # A new file without scores has none: the model's scores belong to its own file.
        assert (candidate.training_metrics, candidate.score_status) == (None, "not_scored")

    @pytest.mark.asyncio
    async def test_a_candidate_that_fails_the_file_check_stores_nothing(self, sessions, no_file_reads, monkeypatch):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            await session.commit()
            monkeypatch.setattr(
                models_module,
                "validate_model_artifact_registration",
                AsyncMock(side_effect=AppException(error_key=ErrorKey.ML_MODEL_ARTIFACT_INVALID)),
            )
            with pytest.raises(AppException):
                await service.register_candidate(
                    model.id, MLModelUpdate(features=["a", "c"], pkl_file_id=str(uuid.uuid4())), _training()
                )
            await session.commit()
            versions = await _versions(session, model.id)
        assert [v.version_number for v in versions] == [1]

    @pytest.mark.asyncio
    async def test_a_candidate_names_its_pipeline_run(self, sessions, no_file_reads):
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            candidate = await service.register_candidate(
                model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(run)
            )
            await session.commit()
            found = await versions.repository.get_for_run(model.id, run.id)
        assert candidate.pipeline_run_id == run.id
        assert found.id == candidate.id


    @pytest.mark.asyncio
    async def test_a_candidate_names_only_a_run_of_its_own_model(self, sessions, no_file_reads):
        # A workflow run's candidate has no run (Promote on the version makes it
        # Active); one naming another model's run is refused, so nothing is stored.
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            other = await service.create(_create(name=f"other {uuid.uuid4().hex[:6]}"))
            others_run = await _pipeline_run(session, other.id)
            await session.commit()
            with pytest.raises(AppException) as excinfo:
                await service.register_candidate(
                    model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(others_run)
                )
            assert excinfo.value.error_key == ErrorKey.ML_PIPELINE_RUN_NOT_PROMOTABLE
            await service.register_candidate(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training())
            await session.commit()
            versions = await _versions(session, model.id)
        assert [(v.version_number, v.stage, v.pipeline_run_id) for v in versions] == [
            (1, "candidate", None), (2, "candidate", None)
        ]
        assert model.active_version_id == versions[0].id


class TestFailedRunCandidates:
    @pytest.mark.asyncio
    async def test_a_failed_runs_candidates_are_retired_but_never_the_active_version(self, sessions, no_file_reads):
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create())
            run, other_run = await _pipeline_run(session, model.id), await _pipeline_run(session, model.id)
            failed = await service.register_candidate(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(run))
            kept = await service.register_candidate(
                model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(other_run)
            )
            # A version of the failed run that is Active (activated before it failed) stays.
            active = await service.register_candidate(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(run))
            await versions.activate(model.id, active.id)
            await session.commit()

            assert await versions.retire_run_candidates(run.id) == 1
            await session.commit()
            for v in (failed, kept, active):
                await session.refresh(v)
            model = await service.get_by_id(model.id)

        assert (failed.stage, kept.stage, active.stage) == ("retired", "candidate", "candidate")
        assert model.active_version_id == active.id

    @pytest.mark.asyncio
    async def test_the_pipeline_task_retires_them_and_a_failure_there_doesnt_block_the_failed_status(
        self, sessions, no_file_reads, monkeypatch
    ):
        from app.tasks import ml_model_pipeline_tasks as tasks

        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            candidate = await service.register_candidate(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(run))
            await session.commit()

            await tasks._retire_failed_run_candidates(session, run.id)
            await session.commit()
            await session.refresh(candidate)
            assert candidate.stage == "retired"

            monkeypatch.setattr(
                MLModelVersionsRepository, "retire_run_candidates", AsyncMock(side_effect=RuntimeError("db hiccup"))
            )
            await tasks._retire_failed_run_candidates(session, run.id)
            run.error_message = "still saved"
            await session.commit()
            await session.refresh(run)
        assert run.error_message == "still saved"


    @pytest.mark.asyncio
    async def test_a_run_whose_worker_was_lost_has_its_candidates_retired(self, sessions, no_file_reads, monkeypatch):
        # A killed worker's run is redelivered (acks_late) and failed as abandoned;
        # the candidate it saved before dying is retired then.
        from app.repositories.ml_model_pipeline import MLModelPipelineRunRepository
        from app.tasks import ml_model_pipeline_tasks as tasks

        monkeypatch.setattr(tasks, "_notify_run_failed", lambda *a, **k: None)
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            run = await _pipeline_run(session, model.id)
            candidate = await service.register_candidate(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())), _training(run))
            await session.commit()

            await tasks._fail_abandoned_run(MLModelPipelineRunRepository(session), session, run.id, "tenant")
            await session.refresh(candidate)
            await session.refresh(run)
        assert candidate.stage == "retired"
        assert str(getattr(run.status, "value", run.status)).lower() == "failed"

    @pytest.mark.asyncio
    async def test_the_pipeline_task_saves_what_the_run_wrote_before_marking_it(self, monkeypatch):
        # Train Model writes its candidate through the task's request-scoped session;
        # it is committed before the run is marked, so a failed run can retire it and
        # a completed run is never promotable before its candidate exists.
        from app.core.utils import db_connection_utils
        from app.tasks import ml_model_pipeline_tasks as tasks

        commit, rollback = AsyncMock(), AsyncMock()
        monkeypatch.setattr(db_connection_utils, "commit_scope_session", commit)
        monkeypatch.setattr(db_connection_utils, "rollback_scope_session", rollback)
        assert await tasks._commit_run_writes(uuid.uuid4()) is True
        commit.assert_awaited_once()
        rollback.assert_not_awaited()

        commit.side_effect = RuntimeError("connection lost")
        # Reported, so the run is marked FAILED instead of COMPLETED without its model.
        assert await tasks._commit_run_writes(uuid.uuid4()) is False
        rollback.assert_awaited_once()

def _promote_service(session):
    from unittest.mock import MagicMock

    from app.repositories.ml_model_pipeline import MLModelPipelineConfigRepository, MLModelPipelineRunRepository
    from app.repositories.workflow import WorkflowRepository
    from app.services.ml_model_pipeline import MLModelPipelineRunService

    models, _ = _services(session)
    manager = MagicMock()
    service = MLModelPipelineRunService(
        run_repository=MLModelPipelineRunRepository(session),
        config_repository=MLModelPipelineConfigRepository(session),
        model_repository=MLModelsRepository(session),
        model_service=models,
        model_manager=manager,
        workflow_repository=WorkflowRepository(session),
    )
    return service, models, manager


async def _trained_run(session, models, model, r2=0.9, inference_params=None):
    """A completed pipeline run that registered a candidate, as Train Model does."""
    run = await _pipeline_run(session, model.id)
    file_id = str(uuid.uuid4())
    candidate = await models.register_candidate(
        model.id,
        MLModelUpdate(features=["a", "b"], target_variable="y", pkl_file_id=file_id, pkl_file=None,
                      **({"inference_params": inference_params} if inference_params is not None else {})),
        _training(run),
        training_metrics={"r2": r2},
    )
    run.execution_output = {"output": {
        "success": True, "pkl_file_id": file_id, "model_file_path": "ml_models/t/m.pkl",
        "feature_columns": ["a", "b"], "target_column": "y", "metrics": {"r2": r2}, "model_type": "linear_regression",
    }}
    await session.flush()
    return run, candidate


class TestPromoteCandidate:
    @pytest.mark.asyncio
    async def test_promote_makes_the_runs_candidate_active_without_a_new_version(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, manager = _promote_service(session)
            model = await models.create(_create(), training_metrics={"r2": 0.7})
            run, candidate = await _trained_run(session, models, model)
            await session.commit()

            result = await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            v1, v2 = await _versions(session, model.id)

        assert result["model_updated"] is True
        assert model.active_version_id == candidate.id == v2.id
        assert v1.stage == "retired"
        _assert_row_mirrors(model, v2)
        assert model.training_metrics == {"r2": 0.9}
        manager.invalidate_model.assert_called_once_with(model.id)

    @pytest.mark.asyncio
    async def test_inference_settings_edited_after_the_run_still_apply(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            # The user sets a default for "a" after the run trained.
            await models.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 5}}))
            await session.commit()

            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            versions = await _versions(session, model.id)

        assert (str(model.pkl_file_id), model.training_metrics) == (str(candidate.pkl_file_id), {"r2": 0.9})
        assert model.inference_params["featureDefaults"] == {"a": 5}
        # v1 upload, v2 candidate, v3 the edit, v4 the edit on top of the promoted candidate
        assert [v.source for v in versions] == ["upload", "training", "edit", "edit"]
        _assert_row_mirrors(model, versions[-1])

    @pytest.mark.asyncio
    async def test_a_run_with_no_feature_list_keeps_settings_edited_after_it(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            del run.execution_output["output"]["feature_columns"]
            sa.orm.attributes.flag_modified(run, "execution_output")
            await models.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 5}}))
            await session.commit()

            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            versions = await _versions(session, model.id)

        assert str(model.pkl_file_id) == str(candidate.pkl_file_id)
        assert model.inference_params == {"featureDefaults": {"a": 5}}
        _assert_row_mirrors(model, versions[-1])

    @pytest.mark.asyncio
    async def test_promote_retires_older_candidates_but_not_newer_ones(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            _, older = await _trained_run(session, models, model, r2=0.8)
            run, promoted = await _trained_run(session, models, model, r2=0.9)
            _, newer = await _trained_run(session, models, model, r2=0.7)
            await session.commit()

            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            for version in (older, promoted, newer):
                await session.refresh(version)
            model = await models.get_by_id(model.id)
            await session.refresh(model)

        assert model.active_version_id == promoted.id
        assert (older.stage, newer.stage) == ("retired", "candidate")

    @pytest.mark.asyncio
    async def test_promote_finds_the_runs_version_that_holds_its_file(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            run, first = await _trained_run(session, models, model)
            # A second Train Model node for the same model in the same run.
            await models.register_candidate(
                model.id,
                MLModelUpdate(features=["a", "b"], target_variable="y", pkl_file_id=str(uuid.uuid4()), pkl_file=None),
                _training(run),
                training_metrics={"r2": 0.5},
            )
            await session.commit()

            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            versions = await _versions(session, model.id)

        # The version with the run's reported file goes Active; no extra version is recorded.
        assert model.active_version_id == first.id
        assert len(versions) == 3


class TestCandidateLimit:
    @pytest.mark.asyncio
    async def test_only_the_newest_candidates_stay_open(self, sessions, no_file_reads, monkeypatch):
        monkeypatch.setattr(versions_module, "OPEN_CANDIDATE_LIMIT", 2)
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            candidates = []
            for _ in range(3):
                candidates.append(await service.register_candidate(
                    model.id,
                    MLModelUpdate(pkl_file_id=str(uuid.uuid4())),
                    _training(await _pipeline_run(session, model.id)),
                ))
            await session.commit()
            model = await service.get_by_id(model.id)
            await session.refresh(model)
            v1, v2, v3, v4 = await _versions(session, model.id)

        # The Active v1 is never retired; of the candidates, v3 and v4 stay open.
        assert model.active_version_id == v1.id
        assert [v.stage for v in (v1, v2, v3, v4)] == ["candidate", "retired", "candidate", "candidate"]


async def _promotions(session, model_id, actions=("promote", "roll_back", "automatic")):
    """The model's history entries, oldest first. By default only Promote, Roll
    back and automatic ones, leaving out saves that made their version Active."""
    from app.db.models.ml_model import MLModelPromotion

    query = sa.select(MLModelPromotion).where(MLModelPromotion.model_id == model_id)
    if actions:
        query = query.where(MLModelPromotion.action.in_(actions))
    result = await session.execute(query.order_by(MLModelPromotion.created_at, MLModelPromotion.id))
    return list(result.scalars().all())


class _AsUser:
    """Act as a made-up user, as a request would."""

    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        from app.auth.utils import socket_user_id

        self.token = socket_user_id.set(self.user_id)
        return self.user_id

    def __exit__(self, *exc):
        from app.auth.utils import socket_user_id

        socket_user_id.reset(self.token)


class TestPromotions:
    """Every change of the Active version by Promote or Roll back is recorded: who, when, from, to, why."""

    @pytest.mark.asyncio
    async def test_promoting_a_candidate_records_who_from_to_and_why(self, sessions, no_file_reads):
        user = uuid.uuid4()
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            await session.commit()
            v1_id = model.active_version_id

            with _AsUser(user):
                entry = await versions.promote(model.id, candidate.id, reason="  better on November  ")
                await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            v1, v2 = await _versions(session, model.id)
            (stored,) = await _promotions(session, model.id)

        assert model.active_version_id == v2.id and v1.stage == "retired"
        _assert_row_mirrors(model, v2)
        assert stored.id == entry.id
        assert (stored.from_version_id, stored.to_version_id) == (v1_id, candidate.id)
        # Promote on the version names the run that trained it, as Promote on the run does.
        assert (stored.action, stored.reason, stored.pipeline_run_id) == ("promote", "better on November", run.id)
        assert stored.created_by == user and stored.created_at is not None

    @pytest.mark.asyncio
    async def test_going_back_to_a_retired_version_is_a_roll_back(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            v1_id = model.active_version_id
            await versions.promote(model.id, candidate.id)
            await session.commit()

            await versions.promote(model.id, v1_id, reason="")
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            v1, v2 = await _versions(session, model.id)
            first, second = await _promotions(session, model.id)

        assert model.active_version_id == v1_id and v2.stage == "retired"
        _assert_row_mirrors(model, v1)
        assert (first.action, second.action) == ("promote", "roll_back")
        assert (second.from_version_id, second.to_version_id, second.reason) == (candidate.id, v1_id, None)

    @pytest.mark.asyncio
    async def test_the_active_version_cant_be_promoted_again(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            await session.commit()
            model_id = model.id

            with pytest.raises(AppException) as exc_info:
                await versions.promote(model_id, model.active_version_id)
            await session.rollback()

            assert exc_info.value.error_key is ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE
            assert exc_info.value.status_code == 409
            assert await _promotions(session, model_id) == []

    @pytest.mark.asyncio
    async def test_an_automatic_promotion_is_marked_and_has_no_user(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            await versions.promote(model.id, candidate.id, pipeline_run_id=run.id, automatic=True)
            await session.commit()
            (entry,) = await _promotions(session, model.id)

        assert (entry.action, entry.pipeline_run_id, entry.created_by) == ("automatic", run.id, None)

    @pytest.mark.asyncio
    async def test_an_entry_cant_be_changed_or_deleted(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            entry = await versions.promote(model.id, candidate.id, reason="first")
            await session.commit()
            model_id = model.id

            entry.reason = "rewritten"
            with pytest.raises(ValueError):
                await session.flush()
            await session.rollback()

            await session.delete(entry)
            with pytest.raises(ValueError):
                await session.flush()
            await session.rollback()
            session.expunge_all()
            (stored,) = await _promotions(session, model_id)

        assert stored.reason == "first"

    @pytest.mark.asyncio
    async def test_promote_on_a_run_records_the_run_and_a_second_press_records_nothing(
        self, sessions, no_file_reads
    ):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        user = uuid.uuid4()
        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            await session.commit()
            v1_id = model.active_version_id

            with _AsUser(user):
                await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
                await session.commit()
                await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
                await session.commit()
            (entry,) = await _promotions(session, model.id)

        assert (entry.from_version_id, entry.to_version_id) == (v1_id, candidate.id)
        assert (entry.action, entry.pipeline_run_id, entry.created_by) == ("promote", run.id, user)

    @pytest.mark.asyncio
    async def test_promoting_an_older_run_again_is_a_roll_back(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            older, first = await _trained_run(session, models, model, r2=0.8)
            newer, second = await _trained_run(session, models, model, r2=0.9)
            await session.commit()

            for run in (older, newer, older):
                await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
                await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            entries = await _promotions(session, model.id)

        assert model.active_version_id == first.id
        assert [(e.action, e.to_version_id) for e in entries] == [
            ("promote", first.id), ("promote", second.id), ("roll_back", first.id)
        ]


class TestPromoteRules:
    """Each button does only what it says, and asks before inputs change."""

    @pytest.mark.asyncio
    async def test_promote_refuses_a_retired_version_and_roll_back_a_candidate(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            v1_id = model.active_version_id
            await session.commit()
            model_id, candidate_id = model.id, candidate.id

            with pytest.raises(AppException) as as_roll_back:
                await versions.promote(model_id, candidate_id, expect="roll_back")
            await session.rollback()
            await versions.promote(model_id, candidate_id, expect="promote")
            await session.commit()
            with pytest.raises(AppException) as as_promote:
                await versions.promote(model_id, v1_id, expect="promote")
            await session.rollback()
            entries = await _promotions(session, model_id)

        assert as_roll_back.value.error_key is ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE
        assert as_roll_back.value.error_detail == "v2 has not been Active. Promote it instead."
        assert as_promote.value.error_detail == "v1 was retired. Roll back to it instead."
        assert [e.action for e in entries] == ["promote"]

    @pytest.mark.asyncio
    async def test_a_version_from_a_run_that_did_not_complete_cant_go_active(self, sessions, no_file_reads):
        from app.db.models.ml_model_pipeline import PipelineRunStatus

        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            run.status = PipelineRunStatus.FAILED
            await versions.retire_run_candidates(run.id)
            await session.commit()
            model_id, v1_id = model.id, model.active_version_id

            with pytest.raises(AppException) as exc_info:
                await versions.promote(model_id, candidate.id)
            await session.rollback()
            model = await models.get_by_id(model_id)

        assert exc_info.value.error_key is ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE
        assert "did not complete" in exc_info.value.error_detail
        assert model.active_version_id == v1_id

    @pytest.mark.asyncio
    async def test_different_inputs_need_confirming(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            candidate = await models.register_candidate(
                model.id,
                MLModelUpdate(features=["a", "c"], target_variable="z", pkl_file_id=str(uuid.uuid4()), pkl_file=None),
                _training(),
            )
            await session.commit()
            model_id, v1_id, candidate_id = model.id, model.active_version_id, candidate.id

            with pytest.raises(AppException) as exc_info:
                await versions.promote(model_id, candidate_id, confirm=False)
            await session.rollback()
            model = await models.get_by_id(model_id)
            unchanged = model.active_version_id

            entry = await versions.promote(model_id, candidate_id, confirm=True)
            await session.commit()

        assert exc_info.value.error_key is ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER
        assert exc_info.value.status_code == 409
        assert exc_info.value.error_detail == "v2 adds c; drops b; predicts z instead of y."
        assert unchanged == v1_id
        assert (entry.action, entry.to_version_id) == ("promote", candidate_id)

    @pytest.mark.asyncio
    async def test_same_inputs_in_another_order_need_no_confirming(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            candidate = await models.register_candidate(
                model.id,
                MLModelUpdate(features=["b", "a"], target_variable="y", pkl_file_id=str(uuid.uuid4()), pkl_file=None),
                _training(),
            )
            entry = await versions.promote(model.id, candidate.id, confirm=False)
            await session.commit()

        assert entry.to_version_id == candidate.id


def test_the_injector_can_build_the_versions_and_models_services():
    # The app builds these through the injector, not by hand as the tests above do.
    from injector import get_bindings

    assert get_bindings(MLModelVersionsService.__init__) == {"repository": MLModelVersionsRepository}
    assert get_bindings(MLModelsService.__init__).get("versions") is MLModelVersionsService


class TestHistoryOfEverySave:
    """Every change of the Active version is in the history, not only Promote and Roll back."""

    @pytest.mark.asyncio
    async def test_creating_and_editing_record_what_made_their_version_active(self, sessions, no_file_reads):
        user = uuid.uuid4()
        async with sessions() as session:
            models, _ = _services(session)
            with _AsUser(user):
                model = await models.create(_create())
                await models.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 1}}))
                await models.update(model.id, MLModelUpdate(description="renamed only"))
                await session.commit()
            v1, v2 = await _versions(session, model.id)
            entries = await _promotions(session, model.id, actions=None)

        assert [(e.action, e.from_version_number, e.to_version_number) for e in entries] == [
            ("upload", None, 1), ("edit", 1, 2)
        ]
        assert [(e.from_version_id, e.to_version_id) for e in entries] == [(None, v1.id), (v1.id, v2.id)]
        assert {e.created_by for e in entries} == {user}

    @pytest.mark.asyncio
    async def test_a_run_from_before_candidates_is_recorded_once_as_a_promotion(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            run = await _pipeline_run(session, model.id)
            run.execution_output = {"output": {"pkl_file_id": str(uuid.uuid4()), "feature_columns": ["a", "b"]}}
            await session.commit()

            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            entries = await _promotions(session, model.id, actions=None)

        assert [(e.action, e.to_version_number, e.pipeline_run_id) for e in entries] == [
            ("upload", 1, None), ("promote", 2, run.id)
        ]

    @pytest.mark.asyncio
    async def test_sql_that_bypasses_the_app_cant_change_or_delete_an_entry(self, sessions, no_file_reads):
        from app.db.models.ml_model import MLModelPromotion

        async with sessions() as session:
            models, _ = _services(session)
            model = await models.create(_create())
            await session.commit()
            model_id = model.id
            for statement in (
                sa.update(MLModelPromotion).where(MLModelPromotion.model_id == model_id).values(reason="rewritten"),
                sa.delete(MLModelPromotion).where(MLModelPromotion.model_id == model_id),
            ):
                with pytest.raises(sa.exc.DBAPIError, match="can't be changed or deleted"):
                    await session.execute(statement)
                await session.rollback()
            (entry,) = await _promotions(session, model_id, actions=None)

        assert entry.reason is None


class TestPromoteCarriesSettings:
    @pytest.mark.asyncio
    async def test_settings_edited_after_training_still_apply_and_a_roll_back_restores_exactly(
        self, sessions, no_file_reads
    ):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create(inference_params={"featureDefaults": {"a": 1}}))
            run, candidate = await _trained_run(
                session, models, model, inference_params={"featureDefaults": {"a": 1}}
            )
            v1_id = model.active_version_id
            # Edited after v2 trained: v3 is the edit, Active.
            await models.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 5}}))
            await session.commit()

            await versions.promote(model.id, candidate.id)
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            promoted = (model.pkl_file_id, model.inference_params, model.training_metrics)
            await versions.promote(model.id, v1_id)
            await session.commit()
            await session.refresh(model)
            rolled_back = model.inference_params
            entries = await _promotions(session, model.id, actions=None)

        # v4 is the edit carried over onto v2's file and scores.
        assert promoted == (candidate.pkl_file_id, {"featureDefaults": {"a": 5}}, {"r2": 0.9})
        assert [(e.action, e.to_version_number) for e in entries] == [
            ("upload", 1), ("edit", 3), ("promote", 2), ("edit", 4), ("roll_back", 1)
        ]
        assert rolled_back == {"featureDefaults": {"a": 1}}

    @pytest.mark.asyncio
    async def test_another_model_type_needs_confirming(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            candidate = await models.register_candidate(
                model.id,
                MLModelUpdate(model_type="ridge_regression", features=["a", "b"], target_variable="y",
                              pkl_file_id=str(uuid.uuid4()), pkl_file=None),
                _training(),
            )
            await session.commit()
            model_id, candidate_id = model.id, candidate.id
            with pytest.raises(AppException) as exc_info:
                await versions.promote(model_id, candidate_id, confirm=False)
            await session.rollback()

        assert exc_info.value.error_key is ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER
        assert exc_info.value.error_detail == "v2 is a ridge_regression model instead of linear_regression."


class TestRunPromoteChecksInputs:
    """Promote on a pipeline run asks first when the run's inputs differ, like a version's Promote."""

    async def _run_with_new_inputs(self, session, models, model):
        run = await _pipeline_run(session, model.id)
        file_id = str(uuid.uuid4())
        candidate = await models.register_candidate(
            model.id,
            MLModelUpdate(features=["a", "c"], target_variable="y", pkl_file_id=file_id, pkl_file=None),
            _training(run),
            training_metrics={"r2": 0.9},
        )
        run.execution_output = {"output": {
            "success": True, "pkl_file_id": file_id, "model_file_path": "ml_models/t/m.pkl",
            "feature_columns": ["a", "c"], "target_column": "y", "metrics": {"r2": 0.9},
            "model_type": "linear_regression",
        }}
        await session.flush()
        return run, candidate

    @pytest.mark.asyncio
    async def test_a_run_with_new_inputs_is_refused_until_confirmed(self, sessions, no_file_reads):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            run, candidate = await self._run_with_new_inputs(session, models, model)
            await session.commit()
            model_id, run_id, candidate_id = model.id, run.id, candidate.id
            active_before = model.active_version_id

            with pytest.raises(AppException) as exc_info:
                await service.promote_run(model_id, run_id, MLModelPipelineRunPromote())
            await session.rollback()
            model = await models.get_by_id(model_id)
            await session.refresh(model)
            refused_active = model.active_version_id

            await service.promote_run(model_id, run_id, MLModelPipelineRunPromote(confirm=True))
            await session.commit()
            await session.refresh(model)
            confirmed_active = model.active_version_id

        assert exc_info.value.error_key is ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER
        assert exc_info.value.status_code == 409
        assert refused_active == active_before
        assert confirmed_active == candidate_id

    @pytest.mark.asyncio
    async def test_promote_refuses_different_inputs_unless_the_caller_confirms(self, sessions, no_file_reads):
        async with sessions() as session:
            _, models, _ = _promote_service(session)
            model = await models.create(_create())
            _, candidate = await self._run_with_new_inputs(session, models, model)
            await session.commit()

            # No default lets a caller skip the check: GEN-86's gate must decide.
            with pytest.raises(AppException) as exc_info:
                await models.versions.promote(model.id, candidate.id)
            await session.rollback()

        assert exc_info.value.error_key is ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER


class TestPromoteReviewFixes:
    """GEN-85 review: Promote pressed again, candidates retired without going live, and the run an entry names."""

    @pytest.mark.asyncio
    async def test_promoting_a_run_again_after_its_settings_were_carried_over_records_nothing(
        self, sessions, no_file_reads
    ):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create(inference_params={"featureDefaults": {"a": 1}}))
            run, candidate = await _trained_run(
                session, models, model, inference_params={"featureDefaults": {"a": 1}}
            )
            # Edited after the run trained, so Promote adds an edit on top of its version.
            await models.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 5}}))
            await session.commit()

            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            model = await models.get_by_id(model.id)
            await session.refresh(model)
            active_after_first = model.active_version_id
            await service.promote_run(model.id, run.id, MLModelPipelineRunPromote())
            await session.commit()
            await session.refresh(model)
            entries = await _promotions(session, model.id, actions=None)

        assert active_after_first != candidate.id  # the edit on top of the run's version
        assert model.active_version_id == active_after_first
        assert [(e.action, e.to_version_number) for e in entries] == [
            ("upload", 1), ("edit", 3), ("promote", 2), ("edit", 4)
        ]

    @pytest.mark.asyncio
    async def test_a_candidate_retired_without_going_live_is_promoted_not_rolled_back(
        self, sessions, no_file_reads
    ):
        from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote

        async with sessions() as session:
            service, models, _ = _promote_service(session)
            model = await models.create(_create())
            older, first = await _trained_run(session, models, model, r2=0.8)
            newer, second = await _trained_run(session, models, model, r2=0.9)
            await session.commit()
            # Promoting the newer run retires the older candidate, which never went live.
            await service.promote_run(model.id, newer.id, MLModelPipelineRunPromote())
            await session.commit()
            await session.refresh(first)
            stage_before = first.stage
            model_id, first_id = model.id, first.id

            with pytest.raises(AppException) as as_roll_back:
                await models.versions.promote(model_id, first_id, expect="roll_back")
            await session.rollback()
            await models.versions.promote(model_id, first_id, expect="promote")
            await session.commit()
            entries = await _promotions(session, model_id)

        assert stage_before == "retired"
        assert as_roll_back.value.error_detail == "v2 has not been Active. Promote it instead."
        assert [(e.action, e.to_version_id) for e in entries] == [
            ("promote", second.id), ("promote", first_id)
        ]

    @pytest.mark.asyncio
    async def test_a_version_that_was_active_is_still_rolled_back_to(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            v1_id = model.active_version_id
            await session.commit()
            await versions.promote(model.id, candidate.id)
            await session.commit()
            v1 = await versions.get_version(model.id, v1_id)
            was_active = await versions.has_been_active(v1)
            await versions.promote(model.id, v1_id, expect="roll_back")
            await session.commit()
            entries = await _promotions(session, model.id)

        assert was_active is True
        assert [e.action for e in entries] == ["promote", "roll_back"]

    @pytest.mark.asyncio
    async def test_promote_on_a_version_names_its_pipeline_run(self, sessions, no_file_reads):
        async with sessions() as session:
            models, versions = _services(session)
            model = await models.create(_create())
            run, candidate = await _trained_run(session, models, model)
            await session.commit()

            entry = await versions.promote(model.id, candidate.id, expect="promote")
            await session.commit()

        assert entry.pipeline_run_id == run.id


def _stored_file(file_id):
    from types import SimpleNamespace

    return SimpleNamespace(id=uuid.UUID(str(file_id)), storage_provider="s3", storage_path=None, path=None)


class TestLiveUploadStoredAt:
    @pytest.mark.asyncio
    async def test_a_live_local_records_stored_file_counts_until_it_is_deleted(self, sessions):
        from app.db.models.file import FileModel

        async with sessions() as session:
            record = FileModel(name="u.pkl", path="ml_models/9f3c.pkl", storage_provider="local", storage_path="/data/")
            session.add(record)
            await session.flush()
            repository = MLModelsRepository(session)

            assert await repository.is_live_upload_stored_at("/data/ml_models/9f3c.pkl")
            assert await repository.is_live_upload_stored_at("/data/./ml_models/9f3c.pkl")  # another spelling
            assert not await repository.is_live_upload_stored_at("/data/ml_models/x9f3c.pkl")  # same ending, other file
            assert not await repository.is_live_upload_stored_at("/data/ml_models/other.pkl")
            record.is_deleted = 1
            await session.flush()
            assert not await repository.is_live_upload_stored_at("/data/ml_models/9f3c.pkl")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("storage_path", ["", "ml_models"])
    async def test_a_record_without_an_absolute_folder_matches_by_its_own_path(self, sessions, storage_path):
        from app.db.models.file import FileModel

        async with sessions() as session:
            session.add(FileModel(name="u.pkl", path="ml_models/abc.pkl", storage_provider="local", storage_path=storage_path))
            await session.flush()
            repository = MLModelsRepository(session)

            assert await repository.is_live_upload_stored_at("/srv/datavolume/ml_models/abc.pkl")
            assert not await repository.is_live_upload_stored_at("/srv/datavolume/other/xabc.pkl")

    @pytest.mark.asyncio
    async def test_a_path_through_a_symlink_matches_the_records_stored_file(self, sessions, tmp_path):
        from app.db.models.file import FileModel

        real = tmp_path / "real"
        (real / "ml_models").mkdir(parents=True)
        (real / "ml_models" / "9f3c.pkl").write_text("x")
        link = tmp_path / "link"
        link.symlink_to(real)
        async with sessions() as session:
            session.add(FileModel(name="u.pkl", path="ml_models/9f3c.pkl", storage_provider="local", storage_path=str(link)))
            await session.flush()
            repository = MLModelsRepository(session)

            assert await repository.is_live_upload_stored_at(str(real / "ml_models" / "9f3c.pkl"))


class TestFileInUse:
    """File Manager refuses to delete a file a live model or version uses."""

    @pytest.mark.asyncio
    async def test_a_file_a_retired_version_uses_is_refused_naming_the_version(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(name="keep"))
            file_a = model.pkl_file_id
            await service.update(model.id, MLModelUpdate(pkl_file_id=str(uuid.uuid4())))  # v1 retired with A
            with pytest.raises(AppException) as refused:
                await service.ensure_file_not_used(_stored_file(file_a))

        assert refused.value.status_code == 409
        assert refused.value.error_key == ErrorKey.FILE_IN_USE_BY_ML_MODEL
        assert refused.value.error_variables == ["keep v1"]

    @pytest.mark.asyncio
    async def test_a_file_a_live_model_uses_is_refused(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(name="live"))
            with pytest.raises(AppException) as refused:
                await service.ensure_file_not_used(_stored_file(model.pkl_file_id))

        assert refused.value.status_code == 409
        assert "live v1" in refused.value.error_variables[0]

    @pytest.mark.asyncio
    async def test_a_file_only_a_deleted_model_used_can_be_deleted(self, sessions, no_file_reads, monkeypatch):
        from app.dependencies import injector as injector_module

        monkeypatch.setattr(injector_module.injector, "get", lambda cls: AsyncMock())
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create(name="gone"))
            await service.delete(model.id)
            await service.ensure_file_not_used(_stored_file(model.pkl_file_id))

    @pytest.mark.asyncio
    async def test_a_file_no_model_uses_can_be_deleted(self, sessions, no_file_reads):
        async with sessions() as session:
            service, _ = _services(session)
            await service.create(_create(name="other"))
            await service.ensure_file_not_used(_stored_file(uuid.uuid4()))


class TestEvaluations:
    """How each model's live version is doing, for the Evaluations page (GEN-101)."""

    OLD = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    LATER = datetime(2026, 9, 1, 12, tzinfo=timezone.utc)

    @staticmethod
    async def _model(session, *versions, active=None):
        model = MLModel(
            name=f"synthetic {uuid.uuid4().hex[:8]}", description="", model_type="linear_regression",
            features=["a"], target_variable="y",
        )
        session.add(model)
        await session.flush()
        for number, fields in enumerate(versions, start=1):
            version = MLModelVersion(**{
                "model_id": model.id, "version_number": number, "stage": "candidate", "features": ["a"],
                "model_type": "linear_regression", "target_variable": "y", "score_status": "not_scored",
                "source": "training", "file_sha256": str(number) * 64, **fields,
            })
            session.add(version)
            await session.flush()
            if number == active:
                model.active_version_id = version.id
        await session.commit()
        return model

    @staticmethod
    async def _run(session, model, status, at, output=None):
        workflow = WorkflowModel(name="synthetic", version="1", nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        config = MLModelPipelineConfig(model_id=model.id, workflow_id=workflow.id)
        session.add(config)
        await session.flush()
        run = MLModelPipelineRun(
            model_id=model.id, pipeline_config_id=config.id, workflow_id=workflow.id, status=status,
            created_at=at, completed_at=at, execution_output=output,
        )
        session.add(run)
        await session.commit()
        return run

    @staticmethod
    async def _evaluation(session, model):
        found = {e["model_id"]: e for e in await _services(session)[1].evaluations()}
        return MLModelEvaluationRead(**found[model.id])

    @pytest.mark.asyncio
    async def test_the_live_version_its_scores_and_the_others_that_could_go_live(self, sessions):
        async with sessions() as session:
            model = await self._model(
                session,
                {"stage": "retired", "training_metrics": {"rmse": 2.0}},
                {"training_metrics": {"rmse": 1.0}, "created_at": self.OLD},
                {"stage": "retired"},
                {"target_variable": "z"},
                active=2,
            )
            result = await self._evaluation(session, model)
        assert (result.live_version_number, result.training_metrics) == (2, {"rmse": 1.0})
        assert result.trained_at == result.file_added_at == self.OLD
        assert [(o.version_number, o.is_candidate, o.same_target, o.training_metrics) for o in result.other_versions] == [
            (4, True, False, None), (1, False, True, {"rmse": 2.0}),
        ]

    @pytest.mark.asyncio
    async def test_the_last_training_counts_versions_that_are_not_offered(self, sessions):
        """An edit gets a higher number without a training; a retired version without scores was still trained."""
        later = self.OLD + timedelta(days=30)
        async with sessions() as session:
            model = await self._model(
                session,
                {"created_at": self.OLD},
                {"stage": "retired", "created_at": later},
                {"source": "edit", "created_at": later + timedelta(days=30)},
                active=1,
            )
            result = await self._evaluation(session, model)
        assert (result.trained_at, result.last_trained_at) == (self.OLD, later)

    @pytest.mark.asyncio
    async def test_a_model_without_versions_is_listed_and_a_deleted_one_is_not(self, sessions):
        async with sessions() as session:
            empty, deleted = await self._model(session), await self._model(session)
            deleted.is_deleted = 1
            await session.commit()
            result = await self._evaluation(session, empty)
            listed = {e["model_id"] for e in await _services(session)[1].evaluations()}
        assert (result.live_version_number, result.training_metrics, result.other_versions) == (None, None, [])
        assert deleted.id not in listed

    @pytest.mark.asyncio
    async def test_an_edit_keeps_the_training_date_only_of_the_same_file(self, sessions):
        trained = {"stage": "retired", "recipe": {"trained_at": self.OLD.isoformat()}, "created_at": self.LATER}
        async with sessions() as session:
            same = await self._model(
                session, trained, {"source": "edit", "file_sha256": "1" * 64, "created_at": self.LATER}, active=2
            )
            other = await self._model(session, trained, {"source": "edit", "created_at": self.LATER}, active=2)
            assert (await self._evaluation(session, same)).trained_at == self.OLD
            result = await self._evaluation(session, other)
        assert (result.trained_at, result.file_added_at) == (None, self.LATER)

    @pytest.mark.asyncio
    async def test_a_migrated_version_has_no_dates(self, sessions):
        async with sessions() as session:
            model = await self._model(session, {"source": "migration", "created_at": self.OLD}, active=1)
            result = await self._evaluation(session, model)
        assert (result.trained_at, result.file_added_at, result.file_known_since) == (None, None, self.OLD)

    @pytest.mark.asyncio
    async def test_editing_a_migrated_version_adds_no_file(self, sessions):
        """The migration records no checksum, so the upload says it's the same file."""
        file_id = str(uuid.uuid4())
        async with sessions() as session:
            model = await self._model(
                session,
                {"source": "migration", "file_sha256": None, "pkl_file_id": file_id, "created_at": self.OLD},
                {"source": "edit", "pkl_file_id": file_id, "created_at": self.LATER},
                active=2,
            )
            result = await self._evaluation(session, model)
        assert (result.trained_at, result.file_added_at, result.file_known_since) == (None, None, self.OLD)

    @pytest.mark.asyncio
    async def test_a_migrated_version_takes_the_scores_of_the_run_that_made_its_file(self, sessions):
        file_id = str(uuid.uuid4())
        async with sessions() as session:
            model = await self._model(
                session, {"source": "migration", "pkl_file_id": file_id, "training_metrics": None}, active=1
            )
            await self._run(
                session, model, "completed", self.OLD, {"output": {"metrics": {"rmse": 2.0}, "pkl_file_id": file_id}}
            )
            await self._run(
                session, model, "completed", self.LATER, {"output": {"metrics": {"rmse": 9.0}, "pkl_file_id": "x"}}
            )
            result = await self._evaluation(session, model)
        assert result.training_metrics == {"rmse": 2.0}
        assert result.trained_at == result.file_known_since == self.OLD
        assert result.last_unversioned_training_at == self.LATER

    @pytest.mark.asyncio
    async def test_a_run_from_before_versions_is_a_training_even_after_a_failed_one(self, sessions):
        def trained_by(node_type):
            node = {"type": node_type, "status": "success", "output": {"success": True, "model_file_path": "a.pkl"}}
            return {"output": "done", "state": {"nodeExecutionStatus": {"n1": node}}}

        for stored in (
            {"output": {"pkl_file_id": "a"}},
            {"output": {"model_file_path": "ml_models/a.pkl", "pkl_file_id": None}},
            trained_by("trainModelNode"),
        ):
            async with sessions() as session:
                model = await self._model(session)
                await self._run(session, model, "completed", self.OLD, stored)
                await self._run(session, model, "completed", self.OLD + timedelta(days=1), trained_by("otherNode"))
                await self._run(session, model, "failed", self.LATER, stored)
                result = await self._evaluation(session, model)
            assert (result.last_run_status, result.last_unversioned_training_at) == ("failed", self.OLD)

    @pytest.mark.asyncio
    async def test_a_run_with_a_version_or_without_a_file_is_not_an_unversioned_training(self, sessions):
        async with sessions() as session:
            model = await self._model(session)
            run = await self._run(session, model, "completed", self.OLD, {"output": {"pkl_file_id": "a"}})
            session.add(MLModelVersion(
                model_id=model.id, version_number=1, stage="candidate", features=["a"], target_variable="y",
                model_type="linear_regression", score_status="not_scored", source="training",
                pipeline_run_id=run.id, pkl_file_id="a",
            ))
            await self._run(session, model, "completed", self.LATER, {"output": {"message": "no model"}})
            await self._run(session, model, "completed", self.LATER)
            result = await self._evaluation(session, model)
        assert (result.last_trained_at, result.last_unversioned_training_at) == (self.OLD, None)

    @pytest.mark.asyncio
    async def test_a_runs_scores_belong_only_to_the_file_they_describe(self, sessions):
        """A run with two Train Model nodes makes two versions; its output describes one."""
        async with sessions() as session:
            model = await self._model(session)
            run = await self._run(
                session, model, "completed", self.OLD, {"output": {"metrics": {"rmse": 3.0}, "pkl_file_id": "b"}}
            )
            version = MLModelVersion(
                model_id=model.id, version_number=1, stage="candidate", features=["a"], target_variable="y",
                model_type="linear_regression", score_status="not_scored", source="training",
                pipeline_run_id=run.id, pkl_file_id="a", training_metrics=None,
            )
            session.add(version)
            await session.flush()
            model.active_version_id = version.id
            await session.commit()
            assert (await self._evaluation(session, model)).training_metrics is None
            # Null: the described file failed to register, so it isn't this version either.
            run.execution_output = {"output": {"metrics": {"rmse": 3.0}, "pkl_file_id": None}}
            await session.commit()
            assert (await self._evaluation(session, model)).training_metrics is None

    @pytest.mark.asyncio
    async def test_a_promoted_old_run_gives_its_own_date_and_scores(self, sessions):
        async with sessions() as session:
            model = await self._model(session)
            run = await self._run(
                session, model, "completed", self.OLD,
                {"output": {"metrics": {"rmse": 2.0}, "baseline": {"rmse": 4.0}}},
            )
            version = MLModelVersion(
                model_id=model.id, version_number=1, stage="candidate", features=["a"], target_variable="y",
                model_type="linear_regression", score_status="not_scored", source="training",
                pipeline_run_id=run.id, created_at=self.LATER, training_metrics=None,
            )
            session.add(version)
            await session.flush()
            model.active_version_id = version.id
            await session.commit()
            # A later run that isn't the live version's never lends its scores.
            await self._run(session, model, "completed", self.LATER, {"output": {"metrics": {"rmse": 9.0}}})
            result = await self._evaluation(session, model)
        assert result.trained_at == self.OLD
        assert result.training_metrics == {"rmse": 2.0, "baseline": {"rmse": 4.0}}

    @pytest.mark.asyncio
    async def test_a_failed_runs_version_cannot_go_live(self, sessions):
        async with sessions() as session:
            model = await self._model(session, {"training_metrics": {"rmse": 1.0}}, active=1)
            run = await self._run(session, model, "failed", self.OLD)
            session.add(MLModelVersion(
                model_id=model.id, version_number=2, stage="retired", features=["a"], target_variable="y",
                model_type="linear_regression", score_status="scored", source="training", pipeline_run_id=run.id,
                training_metrics={"rmse": 0.5, "baseline": {"rmse": 4.0}},
            ))
            await session.commit()
            assert (await self._evaluation(session, model)).other_versions == []

    @pytest.mark.asyncio
    async def test_the_last_run_is_the_newest_that_finished(self, sessions):
        async with sessions() as session:
            model = await self._model(session, {}, active=1)
            await self._run(session, model, "completed", self.OLD)
            await self._run(session, model, "failed", self.LATER)
            await self._run(session, model, "running", self.LATER + timedelta(days=1))
            result = await self._evaluation(session, model)
        assert (result.last_run_status, result.last_run_ended_at) == ("failed", self.LATER)

    @pytest.mark.asyncio
    async def test_what_the_models_list_shows_for_a_live_version_with_a_newer_candidate(self, sessions):
        scores = {"rmse": 1.0, "baseline": {"rmse": 2.0, "method": "average"}}
        async with sessions() as session:
            model = await self._model(
                session,
                {"created_at": self.OLD, "training_metrics": scores},
                {"created_at": self.LATER},
                active=1,
            )
            await self._run(session, model, "failed", self.LATER)
            result = await self._evaluation(session, model)
        assert (result.live_version_number, result.training_metrics) == (1, scores)
        assert (result.trained_at, result.last_trained_at) == (self.OLD, self.LATER)
        assert (result.last_run_status, result.last_run_ended_at) == ("failed", self.LATER)

    @pytest.mark.asyncio
    async def test_a_retired_upload_still_counts_as_a_version(self, sessions):
        async with sessions() as session:
            result = await self._evaluation(
                session, await self._model(session, {"source": "upload", "stage": "retired"})
            )
        assert (result.has_versions, result.other_versions, result.last_trained_at) == (True, [], None)

    @pytest.mark.asyncio
    async def test_a_model_without_versions_or_runs_is_listed_with_nothing_yet(self, sessions):
        async with sessions() as session:
            result = await self._evaluation(session, await self._model(session))
        assert (result.live_version_number, result.training_metrics, result.has_versions) == (None, None, False)
        assert (result.last_trained_at, result.last_run_status, result.last_run_ended_at) == (None, None, None)


class TestTrueIsNotOne:
    @pytest.mark.asyncio
    async def test_a_default_changed_from_1_to_true_is_saved_and_served(self, sessions, no_file_reads):
        one, true = {"feature_defaults": {"a": 1}}, {"feature_defaults": {"a": True}}
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(inference_params=one))
            await session.commit()
            await service.update(model.id, MLModelUpdate(inference_params=true))
            await session.commit()
            model = await service.get_by_id(model.id)
            await session.refresh(model)
            v1, v2 = await _versions(session, model.id)
            assert model.inference_params["feature_defaults"]["a"] is True
            assert v2.inference_params["feature_defaults"]["a"] is True

            # Going back and forth between the versions changes it too.
            for version, expected in ((v1, 1), (v2, True)):
                await versions.promote(model.id, version.id)
                await session.commit()
                await session.refresh(model)
                assert model.active_version_id == version.id
                served = model.inference_params["feature_defaults"]["a"]
                assert served == expected and type(served) is type(expected)
