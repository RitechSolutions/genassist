"""A model keeps a new version for every change to its file or inputs.

Runs MLModelsService and MLModelVersionsService against a throwaway Postgres
database with the real schema. Skips when no Postgres is reachable. The model
file check is switched off; synthetic models only.
"""

import asyncio
import hashlib
import os
import uuid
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
from app.db.models.workflow import WorkflowModel
from app.repositories.ml_model_versions import MLModelVersionsRepository
from app.repositories.ml_models import MLModelsRepository
from app.schemas.ml_model import ML_MODELS_DIR, MLModelCreate, MLModelUpdate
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
        assert str(first_file) not in deleted  # still the other model's file
        assert shared.pkl_file_id == first_file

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
