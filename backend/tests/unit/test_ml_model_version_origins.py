"""Train Model and pipeline promotion say where a model's new version comes from."""

import hashlib
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.schemas.ml_model_pipeline import MLModelPipelineRunPromote
from app.services.ml_model_versions import VersionOrigin
from tests.unit.test_ml_model_pipeline_promote import _make_service
from tests.unit.test_register_trained_model_ratio_params import _make_node, _patch_dependencies


def _trained_file(tmp_path):
    path = tmp_path / "model.pkl"
    path.write_bytes(b"synthetic model bytes")
    return str(path), hashlib.sha256(b"synthetic model bytes").hexdigest()


async def _register(node, path):
    return await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path,
    )


@pytest.mark.asyncio
async def test_a_new_model_from_train_model_is_a_training_version_with_its_checksum(monkeypatch, tmp_path):
    ml_service = MagicMock()
    ml_service.get_by_name = AsyncMock(return_value=None)
    ml_service.create = AsyncMock(return_value=MagicMock(id=uuid.uuid4()))
    _patch_dependencies(monkeypatch, ml_service)
    workflow_id = uuid.uuid4()
    node = _make_node(workflow_id)
    path, sha = _trained_file(tmp_path)

    _, _, error, _ = await _register(node, path)

    assert error is None
    origin = ml_service.create.await_args.kwargs["version_origin"]
    assert origin == VersionOrigin(source="training", trained_by=(workflow_id, node.node_id), file_sha256=sha)


@pytest.mark.asyncio
async def test_a_pipeline_retrain_records_its_workflow_but_keeps_the_models_owner(monkeypatch, tmp_path):
    workflow_id = uuid.uuid4()
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None)
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock(return_value=MagicMock(id=uuid.uuid4(), version_number=2, stage="candidate"))
    _patch_dependencies(monkeypatch, ml_service)
    node = _make_node(workflow_id)
    run_id = uuid.uuid4()
    node.state.initial_values = {"model_id": str(model.id), "pipeline_run_id": str(run_id)}
    path, sha = _trained_file(tmp_path)

    _, _, error, _ = await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path, target_model_id=str(model.id),
    )

    assert error is None
    ml_service.update.assert_not_awaited()
    args, kwargs = ml_service.register_candidate.await_args
    assert "trained_by" not in kwargs  # the model's owner columns aren't touched
    assert args[2] == VersionOrigin(
        source="training", trained_by=(workflow_id, node.node_id), file_sha256=sha, pipeline_run_id=run_id
    )


@pytest.mark.asyncio
async def test_a_pipeline_run_names_itself_on_the_version_it_trains(monkeypatch, tmp_path):
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None)
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock(return_value=MagicMock(id=uuid.uuid4(), version_number=2, stage="candidate"))
    _patch_dependencies(monkeypatch, ml_service)
    node = _make_node(uuid.uuid4())
    run_id = uuid.uuid4()
    node.state.initial_values = {"model_id": str(model.id), "pipeline_run_id": str(run_id)}
    path, _ = _trained_file(tmp_path)

    _, _, error, _ = await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path, target_model_id=str(model.id),
    )

    assert error is None
    assert ml_service.register_candidate.await_args.args[2].pipeline_run_id == run_id


@pytest.mark.asyncio
async def test_a_run_id_in_a_chat_input_is_ignored_without_a_target_model(monkeypatch, tmp_path):
    ml_service = MagicMock()
    ml_service.get_by_name = AsyncMock(return_value=None)
    ml_service.create = AsyncMock(return_value=MagicMock(id=uuid.uuid4()))
    _patch_dependencies(monkeypatch, ml_service)
    node = _make_node(uuid.uuid4())
    node.state.initial_values = {"pipeline_run_id": str(uuid.uuid4())}
    path, _ = _trained_file(tmp_path)

    await _register(node, path)

    assert ml_service.create.await_args.kwargs["version_origin"].pipeline_run_id is None


@pytest.mark.asyncio
async def test_an_unreadable_local_file_leaves_the_checksum_to_the_service(monkeypatch):
    ml_service = MagicMock()
    ml_service.get_by_name = AsyncMock(return_value=None)
    ml_service.create = AsyncMock(return_value=MagicMock(id=uuid.uuid4()))
    _patch_dependencies(monkeypatch, ml_service)

    _, _, error, _ = await _register(_make_node(uuid.uuid4()), "/nonexistent/model.pkl")

    assert error is None
    assert ml_service.create.await_args.kwargs["version_origin"].file_sha256 is None


@pytest.mark.asyncio
async def test_promoting_a_run_makes_a_training_version_that_names_the_run():
    service, model_service, _, model_id, run_id = _make_service(
        {"model_file_path": "/data/ml_models/m.pkl", "feature_columns": ["x"], "target_column": "y"}
    )
    run = await service.run_repository.get_by_id(run_id)

    await service.promote_run(model_id, run_id, MLModelPipelineRunPromote())

    assert model_service.update.await_args.kwargs["version_origin"] == VersionOrigin(
        source="training", trained_by=(run.workflow_id, None), pipeline_run_id=run_id, promoted_run=True
    )


@pytest.mark.asyncio
async def test_a_pipeline_run_reports_the_candidate_it_registered(monkeypatch, tmp_path):
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None)
    model.name = "my-model"
    version_id = uuid.uuid4()
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock(return_value=MagicMock(id=version_id, version_number=4, stage="candidate"))
    _patch_dependencies(monkeypatch, ml_service)
    node = _make_node(uuid.uuid4())
    node.state.initial_values = {"model_id": str(model.id), "pipeline_run_id": str(uuid.uuid4())}
    path, _ = _trained_file(tmp_path)

    _, _, error, _ = await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path, target_model_id=str(model.id),
    )

    assert error is None
    assert node._registered_version_output() == {
        "model_version": "v4", "version_id": str(version_id), "version_number": 4, "version_stage": "candidate",
    }


@pytest.mark.asyncio
async def test_a_workflow_retrain_is_a_candidate_and_reports_it(monkeypatch, tmp_path):
    workflow_id = uuid.uuid4()
    node = _make_node(workflow_id)
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None,
                      active_version_id=uuid.uuid4(), description=f"[train-model-node:{node.node_id}]",
                      trained_by_workflow_id=workflow_id, trained_by_node_id=node.node_id)
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_name = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock(
        return_value=MagicMock(id=uuid.uuid4(), version_number=4, stage="candidate")
    )
    _patch_dependencies(monkeypatch, ml_service)
    path, _ = _trained_file(tmp_path)

    _, _, error, _ = await _register(node, path)

    # The model's Active version, and so what Inference serves, waits for Promote.
    assert error is None
    ml_service.register_candidate.assert_awaited_once()
    assert ml_service.register_candidate.await_args.args[0] == model.id
    assert ml_service.register_candidate.await_args.args[2].pipeline_run_id is None
    ml_service.update.assert_not_awaited()  # the node already owns the model
    assert node._registered_version_output()["model_version"] == "v4"
    assert node._registered_version_output()["version_stage"] == "candidate"



@pytest.mark.asyncio
@pytest.mark.parametrize("switch_readable", [True, False])
async def test_with_the_ml_redesign_switch_off_a_workflow_retrain_goes_active_as_before(
    monkeypatch, tmp_path, switch_readable
):
    # Promote on a model's versions comes with the switch, so with it off (the
    # default, or unreadable) a workflow retrain must not wait for a Promote
    # nobody can press.
    workflow_id = uuid.uuid4()
    node = _make_node(workflow_id)
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None,
                      active_version_id=uuid.uuid4(), description=f"[train-model-node:{node.node_id}]",
                      trained_by_workflow_id=workflow_id, trained_by_node_id=node.node_id)
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_name = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock()
    ml_service.versions.get_version = AsyncMock(
        return_value=MagicMock(id=model.active_version_id, version_number=5, stage="candidate")
    )
    _patch_dependencies(monkeypatch, ml_service, ml_redesign=False)
    if not switch_readable:
        from app.dependencies.injector import injector
        from app.services.feature_flag import FeatureFlagService

        get = injector.get
        broken = MagicMock(is_enabled=AsyncMock(side_effect=RuntimeError("no database")))
        monkeypatch.setattr(injector, "get", lambda cls: broken if cls is FeatureFlagService else get(cls))
    path, _ = _trained_file(tmp_path)

    _, _, error, warnings = await _register(node, path)

    assert error is None
    ml_service.register_candidate.assert_not_awaited()
    ml_service.update.assert_awaited_once()
    assert ml_service.update.await_args.kwargs["version_origin"].source == "training"
    assert not any("is a candidate" in w for w in warnings)
    assert node._registered_version_output()["version_stage"] == "active"

def test_no_registration_means_no_version_in_the_output():
    assert _make_node(uuid.uuid4())._registered_version_output() == {"model_version": None}


@pytest.mark.asyncio
async def test_a_model_id_without_a_pipeline_run_adds_a_candidate_without_a_run(monkeypatch, tmp_path):
    # A run that only names a model_id (an API or test run) keeps its result as
    # a candidate too; Promote on the version makes it Active.
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None,
                      active_version_id=uuid.uuid4())
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock()
    _patch_dependencies(monkeypatch, ml_service)
    node = _make_node(uuid.uuid4())
    node.state.initial_values = {"model_id": str(model.id)}
    path, _ = _trained_file(tmp_path)

    _, _, error, _ = await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path, target_model_id=str(model.id),
    )

    assert error is None
    ml_service.register_candidate.assert_awaited_once()
    assert ml_service.register_candidate.await_args.args[2].pipeline_run_id is None
    ml_service.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_with_the_switch_off_a_model_id_without_a_pipeline_run_goes_active(monkeypatch, tmp_path):
    # Being given a model (model_id) doesn't make a run a pipeline run: with the
    # switch off there is no Promote on the model's versions, so it goes Active.
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None,
                      active_version_id=uuid.uuid4())
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock()
    ml_service.versions.get_version = AsyncMock(
        return_value=MagicMock(id=model.active_version_id, version_number=2, stage="active")
    )
    _patch_dependencies(monkeypatch, ml_service, ml_redesign=False)
    node = _make_node(uuid.uuid4())
    node.state.initial_values = {"model_id": str(model.id)}
    path, _ = _trained_file(tmp_path)

    _, _, error, warnings = await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path, target_model_id=str(model.id),
    )

    assert error is None
    ml_service.register_candidate.assert_not_awaited()
    ml_service.update.assert_awaited_once()
    assert not any("is a candidate" in w for w in warnings)


@pytest.mark.asyncio
async def test_with_the_switch_off_a_pipeline_run_still_adds_a_candidate(monkeypatch, tmp_path):
    # Pipeline runs have Promote on the run, so they wait for it whatever the switch.
    model = MagicMock(id=uuid.uuid4(), model_type="linear_regression", inference_params=None,
                      active_version_id=uuid.uuid4())
    model.name = "my-model"
    ml_service = MagicMock()
    ml_service.get_by_id = AsyncMock(return_value=model)
    ml_service.update = AsyncMock(return_value=model)
    ml_service.register_candidate = AsyncMock()
    _patch_dependencies(monkeypatch, ml_service, ml_redesign=False)
    node = _make_node(uuid.uuid4())
    node.state.initial_values = {"model_id": str(model.id), "pipeline_run_id": str(uuid.uuid4())}
    path, _ = _trained_file(tmp_path)

    _, _, error, _ = await node._register_trained_model(
        name="my-model", model_type="linear_regression", feature_columns=["x"],
        target_column="y", local_pkl_path=path, target_model_id=str(model.id),
    )

    assert error is None
    ml_service.register_candidate.assert_awaited_once()
    ml_service.update.assert_not_awaited()
