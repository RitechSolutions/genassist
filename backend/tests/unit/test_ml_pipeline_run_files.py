"""
GEN-88 (scope item 1.7): a pipeline run's files list shows the files the run
saved. A run executes under the thread id pipeline_run_<run id>, so its model
is in ml_models/pipeline_run_<id>/ and its data in train/pipeline_run_<id>/;
the list used to scan train/<id>/ and was always empty.
"""

import os
from pathlib import Path
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.models.ml_model_pipeline import ArtifactType, PipelineRunStatus
from app.services import ml_pipeline_run_files as run_files
from app.services.ml_model_pipeline import MLModelPipelineArtifactService


@pytest.fixture
def volume(tmp_path, monkeypatch):
    monkeypatch.setattr(run_files, "DATA_VOLUME", tmp_path)
    return tmp_path


def _write(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_the_files_are_found_where_runs_save_them(volume):
    run_id = uuid4()
    _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "Train_Model_v2.0.pkl", b"model")
    _write(volume / "train" / f"pipeline_run_{run_id}" / f"pipeline_run_{run_id}_20261210.csv", b"a,b\n")
    _write(volume / "train" / f"pipeline_run_{run_id}" / "nested" / "metrics.json", b"{}")
    _write(volume / "train" / str(run_id) / "old.log", b"log")  # the old folder: not a run's (any thread can be a UUID)
    _write(volume / "train" / f"pipeline_run_{run_id}" / ".x.csv.abc.part")  # a half-finished download
    _write(volume / "train" / f"pipeline_run_{run_id}" / "report..csv")  # a download would refuse it
    _write(volume / "ml_models" / f"pipeline_run_{uuid4()}" / "other_run.pkl")  # another run's

    files = run_files.scan_run_files(run_id)

    assert [f["artifact_name"] for f in files] == [
        "Train_Model_v2.0.pkl",  # the model first
        "nested/metrics.json",
        f"pipeline_run_{run_id}_20261210.csv",
    ]
    types = {f["artifact_name"]: f["artifact_type"] for f in files}
    assert types[f"pipeline_run_{run_id}_20261210.csv"] == ArtifactType.DATA
    assert types["nested/metrics.json"] == ArtifactType.METRICS

    model = files[0]
    assert model["artifact_type"] == ArtifactType.MODEL_FILE
    assert model["file_size"] == 5
    assert os.path.isabs(model["artifact_path"])


def test_a_run_without_folders_has_no_files(volume):
    assert run_files.scan_run_files(uuid4()) == []


def test_a_link_out_of_the_run_folder_is_not_one_of_its_files(volume, tmp_path_factory):
    run_id = uuid4()
    folder = volume / "ml_models" / f"pipeline_run_{run_id}"
    _write(folder / "model.pkl")
    outside = _write(tmp_path_factory.mktemp("elsewhere") / "secret.txt")
    os.symlink(outside, folder / "secret.txt")
    assert [f["artifact_name"] for f in run_files.scan_run_files(run_id)] == ["model.pkl"]


@pytest.mark.asyncio
async def test_record_run_files_saves_one_record_per_file(volume):
    run_id = uuid4()
    _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "model.pkl")
    _write(volume / "train" / f"pipeline_run_{run_id}" / "data.csv")
    repository = _repository()

    created = await run_files.record_run_files(run_id, repository)
    repository.lock_run.assert_awaited_once_with(run_id)

    assert [(c.pipeline_run_id, c.artifact_name) for c in created] == [
        (run_id, "model.pkl"),
        (run_id, "data.csv"),
    ]


def _repository(records=()):
    """A fake artifact repository: lock, list and create."""
    repository = MagicMock()
    repository.lock_run = AsyncMock()
    repository.get_by_run_id = AsyncMock(return_value=list(records))
    repository.create = AsyncMock(side_effect=lambda record: record)
    return repository


def _flags(on=True):
    """A fake feature switch service: workflow.mlRedesign on or off."""
    flags = MagicMock()
    flags.is_enabled = AsyncMock(return_value=on)
    return flags


def _service(run, records, switch_on=True):
    artifacts = MagicMock()
    artifacts.get_by_run_id = AsyncMock(side_effect=records)
    runs = MagicMock()
    runs.get_by_id = AsyncMock(return_value=run)
    return MLModelPipelineArtifactService(artifacts, runs, _flags(switch_on))


def _record():
    return SimpleNamespace(
        id=uuid4(), pipeline_run_id=uuid4(), artifact_type=ArtifactType.MODEL_FILE,
        artifact_path="/x/model.pkl", artifact_name="model.pkl", file_size=1,
        created_at=datetime(2026, 12, 10, tzinfo=timezone.utc), updated_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
    )


class TestRunsFromBeforeTheFix:
    @pytest.mark.asyncio
    async def test_a_finished_run_without_records_is_scanned_once(self):
        model_id = uuid4()
        run = SimpleNamespace(model_id=model_id, status=PipelineRunStatus.COMPLETED)
        service = _service(run, [[], [_record()]])
        with patch.object(run_files, "record_run_files", AsyncMock()) as record:
            result = await service.get_by_run_id(model_id, uuid4(), scan_missing=True)
        record.assert_awaited_once()
        assert [a.artifact_name for a in result] == ["model.pkl"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status,scan_missing,records",
        [
            (PipelineRunStatus.RUNNING, True, [[]]),  # may not have written its files yet
            (PipelineRunStatus.COMPLETED, False, [[]]),  # not asked to (switch off)
            (PipelineRunStatus.COMPLETED, True, [[_record()]]),  # already has records
        ],
    )
    async def test_no_scan_otherwise(self, status, scan_missing, records):
        model_id = uuid4()
        service = _service(SimpleNamespace(model_id=model_id, status=status), records)
        with patch.object(run_files, "record_run_files", AsyncMock()) as record:
            await service.get_by_run_id(model_id, uuid4(), scan_missing=scan_missing)
        record.assert_not_awaited()


@pytest.mark.parametrize(
    "name,kind",
    [
        ("model.pkl", ArtifactType.MODEL_FILE),
        ("run_20261210_preprocess.csv", ArtifactType.DATA),
        ("run_20261210_preprocess.dtypes.json", ArtifactType.DATA),
        ("scores.json", ArtifactType.METRICS),
        ("train.log", ArtifactType.LOGS),
        ("notes.md", ArtifactType.OTHER),
    ],
)
def test_file_types(name, kind):
    assert run_files.detect_artifact_type(f"/x/{name}") == kind


@pytest.mark.asyncio
async def test_the_list_puts_the_model_file_first():
    model_id = uuid4()
    data, model = _record(), _record()
    data.artifact_type, data.artifact_name = ArtifactType.DATA, "a.csv"
    service = _service(SimpleNamespace(model_id=model_id, status=PipelineRunStatus.COMPLETED), [[data, model]])
    result = await service.get_by_run_id(model_id, uuid4())
    assert [a.artifact_name for a in result] == ["model.pkl", "a.csv"]


class TestReservedThreadIds:
    """A run's folders are its only by name, so nothing else may write there."""

    def test_a_runs_own_thread_id_is_allowed_for_that_run_only(self):
        run_id = uuid4()
        run_files.check_thread_id(f"pipeline_run_{run_id}", run_id)
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(f"pipeline_run_{run_id}")  # a user's request
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(f"pipeline_run_{run_id}", uuid4())  # another run
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(f"pipeline_run_{run_id}/extra")  # a subfolder of it

    @pytest.mark.parametrize(
        "thread_id", ["x/../../ml_models/pipeline_run_1", "..", "a\\..\\b", "/abs/path"],
    )
    def test_no_thread_id_climbs_out_of_its_folder(self, thread_id):
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(thread_id)

    @pytest.mark.parametrize(
        "thread_id",
        [
            str(uuid4()), "conversation-42", f"pipeline_run_{uuid4()}:sub:agent:1", "pipeline_run_notes", None,
            "a:123", "u:7f3c", "x:sub:node",  # a colon is a plain character on Linux, not a drive
        ],
    )
    def test_other_thread_ids_pass(self, thread_id):
        run_files.check_thread_id(thread_id)

    @pytest.mark.asyncio
    async def test_the_engine_refuses_a_reserved_thread_id(self):
        from app.modules.workflow.engine.workflow_engine import WorkflowEngine

        engine = WorkflowEngine({"id": str(uuid4()), "nodes": [], "edges": []})
        with pytest.raises(run_files.ReservedThreadIdError):
            await engine.execute_from_node(input_data={}, thread_id=f"pipeline_run_{uuid4()}")


def test_a_linked_run_folder_is_not_scanned(volume, tmp_path_factory):
    run_id = uuid4()
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    _write(elsewhere / "secret.pkl")
    (volume / "ml_models").mkdir(parents=True)
    os.symlink(elsewhere, volume / "ml_models" / f"pipeline_run_{run_id}")
    assert run_files.scan_run_files(run_id) == []


def test_a_name_in_both_folders_gets_its_folder_in_front(volume):
    run_id = uuid4()
    _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "notes.json")
    _write(volume / "train" / f"pipeline_run_{run_id}" / "notes.json")
    assert sorted(f["artifact_name"] for f in run_files.scan_run_files(run_id)) == [
        "data/notes.json", "model/notes.json",
    ]


def test_is_run_file_only_for_files_in_the_runs_folders(volume):
    run_id = uuid4()
    mine = _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "model.pkl")
    theirs = _write(volume / "ml_models" / f"pipeline_run_{uuid4()}" / "model.pkl")
    assert run_files.is_run_file(str(mine), run_id)
    assert not run_files.is_run_file(str(theirs), run_id)
    link = volume / "train" / f"pipeline_run_{run_id}" / "x.csv"
    link.parent.mkdir(parents=True)
    os.symlink(theirs, link)
    assert not run_files.is_run_file(str(link), run_id)


@pytest.mark.asyncio
async def test_a_run_that_already_has_records_gets_none_added(volume):
    run_id = uuid4()
    model = _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "model.pkl")
    repository = _repository(records=[SimpleNamespace(artifact_path=str(model))])
    assert await run_files.record_run_files(run_id, repository) == []
    repository.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_file_that_cant_be_recorded_is_skipped(volume):
    run_id = uuid4()
    _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "model.pkl")
    _write(volume / "train" / f"pipeline_run_{run_id}" / "data.csv")
    repository = _repository()
    repository.create = AsyncMock(side_effect=[RuntimeError("db hiccup"), "recorded"])
    assert await run_files.record_run_files(run_id, repository) == ["recorded"]


class TestThreadIdBypasses:
    """Second review: the check is on the folder an id leads to, not its text."""

    @pytest.mark.parametrize(
        "make",
        [
            lambda r: f"./pipeline_run_{r}",
            lambda r: f".//pipeline_run_{r}",
            lambda r: f"/src/datavolume/ml_models/pipeline_run_{r}",
            lambda r: f"PIPELINE_RUN_{str(r).upper()}",
            lambda r: f"./pipeline_run_{r}/x",
        ],
    )
    def test_every_way_into_a_runs_folder_is_refused(self, make):
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(make(uuid4()))

    def test_a_pipelines_nested_runs_may_use_its_thread_id(self):
        run_id = uuid4()
        token = run_files.allow_run_thread(run_id)
        try:
            run_files.check_thread_id(f"pipeline_run_{run_id}")  # e.g. a Tool Builder node
            with pytest.raises(run_files.ReservedThreadIdError):
                run_files.check_thread_id(f"pipeline_run_{uuid4()}")  # not another run's
        finally:
            run_files.reset_run_thread(token)
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(f"pipeline_run_{run_id}")  # outside the pipeline

    def test_the_engine_has_no_shared_default_thread_id(self):
        import inspect

        from app.modules.workflow.engine.workflow_engine import WorkflowEngine

        assert inspect.signature(WorkflowEngine.execute_from_node).parameters["thread_id"].default is None


def test_a_schedule_cant_save_a_runs_thread_id():
    from pydantic import ValidationError

    from app.schemas.workflow_schedule import WorkflowScheduleCreate, WorkflowScheduleUpdate

    with pytest.raises(ValidationError):
        WorkflowScheduleUpdate(fixed_thread_id=f"pipeline_run_{uuid4()}")
    assert WorkflowScheduleUpdate(fixed_thread_id="nightly").fixed_thread_id == "nightly"
    fields = WorkflowScheduleCreate.model_fields
    assert "fixed_thread_id" in fields


def test_the_api_answers_400_for_a_runs_thread_id():
    from fastapi import HTTPException

    from app.api.v1.routes.workflows import _check_thread_id_or_400

    with pytest.raises(HTTPException) as exc_info:
        _check_thread_id_or_400(f"./pipeline_run_{uuid4()}")
    assert exc_info.value.status_code == 400
    _check_thread_id_or_400(str(uuid4()))


class TestThirdReview:
    @pytest.mark.parametrize("make", [lambda r: f"pipeline_run_{r}.", lambda r: f"pipeline_run_{r} /x"])
    def test_trailing_dots_and_spaces_dont_hide_a_runs_folder(self, make):
        with pytest.raises(run_files.ReservedThreadIdError):
            run_files.check_thread_id(make(uuid4()))

    def test_every_workflow_state_is_checked(self):
        from app.modules.workflow.engine.workflow_state import WorkflowState

        with pytest.raises(run_files.ReservedThreadIdError):
            WorkflowState(workflow={}, thread_id=f"pipeline_run_{uuid4()}")  # e.g. the live voice route
        a, b = WorkflowState(workflow={}), WorkflowState(workflow={})
        assert a.thread_id != b.thread_id  # no shared default

    def test_nothing_else_may_write_into_a_runs_folders(self, volume):
        run_id = uuid4()
        assert run_files.is_reserved_run_path(volume / "train" / f"pipeline_run_{run_id}" / "x.csv")
        assert run_files.is_reserved_run_path(volume / "ml_models" / f"pipeline_run_{run_id}" / "m.pkl")
        assert not run_files.is_reserved_run_path(volume / "train" / str(uuid4()) / "x.csv")
        assert not run_files.is_reserved_run_path(volume / "uploads" / f"pipeline_run_{run_id}" / "x.csv")
        token = run_files.allow_run_thread(run_id)
        try:
            assert not run_files.is_reserved_run_path(volume / "ml_models" / f"pipeline_run_{run_id}" / "m.pkl")
        finally:
            run_files.reset_run_thread(token)

    def test_a_mounted_train_volume_still_lists_files(self, volume, tmp_path_factory):
        run_id = uuid4()
        mount = tmp_path_factory.mktemp("mounted_train")
        os.symlink(mount, volume / "train")
        _write(mount / f"pipeline_run_{run_id}" / "data.csv")
        assert [f["artifact_name"] for f in run_files.scan_run_files(run_id)] == ["data.csv"]
        assert run_files.is_run_file(str(volume / "train" / f"pipeline_run_{run_id}" / "data.csv"), run_id)

    def test_a_flat_folder_is_not_walked_past_the_cap(self, volume, monkeypatch):
        monkeypatch.setattr(run_files, "MAX_RUN_FILES", 3)
        run_id = uuid4()
        for i in range(10):
            _write(volume / "train" / f"pipeline_run_{run_id}" / f"f{i}.csv")
        assert len(run_files.scan_for_artifacts(str(volume / "train" / f"pipeline_run_{run_id}"), run_id)) == 4
        assert len(run_files.scan_run_files(run_id)) == 3

    def test_a_prefixed_name_meeting_an_existing_one_is_left_out(self, volume):
        run_id = uuid4()
        _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "x.csv")
        _write(volume / "train" / f"pipeline_run_{run_id}" / "x.csv")
        _write(volume / "train" / f"pipeline_run_{run_id}" / "model" / "x.csv")
        names = [f["artifact_name"] for f in run_files.scan_run_files(run_id)]
        assert len(names) == len(set(names))

    @pytest.mark.asyncio
    async def test_files_written_after_an_earlier_scan_are_added_when_the_run_finishes(self, volume):
        run_id = uuid4()
        data = _write(volume / "train" / f"pipeline_run_{run_id}" / "data.csv")
        _write(volume / "ml_models" / f"pipeline_run_{run_id}" / "model.pkl")
        earlier = SimpleNamespace(artifact_path=str(data))
        repository = _repository(records=[earlier])
        created = await run_files.record_run_files(run_id, repository)
        assert [c.artifact_name for c in created] == ["model.pkl"]  # data.csv was already recorded


class TestModelFileNames:
    """A model file is named after the model, the node and its type."""

    def test_the_name_says_which_model_it_is(self):
        from app.modules.workflow.engine.nodes.ml.train_model_node import model_file_name

        assert model_file_name("Churn model", "xgboost", "Train Model") == "Churn_model_Train_Model_xgboost.pkl"
        # A node named like its model isn't repeated
        assert model_file_name("Sales forecast", "random_forest", "Sales forecast") == (
            "Sales_forecast_random_forest.pkl"
        )
        assert model_file_name("", "", "") == "model.pkl"
        assert model_file_name("../../etc/x", "rf") == "etc_x_rf.pkl"
        assert len(model_file_name("n" * 300, "xgboost", "m" * 300)) < 200
        # BC5: the name doesn't change between trainings, so a retrain in the
        # same thread overwrites the node's file, as before
        assert model_file_name("Nightly", "linear_regression", "Train Model") == model_file_name(
            "Nightly", "linear_regression", "Train Model"
        )
        assert model_file_name("Nightly", "linear_regression", "Train Model 2") != model_file_name(
            "Nightly", "linear_regression", "Train Model"
        )

    def test_a_pipeline_run_names_the_registered_model(self):
        from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
        from app.modules.workflow.engine.workflow_state import WorkflowState

        state = WorkflowState(workflow={}, initial_values={"model_name": "Churn model"})
        assert TrainModelNode(node_id="t", node_config={}, state=state)._model_file_label("Train Model") == "Churn model"
        plain = TrainModelNode(node_id="t", node_config={}, state=WorkflowState(workflow={}))
        assert plain._model_file_label("Train Model") == "Train Model"


class TestAcceptanceFindings:
    def test_a_saved_schedule_with_an_old_thread_id_still_reads(self):
        """BC1: the check is on saving, not on reading a schedule saved before it."""
        from pydantic import ValidationError

        from app.schemas.workflow_schedule import WorkflowScheduleBase, WorkflowScheduleCreate

        # The Read schema inherits the base: an old "/nightly" passes there
        base_fields = {k: f for k, f in WorkflowScheduleBase.model_fields.items()}
        assert "fixed_thread_id" in base_fields
        sample = {"fixed_thread_id": "/nightly", "thread_id_mode": "fixed", "workflow_id": str(uuid4()),
                  "cron_schedule": "0 3 * * *"}
        assert "validate_fixed_thread_id" not in WorkflowScheduleBase.__pydantic_decorators__.field_validators
        with pytest.raises(ValidationError):
            WorkflowScheduleCreate.model_validate({k: v for k, v in sample.items() if k in WorkflowScheduleCreate.model_fields})

    def test_a_file_manager_upload_cant_land_in_a_runs_folder(self, volume):
        """BC3: an upload into ml_models/pipeline_run_<id> is refused."""
        from app.modules.filemanager.providers.local.provider import LocalFileSystemProvider

        provider = LocalFileSystemProvider.__new__(LocalFileSystemProvider)
        provider.base_path = volume
        with pytest.raises(ValueError):
            provider._resolve_path(f"ml_models/pipeline_run_{uuid4()}/planted.pkl")
        assert provider._resolve_path("uploads/report.csv") == (volume / "uploads" / "report.csv").resolve()


class TestRerunFindings:
    @pytest.mark.parametrize("folder", [
        "ml_models/pipeline_run_{id}",
        "ml_models/PIPELINE_RUN_{ID}",          # any case (BC3 rerun)
        "train/pipeline_run_{id}.",             # a trailing dot Windows drops
        "tenants/master/ml_training/pipeline_run_{id}",  # a run's stored copy (BC7)
        "a\\pipeline_run_{id}\\b",
    ])
    def test_file_manager_never_adds_a_file_to_a_runs_folder(self, folder):
        """BC3/BC7: every File Manager upload builds its path here, whatever
        the storage, so none lands in a run's folder or its stored copy."""
        from app.core.exceptions.exception_classes import AppException
        from app.services.file_manager import FileManagerService

        run_id = uuid4()
        path = folder.format(id=run_id, ID=str(run_id).upper())
        with pytest.raises(AppException):
            FileManagerService._build_file_path(path, "pkl")

    @pytest.mark.parametrize("folder", ["ml_models", "uploads/pipeline_run_notes", "pipeline_run_", None])
    def test_other_folders_still_take_uploads(self, folder):
        from app.services.file_manager import FileManagerService

        assert FileManagerService._build_file_path(folder, "csv").endswith(".csv")

    def test_only_the_callers_own_run_folder_counts_as_its_own(self):
        run_id = uuid4()
        rel = f"pipeline_run_{run_id}/data.csv"
        assert run_files.is_other_runs_folder(rel, "studio-test-thread")
        assert run_files.is_other_runs_folder(rel.upper(), "studio-test-thread")
        assert not run_files.is_other_runs_folder(rel, f"pipeline_run_{run_id}")
        assert not run_files.is_other_runs_folder("thread-1/data.csv", "studio-test-thread")
        token = run_files.allow_run_thread(run_id)
        try:
            assert not run_files.is_other_runs_folder(rel, "a-nested-execution")
        finally:
            run_files.reset_run_thread(token)


@pytest.mark.asyncio
async def test_a_runs_file_downloads_when_train_is_a_linked_volume(volume, tmp_path_factory, monkeypatch):
    """BC4: with train/ a mounted (linked) folder, the run's listed files download."""
    from app.api.v1.routes import ml_model_pipeline as routes

    run_id, model_id = uuid4(), uuid4()
    mount = tmp_path_factory.mktemp("mounted_train")
    os.symlink(mount, volume / "train")
    csv = _write(mount / f"pipeline_run_{run_id}" / "data.csv", b"a,b\n1,2\n")
    listed = run_files.scan_run_files(run_id)
    assert [f["artifact_name"] for f in listed] == ["data.csv"]

    artifact = SimpleNamespace(
        artifact_path=listed[0]["artifact_path"], artifact_name="data.csv",
        artifact_type=SimpleNamespace(value="data"),
    )
    service = MagicMock()
    service.get_by_id = AsyncMock(return_value=artifact)
    response = await routes.download_artifact(model_id, run_id, uuid4(), service=service)
    assert response.status_code == 200
    assert os.path.realpath(response.path) == os.path.realpath(csv)

    # Another run's file is still not served as this run's
    other = SimpleNamespace(
        artifact_path=str(_write(mount / f"pipeline_run_{uuid4()}" / "x.csv")), artifact_name="x.csv",
        artifact_type=SimpleNamespace(value="data"),
    )
    service.get_by_id = AsyncMock(return_value=other)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await routes.download_artifact(model_id, run_id, uuid4(), service=service)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_a_runs_parquet_file_downloads_as_csv_too(volume):
    import pandas as pd

    from app.api.v1.routes import ml_model_pipeline as routes

    run_id = uuid4()
    folder = volume / "train" / f"pipeline_run_{run_id}"
    folder.mkdir(parents=True)
    pd.DataFrame({"code": ["007", "x"], "n": [1, 2]}).to_parquet(folder / "data.parquet")
    service = MagicMock()
    service.get_by_id = AsyncMock(return_value=SimpleNamespace(
        artifact_path=str(folder / "data.parquet"), artifact_name="data.parquet",
        artifact_type=SimpleNamespace(value="data"),
    ))

    original = await routes.download_artifact(uuid4(), run_id, uuid4(), service=service)
    assert os.path.realpath(original.path) == os.path.realpath(folder / "data.parquet")

    response = await routes.download_artifact(uuid4(), run_id, uuid4(), as_csv=True, service=service)
    assert 'filename="data.csv"' in response.headers["content-disposition"]
    assert Path(response.path).read_text() == "code,n\n007,1\nx,2\n"
    # A range past the end is refused, and the copy is removed all the same.
    scope = {"type": "http", "method": "GET", "headers": [(b"range", b"bytes=999999-")]}
    sent = []
    await response(scope, AsyncMock(), AsyncMock(side_effect=sent.append))
    assert sent[0]["status"] == 416 and not Path(response.path).exists()

    response = await routes.download_artifact(uuid4(), run_id, uuid4(), as_csv=True, service=service)
    sent.clear()
    await response({"type": "http", "method": "GET", "headers": []}, AsyncMock(), AsyncMock(side_effect=sent.append))
    assert b"".join(m.get("body", b"") for m in sent) == b"code,n\n007,1\nx,2\n"
    assert not Path(response.path).exists()


class TestBehindTheMlSwitch:
    """GEN-172: the run files list is part of the ML redesign. With
    workflow.mlRedesign off a run lists no files and none download, as before
    the release; with it on they list and download as before."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scan_missing", [False, True])
    async def test_with_the_switch_off_a_run_lists_no_files_and_is_not_scanned(self, scan_missing):
        model_id = uuid4()
        run = SimpleNamespace(model_id=model_id, status=PipelineRunStatus.COMPLETED)
        service = _service(run, [[_record()]], switch_on=False)
        with patch.object(run_files, "record_run_files", AsyncMock()) as record:
            assert await service.get_by_run_id(model_id, uuid4(), scan_missing=scan_missing) == []
        record.assert_not_awaited()
        service.artifact_repository.get_by_run_id.assert_not_awaited()
        service.flags.is_enabled.assert_awaited_once_with("workflow.mlRedesign")

    @pytest.mark.asyncio
    async def test_with_the_switch_on_a_runs_recorded_files_list(self):
        model_id = uuid4()
        run = SimpleNamespace(model_id=model_id, status=PipelineRunStatus.COMPLETED)
        service = _service(run, [[_record()]])
        assert [a.artifact_name for a in await service.get_by_run_id(model_id, uuid4())] == ["model.pkl"]

    @pytest.mark.asyncio
    async def test_another_models_run_is_still_not_found_with_the_switch_off(self):
        run = SimpleNamespace(model_id=uuid4(), status=PipelineRunStatus.COMPLETED)
        service = _service(run, [[_record()]], switch_on=False)
        with pytest.raises(AppException) as exc_info:
            await service.get_by_run_id(uuid4(), uuid4())
        assert exc_info.value.error_key == ErrorKey.NOT_FOUND

    @pytest.mark.asyncio
    async def test_a_switch_that_cant_be_read_hides_the_files(self):
        model_id = uuid4()
        run = SimpleNamespace(model_id=model_id, status=PipelineRunStatus.COMPLETED)
        service = _service(run, [[_record()]])
        service.flags.is_enabled = AsyncMock(side_effect=RuntimeError("database down"))
        assert await service.get_by_run_id(model_id, uuid4()) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("switch_on", [False, True])
    async def test_a_runs_file_downloads_only_with_the_switch_on(self, volume, switch_on):
        from fastapi import HTTPException

        from app.api.v1.routes import ml_model_pipeline as routes

        run_id, model_id = uuid4(), uuid4()
        csv = _write(volume / "train" / f"pipeline_run_{run_id}" / "data.csv", b"a,b\n1,2\n")
        record = SimpleNamespace(
            id=uuid4(), pipeline_run_id=run_id, artifact_type=ArtifactType.DATA,
            artifact_path=str(csv), artifact_name="data.csv", file_size=8,
            created_at=datetime(2026, 12, 10, tzinfo=timezone.utc), updated_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        artifacts = MagicMock()
        artifacts.get_by_id = AsyncMock(return_value=record)
        runs = MagicMock()
        runs.get_by_id = AsyncMock(return_value=SimpleNamespace(model_id=model_id, status=PipelineRunStatus.COMPLETED))
        service = MLModelPipelineArtifactService(artifacts, runs, _flags(switch_on))

        if switch_on:
            response = await routes.download_artifact(model_id, run_id, record.id, service=service)
            assert response.status_code == 200
            assert os.path.realpath(response.path) == os.path.realpath(csv)
        else:
            with pytest.raises(HTTPException) as exc_info:
                await routes.download_artifact(model_id, run_id, record.id, service=service)
            assert exc_info.value.status_code == 404
            artifacts.get_by_id.assert_not_awaited()
