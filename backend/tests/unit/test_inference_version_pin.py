"""Which version an ML Model Inference node uses.

With no version chosen the node follows the model's Active version, so a promote
or a roll back changes what it predicts. Pinned to a version, it keeps that
version, with that version's file and inference settings, whatever is Active.

Runs the node against a throwaway Postgres database with the real schema (the
fixtures of test_ml_model_versions_service); skips when no Postgres is reachable.
Model files are not opened: the model manager is a stub that answers with a
model predicting a number tied to the file it was asked for. Synthetic models only.
"""

import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import ml_model_inference_node as inference_module
from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import MLModelInferenceNode
from app.schemas.ml_model import MLModelUpdate
from app.services.ml_models import MLModelsService
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    _create,
    _services,
    _training,
    database_url,
    no_file_reads,
    sessions,
)


class _ConstantModel:
    def __init__(self, value):
        self.value = value

    def predict(self, X):
        return np.full(len(X), self.value, dtype=float)


class _Manager:
    """Answers with a model predicting the number of the file asked for."""

    def __init__(self):
        self.values = {}
        self.calls = []

    def add(self, file_id, value):
        self.values[str(file_id)] = value

    async def get_model(self, model_id, pkl_file, pkl_file_id, updated_at, cache_key=None):
        self.calls.append(
            {"model_id": model_id, "pkl_file_id": pkl_file_id, "updated_at": updated_at, "cache_key": cache_key}
        )
        return {
            "version": "v2.0",
            "model": _ConstantModel(self.values[str(pkl_file_id)]),
            "metadata": {"metadata_schema_version": 2, "feature_columns": ["a", "b"]},
        }


@pytest.fixture
def manager(monkeypatch):
    manager = _Manager()
    monkeypatch.setattr(inference_module, "get_ml_model_manager", lambda: manager)

    async def local_copy(record, service=None):
        return f"/ml_models/{record.pkl_file_id}.pkl"

    async def local_version_copy(model_id, version):
        return f"/ml_models/{version.pkl_file_id}.pkl"

    monkeypatch.setattr(inference_module, "local_model_file", AsyncMock(side_effect=local_copy))
    monkeypatch.setattr(inference_module, "local_version_file", AsyncMock(side_effect=local_version_copy))
    return manager


async def _run(monkeypatch, models, model_id, version_id=None, inputs=None):
    monkeypatch.setattr(
        inference_module,
        "injector",
        SimpleNamespace(get=lambda cls: models if cls is MLModelsService else MagicMock()),
    )
    node = MLModelInferenceNode("ml1", {"id": "ml1", "type": "mlModelInferenceNode", "data": {}}, MagicMock())
    config = {"modelId": str(model_id), "inferenceInputs": inputs or {"a": 1, "b": 2}}
    if version_id is not None:
        config["modelVersionId"] = str(version_id)
    return await node.process(config)


async def _with_candidate(session, manager, inference_params=None):
    """A model with Active v1 (predicts 1) and a candidate v2 (predicts 2)."""
    models, _ = _services(session)
    model = await models.create(_create(), training_metrics={"r2": 0.7})
    candidate = await models.register_candidate(
        model.id,
        MLModelUpdate(
            features=["a", "b"],
            target_variable="y",
            pkl_file_id=str(uuid.uuid4()),
            pkl_file=None,
            **({"inference_params": inference_params} if inference_params is not None else {}),
        ),
        _training(),
        training_metrics={"r2": 0.9},
    )
    await session.commit()
    manager.add(model.pkl_file_id, 1.0)
    manager.add(candidate.pkl_file_id, 2.0)
    return models, model, candidate


async def _live_then_rolled_back(session, models, model, candidate):
    """Promote the candidate, then roll back to v1: the candidate is retired after being Active."""
    v1_id = model.active_version_id
    await models.versions.promote(model.id, candidate.id)
    await session.commit()
    await models.versions.promote(model.id, v1_id, expect="roll_back")
    await session.commit()


def _prediction(result):
    assert "error" not in result, result
    return result["prediction"]


class TestFollowsActive:
    """A node with no version chosen (every node saved before this change)."""

    @pytest.mark.asyncio
    async def test_uses_the_new_active_version_after_a_promote(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            before = await _run(monkeypatch, models, model.id)
            await models.versions.promote(model.id, candidate.id)
            await session.commit()
            after = await _run(monkeypatch, models, model.id)

        assert _prediction(before) == [1.0]
        assert _prediction(after) == [2.0]
        # A worker process that didn't see the cache cleared reloads too: the
        # model's timestamp, which its cache checks, moved with the promote.
        assert manager.calls[-1]["updated_at"] > manager.calls[0]["updated_at"]

    @pytest.mark.asyncio
    async def test_goes_back_with_a_roll_back(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            v1_id = model.active_version_id
            await models.versions.promote(model.id, candidate.id)
            await session.commit()
            await models.versions.promote(model.id, v1_id, expect="roll_back")
            await session.commit()
            result = await _run(monkeypatch, models, model.id)

        assert _prediction(result) == [1.0]

    @pytest.mark.asyncio
    async def test_the_cache_is_keyed_on_the_model(self, sessions, no_file_reads, manager, monkeypatch):
        """Unchanged for existing workflows: one cached copy per model, cleared on promote."""
        async with sessions() as session:
            models, model, _ = await _with_candidate(session, manager)
            await _run(monkeypatch, models, model.id)

        assert manager.calls[-1]["cache_key"] is None
        assert manager.calls[-1]["model_id"] == model.id


class TestPinned:
    @pytest.mark.asyncio
    async def test_keeps_its_version_when_another_is_promoted(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            v1_id = model.active_version_id
            await models.versions.promote(model.id, candidate.id)
            await session.commit()
            pinned = await _run(monkeypatch, models, model.id, v1_id)
            following = await _run(monkeypatch, models, model.id)

        assert _prediction(pinned) == [1.0]
        assert _prediction(following) == [2.0]

    @pytest.mark.asyncio
    async def test_the_active_version_runs_without_a_history_entry(self, sessions, no_file_reads, manager, monkeypatch):
        """A version that went Active before the promotion history was kept."""
        async with sessions() as session:
            models, model, _ = await _with_candidate(session, manager)
            # History entries can't be deleted, so the lookup answers as without one.
            monkeypatch.setattr(models.versions, "has_been_active", AsyncMock(return_value=False))
            result = await _run(monkeypatch, models, model.id, model.active_version_id)

        assert _prediction(result) == [1.0]

    @pytest.mark.asyncio
    async def test_a_candidate_that_was_never_active_is_refused(self, sessions, no_file_reads, manager, monkeypatch):
        """A pin must not put live what only a promotion may."""
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            with pytest.raises(AppException) as error:
                await _run(monkeypatch, models, model.id, candidate.id)
            await session.refresh(model)

        assert error.value.error_key == ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE
        assert "Promote it first" in error.value.error_detail
        assert model.active_version_id != candidate.id

    @pytest.mark.asyncio
    async def test_a_candidate_retired_without_going_live_is_refused(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            await models.versions.retire(model.id, candidate.id)
            await session.commit()
            with pytest.raises(AppException) as error:
                await _run(monkeypatch, models, model.id, candidate.id)

        assert error.value.error_key == ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE

    @pytest.mark.asyncio
    async def test_a_pinned_version_is_cached_apart_from_the_model(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            v1_id, v1_file = model.active_version_id, model.pkl_file_id
            await models.versions.promote(model.id, candidate.id)
            await session.commit()
            await _run(monkeypatch, models, model.id, v1_id)

        assert manager.calls[-1]["cache_key"] == f"{model.id}:{v1_id}"
        assert str(manager.calls[-1]["pkl_file_id"]) == str(v1_file)

    @pytest.mark.asyncio
    async def test_uses_the_pinned_versions_inference_settings(self, sessions, no_file_reads, manager, monkeypatch):
        """v2 fills a missing input with 5; v1, Active again after a roll back, has no default for it."""
        async with sessions() as session:
            models, model, candidate = await _with_candidate(
                session, manager, inference_params={"featureDefaults": {"b": 5}}
            )
            await _live_then_rolled_back(session, models, model, candidate)
            pinned = await _run(monkeypatch, models, model.id, candidate.id, inputs={"a": 1})
            with pytest.raises(AppException) as following:
                await _run(monkeypatch, models, model.id, inputs={"a": 1})

        assert _prediction(pinned) == [2.0]
        assert pinned["defaults_applied"] == ["b"]
        assert "b" in following.value.error_detail

    @pytest.mark.asyncio
    async def test_a_retired_pinned_version_still_runs_with_a_warning(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            await _live_then_rolled_back(session, models, model, candidate)
            result = await _run(monkeypatch, models, model.id, candidate.id)

        assert _prediction(result) == [2.0]
        assert any("retired" in w for w in result.get("warnings", [])), result.get("warnings")

    @pytest.mark.asyncio
    async def test_a_version_that_no_longer_exists_fails_with_a_clear_error(
        self, sessions, no_file_reads, manager, monkeypatch
    ):
        async with sessions() as session:
            models, model, _ = await _with_candidate(session, manager)
            with pytest.raises(AppException) as error:
                await _run(monkeypatch, models, model.id, uuid.uuid4())

        assert error.value.error_key == ErrorKey.ML_MODEL_VERSION_NOT_FOUND
        assert "is not a version of" in error.value.error_detail

    @pytest.mark.asyncio
    async def test_a_version_of_another_model_is_refused(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, _ = await _with_candidate(session, manager)
            _, other, other_candidate = await _with_candidate(session, manager)
            with pytest.raises(AppException) as error:
                await _run(monkeypatch, models, model.id, other_candidate.id)

        assert error.value.error_key == ErrorKey.ML_MODEL_VERSION_NOT_FOUND

    @pytest.mark.asyncio
    async def test_a_malformed_version_id_is_refused(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, _ = await _with_candidate(session, manager)
            with pytest.raises(AppException) as error:
                await _run(monkeypatch, models, model.id, "not-a-uuid")

        assert "modelVersionId" in error.value.error_detail

    @pytest.mark.asyncio
    async def test_an_empty_version_id_follows_active(self, sessions, no_file_reads, manager, monkeypatch):
        async with sessions() as session:
            models, model, candidate = await _with_candidate(session, manager)
            await models.versions.promote(model.id, candidate.id)
            await session.commit()
            result = await _run(monkeypatch, models, model.id, "")

        assert _prediction(result) == [2.0]


class TestModelManager:
    """The pieces of the model manager a pinned version uses. No file is opened."""

    @pytest.fixture(autouse=True)
    def empty_cache(self, monkeypatch):
        """The manager is one per process: give each test an empty cache of its own."""
        from app.services.ml_model_manager import MLModelManager

        manager = MLModelManager()
        monkeypatch.setattr(manager, "_cached_models", {})
        monkeypatch.setattr(manager, "_loading_locks", {})
        monkeypatch.setattr(manager, "_validated_files", {})

    @pytest.mark.asyncio
    async def test_a_pinned_version_is_cached_under_its_own_key(self, monkeypatch):
        from app.services.ml_model_manager import MLModelManager

        manager = MLModelManager()
        loads = []

        async def load(path):
            loads.append(path)
            return {"model": path, "metadata": {}}

        monkeypatch.setattr(manager, "_load_model_from_file", load)
        model_id = uuid.uuid4()
        version_key = f"{model_id}:{uuid.uuid4()}"
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        active = await manager.get_model(model_id, "/m/active.pkl", None, now)
        pinned = await manager.get_model(model_id, "/m/v1.pkl", None, now, cache_key=version_key)
        again = await manager.get_model(model_id, "/m/v1.pkl", None, now, cache_key=version_key)

        assert active["model"] == "/m/active.pkl"
        assert pinned["model"] == again["model"] == "/m/v1.pkl"
        assert loads == ["/m/active.pkl", "/m/v1.pkl"]

        # Clearing the model (a promote, a new file, a delete) clears its pinned copies too.
        manager.invalidate_model(model_id)
        assert manager._cached_models == {}

    @pytest.mark.asyncio
    async def test_invalidating_one_model_keeps_another_models_copies(self, monkeypatch):
        from datetime import datetime, timezone

        from app.services.ml_model_manager import MLModelManager

        manager = MLModelManager()

        async def load(path):
            return {"model": path, "metadata": {}}

        monkeypatch.setattr(manager, "_load_model_from_file", load)
        first, second = uuid.uuid4(), uuid.uuid4()
        now = datetime.now(timezone.utc)
        await manager.get_model(second, "/m/b.pkl", None, now, cache_key=f"{second}:{uuid.uuid4()}")
        await manager.get_model(second, "/m/b.pkl", None, now)
        manager.invalidate_model(first)

        assert len(manager._cached_models) == 2

    @pytest.mark.asyncio
    async def test_an_uploaded_version_file_is_downloaded_without_touching_the_model(self, monkeypatch):
        from app.services import ml_model_manager

        download = AsyncMock(return_value="/ml_models/m_file.pkl")
        monkeypatch.setattr(ml_model_manager, "download_model_file", download)
        model_id, file_id = uuid.uuid4(), str(uuid.uuid4())
        version = SimpleNamespace(pkl_file_id=file_id, pkl_file=None)

        path = await ml_model_manager.local_version_file(model_id, version)

        assert path == "/ml_models/m_file.pkl"
        download.assert_awaited_once_with(model_id, file_id)

    @pytest.mark.asyncio
    async def test_a_local_version_file_must_be_inside_the_models_folder(self, monkeypatch, tmp_path):
        from app.services import ml_model_manager

        inside = tmp_path / "v1.pkl"
        inside.write_bytes(b"x")
        monkeypatch.setattr(
            ml_model_manager,
            "resolve_model_path",
            lambda p: str(inside) if p == "ml_models/versions/v1.pkl" else None,
        )

        found = await ml_model_manager.local_version_file(
            uuid.uuid4(), SimpleNamespace(pkl_file_id=None, pkl_file="ml_models/versions/v1.pkl")
        )
        outside = await ml_model_manager.local_version_file(
            uuid.uuid4(), SimpleNamespace(pkl_file_id=None, pkl_file="/etc/passwd")
        )

        assert found == str(inside)
        assert outside is None


class TestLocalFileUsedInPlace:
    """A version whose local file is used in place, not its own copy."""

    def _version(self, path, sha):
        return SimpleNamespace(
            id=uuid.uuid4(), version_number=1, pkl_file=str(path), pkl_file_id=None, file_sha256=sha,
            model_type="linear_regression", features=["a"], target_variable="y", inference_params=None,
            created_at=__import__("datetime").datetime(2026, 1, 1, tzinfo=__import__("datetime").timezone.utc),
        )

    @pytest.mark.asyncio
    async def test_runs_while_the_file_matches_and_goes_stale_with_it(self, monkeypatch, tmp_path):
        import hashlib

        from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import _version_record

        path = tmp_path / "model.pkl"
        path.write_bytes(b"version one")
        version = self._version(path, hashlib.sha256(b"version one").hexdigest())
        monkeypatch.setattr(inference_module, "local_version_file", AsyncMock(return_value=str(path)))
        node = MLModelInferenceNode("ml1", {"id": "ml1", "type": "mlModelInferenceNode", "data": {}}, MagicMock())
        record = _version_record(SimpleNamespace(id=uuid.uuid4(), name="m"), version)

        await node._ensure_version_file(record, version)

        # The file was written after the version: the cached copy is as new as the file.
        assert record.updated_at > version.created_at

    @pytest.mark.asyncio
    async def test_a_replaced_file_is_refused(self, monkeypatch, tmp_path):
        import hashlib

        from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import _version_record

        path = tmp_path / "model.pkl"
        path.write_bytes(b"version two")
        version = self._version(path, hashlib.sha256(b"version one").hexdigest())
        monkeypatch.setattr(inference_module, "local_version_file", AsyncMock(return_value=str(path)))
        node = MLModelInferenceNode("ml1", {"id": "ml1", "type": "mlModelInferenceNode", "data": {}}, MagicMock())
        record = _version_record(SimpleNamespace(id=uuid.uuid4(), name="m"), version)

        with pytest.raises(AppException) as error:
            await node._ensure_version_file(record, version)

        assert "has been replaced since that version was saved" in error.value.error_detail

    @pytest.mark.asyncio
    async def test_a_newer_file_without_a_checksum_runs_with_a_warning(self, monkeypatch, tmp_path):
        from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import _version_record

        path = tmp_path / "model.pkl"
        path.write_bytes(b"anything")
        version = self._version(path, None)
        monkeypatch.setattr(inference_module, "local_version_file", AsyncMock(return_value=str(path)))
        node = MLModelInferenceNode("ml1", {"id": "ml1", "type": "mlModelInferenceNode", "data": {}}, MagicMock())
        record = _version_record(SimpleNamespace(id=uuid.uuid4(), name="m"), version)

        warning = await node._ensure_version_file(record, version)
        assert record.pkl_file == str(path)
        assert "no saved checksum" in warning

        # A file from before the version is the one it was saved with.
        before = version.created_at.timestamp() - 60
        os.utime(path, (before, before))
        assert await node._ensure_version_file(record, version) is None


def test_exported_templates_drop_a_pinned_version():
    """A version id only exists in its own tenant, like the model id."""
    from app.services.template_sanitizer import PER_TENANT_REF_FIELDS

    assert "modelVersionId" in PER_TENANT_REF_FIELDS
