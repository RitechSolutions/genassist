"""Which version goes Active when Train Model retrains a model.

Runs TrainModelNode._register_trained_model against the real MLModelsService and
MLModelVersionsService on a throwaway Postgres (skipped when none is reachable).
Only the file upload and the ML redesign switch are stubbed. Synthetic models only.

Each test trains a new model first (it goes Active), then retrains it with a new
file and a different score on one path:
  - a workflow run that finds the model by name,
  - a workflow run given the model's id (``model_id`` in its input),
  - a Workflow schedule's run (its input: message and thread_id, no pipeline run),
  - an ML Model Pipeline run (the pipeline config's cron or Run now).
"""

import uuid
from unittest.mock import MagicMock

import pytest

from app.db.models.workflow import WorkflowModel
from app.services.ml_model_versions import OPEN_CANDIDATE_LIMIT
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    _create,
    _pipeline_run,
    _services,
    _versions,
    database_url,
    no_file_reads,
    sessions,
)
from tests.unit.test_register_trained_model_ratio_params import _make_node, _patch_dependencies

PATHS = ["by_name", "by_id", "workflow_schedule", "pipeline_run"]


async def _train(node, path, target_model_id=None, r2=0.5):
    from app.dependencies.injector import injector
    from app.services.file_manager import FileManagerService

    # Every training uploads its own file.
    injector.get(FileManagerService).create_file_from_local_path.return_value = MagicMock(id=uuid.uuid4())
    return await node._register_trained_model(
        name="synthetic-model", model_type="linear_regression", feature_columns=["a", "b"],
        target_column="y", local_pkl_path=path, training_metrics={"r2": r2},
        target_model_id=target_model_id,
    )


async def _served(service, session, model_id):
    """What Inference serves: the Active version, its file and its scores."""
    model = await service.get_by_id(model_id)
    await session.refresh(model)
    return model.active_version_id, str(model.pkl_file_id), model.training_metrics


async def _first_training_then_retrain(sessions, monkeypatch, tmp_path, switch_on, path):
    pkl = tmp_path / "model.pkl"
    pkl.write_bytes(b"synthetic model bytes")
    async with sessions() as session:
        service, versions = _services(session)
        _patch_dependencies(monkeypatch, service, ml_redesign=switch_on)
        workflow = WorkflowModel(name=f"synthetic workflow {uuid.uuid4().hex[:6]}", version="1", nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        node = _make_node(workflow.id)

        model_id, _, error, _ = await _train(node, str(pkl))
        assert error is None
        await session.commit()
        model_id = uuid.UUID(model_id)
        before = await _served(service, session, model_id)

        target = None
        if path == "by_id":
            node.state.initial_values = {"message": "", "model_id": str(model_id)}
            target = str(model_id)
        elif path == "workflow_schedule":
            # The input execute_workflow_run_async builds from a schedule.
            node.state.initial_values = {"message": "", "thread_id": str(uuid.uuid4())}
        elif path == "pipeline_run":
            run = await _pipeline_run(session, model_id)
            await session.commit()
            node.state.initial_values = {"model_id": str(model_id), "pipeline_run_id": str(run.id)}
            target = str(model_id)

        _, _, error, warnings = await _train(node, str(pkl), target, r2=0.6)
        assert error is None
        await session.commit()
        after = await _served(service, session, model_id)
        newest = (await _versions(session, model_id))[-1]
        promote = None
        if newest.id != after[0]:
            await versions.promote(model_id, newest.id, expect="promote", confirm=True)
            await session.commit()
            promote = await _served(service, session, model_id)
    return before, after, newest, warnings, promote


@pytest.mark.asyncio
async def test_a_first_training_registers_the_model_with_its_version_active(sessions, monkeypatch, tmp_path):
    pkl = tmp_path / "model.pkl"
    pkl.write_bytes(b"synthetic model bytes")
    async with sessions() as session:
        service, _ = _services(session)
        _patch_dependencies(monkeypatch, service, ml_redesign=True)
        workflow = WorkflowModel(name="synthetic workflow", version="1", nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        node = _make_node(workflow.id)

        model_id, _, error, warnings = await _train(node, str(pkl))
        await session.commit()
        active_id, _, scores = await _served(service, session, uuid.UUID(model_id))
        (v1,) = await _versions(session, uuid.UUID(model_id))

    assert error is None
    assert active_id == v1.id
    assert scores == {"r2": 0.5}
    assert not any("is a candidate" in w for w in warnings)
    assert node._registered_version_output()["version_stage"] == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_with_the_switch_on_a_retrain_is_a_candidate_until_promoted(sessions, monkeypatch, tmp_path, path):
    before, after, candidate, warnings, promoted = await _first_training_then_retrain(
        sessions, monkeypatch, tmp_path, switch_on=True, path=path
    )

    # Inference keeps serving the Active version, its file and its scores.
    assert after == before
    assert candidate.id != before[0]
    assert candidate.training_metrics == {"r2": 0.6}
    assert any(w.startswith("v2 is a candidate") for w in warnings)
    # Promote makes it the Active version.
    assert promoted is not None
    assert promoted[0] == candidate.id
    assert promoted[1] == str(candidate.pkl_file_id)
    assert promoted[2] == {"r2": 0.6}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["by_name", "by_id", "workflow_schedule"])
async def test_with_the_switch_off_a_workflow_retrain_goes_active_at_once(sessions, monkeypatch, tmp_path, path):
    # With workflow.mlRedesign off there is no versions list
    # or Promote to review a candidate with, so the retrain goes Active as before.
    before, after, newest, warnings, promoted = await _first_training_then_retrain(
        sessions, monkeypatch, tmp_path, switch_on=False, path=path
    )

    assert after[0] == newest.id != before[0]
    assert after[2] == {"r2": 0.6}
    assert after[1] != before[1]
    assert not any("is a candidate" in w for w in warnings)
    assert promoted is None


@pytest.mark.asyncio
async def test_with_the_switch_off_a_pipeline_run_is_still_a_candidate(sessions, monkeypatch, tmp_path):
    # The pipeline config's cron keeps registering a candidate.
    before, after, candidate, warnings, promoted = await _first_training_then_retrain(
        sessions, monkeypatch, tmp_path, switch_on=False, path="pipeline_run"
    )

    assert after == before
    assert candidate.id != before[0]
    assert candidate.pipeline_run_id is not None
    assert any(w.startswith("v2 is a candidate") for w in warnings)
    assert promoted[0] == candidate.id


@pytest.mark.asyncio
@pytest.mark.parametrize("switch_on", [True, False])
@pytest.mark.parametrize("path", ["by_id", "pipeline_run"])
async def test_a_run_does_not_go_live_over_an_uploaded_file_waiting_to_be_promoted(
    sessions, monkeypatch, tmp_path, switch_on, path
):
    pkl = tmp_path / "model.pkl"
    pkl.write_bytes(b"synthetic model bytes")
    async with sessions() as session:
        service, versions = _services(session)
        _patch_dependencies(monkeypatch, service, ml_redesign=switch_on)
        workflow = WorkflowModel(name="synthetic workflow", version="1", nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        model = await service.create(_create(), file_as_candidate=True)
        node = _make_node(workflow.id)
        node.state.initial_values = {"model_id": str(model.id)}
        if path == "pipeline_run":
            node.state.initial_values["pipeline_run_id"] = str((await _pipeline_run(session, model.id)).id)
        await session.commit()

        _, _, error, warnings = await _train(node, str(pkl), str(model.id))
        await session.commit()
        assert error is None
        await session.refresh(model)
        uploaded, trained = await _versions(session, model.id)
        if not switch_on:
            assert model.active_version_id == trained.id
            return
        assert model.active_version_id is None and model.pkl_file_id is None
        assert (uploaded.stage, trained.stage) == ("candidate", "candidate")
        assert any("no Active version" in warning for warning in warnings)

        await versions.promote(model.id, uploaded.id, expect="promote")
        assert model.active_version_id == uploaded.id


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["by_id", "pipeline_run"])
async def test_no_number_of_runs_retires_a_waiting_upload_or_goes_live(sessions, monkeypatch, tmp_path, path):
    pkl = tmp_path / "model.pkl"
    pkl.write_bytes(b"synthetic model bytes")
    async with sessions() as session:
        service, _ = _services(session)
        _patch_dependencies(monkeypatch, service, ml_redesign=True)
        workflow = WorkflowModel(name="synthetic workflow", version="1", nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        model = await service.create(_create(), file_as_candidate=True)
        for _ in range(OPEN_CANDIDATE_LIMIT + 2):
            node = _make_node(workflow.id)
            node.state.initial_values = {"model_id": str(model.id)}
            if path == "pipeline_run":
                node.state.initial_values["pipeline_run_id"] = str((await _pipeline_run(session, model.id)).id)
            await session.commit()
            _, _, error, _ = await _train(node, str(pkl), str(model.id))
            await session.commit()
            assert error is None
            await session.refresh(model)
            assert model.active_version_id is None

        uploaded, *trained = await _versions(session, model.id)
    assert uploaded.stage == "candidate"
    # The oldest runs still make room for the newer ones.
    assert [v.stage for v in trained] == ["retired"] * 2 + ["candidate"] * OPEN_CANDIDATE_LIMIT


@pytest.mark.asyncio
async def test_a_run_stays_a_candidate_when_only_other_runs_wait(sessions, monkeypatch, tmp_path):
    """The upload is gone, but no one has chosen what goes live yet."""
    pkl = tmp_path / "model.pkl"
    pkl.write_bytes(b"synthetic model bytes")
    async with sessions() as session:
        service, _ = _services(session)
        _patch_dependencies(monkeypatch, service, ml_redesign=True)
        workflow = WorkflowModel(name="synthetic workflow", version="1", nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        model = await service.create(_create(), file_as_candidate=True)
        node = _make_node(workflow.id)
        node.state.initial_values = {"model_id": str(model.id)}
        await session.commit()
        assert (await _train(node, str(pkl), str(model.id)))[2] is None
        uploaded, _ = await _versions(session, model.id)
        uploaded.stage = "retired"
        await session.commit()

        assert (await _train(node, str(pkl), str(model.id)))[2] is None
        await session.commit()
        await session.refresh(model)
        assert model.active_version_id is None
