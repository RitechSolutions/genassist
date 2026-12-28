"""Each prediction says which version of the model answered and when.

Runs the Inference node against a throwaway Postgres database with the real schema
(the fixtures of test_ml_model_versions_service); skips when no Postgres is
reachable. Model files are not opened. Synthetic models only.
"""

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.modules.workflow.engine.nodes.ml import ml_model_inference_node as inference_module
from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import _doubt_about_file
from app.modules.workflow.engine.utils import replace_config_vars
from app.modules.workflow.engine.workflow_state import WorkflowState
from app.services.ml_model_manager import MLModelManager
from tests.unit.test_inference_version_pin import (  # noqa: F401  (fixtures)
    _live_then_rolled_back,
    _run,
    _with_candidate,
    manager,
)
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    database_url,
    no_file_reads,
    sessions,
)

ANSWERED_BY = ("model_version", "model_version_id", "predicted_at")


def _answered_by(values):
    return {key: values[key] for key in ANSWERED_BY}


@pytest.mark.asyncio
async def test_names_the_active_version_and_the_time(sessions, no_file_reads, manager, monkeypatch):
    async with sessions() as session:
        models, model, candidate = await _with_candidate(session, manager)
        v1_id = model.active_version_id
        started = datetime.now(timezone.utc) - timedelta(milliseconds=1)
        before = await _run(monkeypatch, models, model.id)
        finished = datetime.now(timezone.utc)
        await models.versions.promote(model.id, candidate.id)
        await session.commit()
        after = await _run(monkeypatch, models, model.id)
        active_id = model.active_version_id

    assert before["prediction"] == [1.0]
    assert (before["model_version"], before["model_version_id"]) == ("v1", str(v1_id))
    predicted_at = datetime.fromisoformat(before["predicted_at"])
    assert predicted_at.utcoffset() == timedelta(0)
    assert started <= predicted_at <= finished
    assert after["prediction"] == [2.0]
    assert (after["model_version"], after["model_version_id"]) == ("v2", str(active_id))


@pytest.mark.asyncio
async def test_names_the_pinned_version_not_the_active_one(sessions, no_file_reads, manager, monkeypatch):
    async with sessions() as session:
        models, model, candidate = await _with_candidate(session, manager)
        await _live_then_rolled_back(session, models, model, candidate)
        pinned = await _run(monkeypatch, models, model.id, candidate.id)
        following = await _run(monkeypatch, models, model.id)

    assert pinned["prediction"] == [2.0]
    assert (pinned["model_version"], pinned["model_version_id"]) == ("v2", str(candidate.id))
    assert following["prediction"] == [1.0]
    assert following["model_version"] == "v1"


@pytest.mark.asyncio
async def test_every_row_of_a_batch_carries_them(sessions, no_file_reads, manager, monkeypatch):
    async with sessions() as session:
        models, model, _ = await _with_candidate(session, manager)
        result = await _run(monkeypatch, models, model.id, inputs={"a": [1, 2, 3], "b": [4, 5, 6]})

    assert len(result["prediction_details"]) == 3
    assert [_answered_by(row) for row in result["prediction_details"]] == [_answered_by(result)] * 3
    # The list existing callers read is unchanged.
    assert result["prediction"] == [1.0, 1.0, 1.0]
    json.dumps(result)


@pytest.mark.asyncio
async def test_a_later_step_can_read_them(sessions, no_file_reads, manager, monkeypatch):
    async with sessions() as session:
        models, model, _ = await _with_candidate(session, manager)
        result = await _run(monkeypatch, models, model.id, inputs={"a": [1, 2], "b": [3, 4]})

    config = {
        "whole": "{{node_outputs.ml1.model_version}} at {{node_outputs.ml1.predicted_at}}",
        "row": "{{node_outputs.ml1.prediction_details[1].model_version}} at {{node_outputs.ml1.prediction_details[1].predicted_at}}",
    }
    state = WorkflowState(workflow={"nodes": [], "edges": []}, thread_id="t")
    state.set_node_output("ml1", result)
    resolved, _ = replace_config_vars(config=config, state=state, source_output=result)

    assert resolved["whole"] == f"v1 at {result['predicted_at']}"
    assert resolved["row"] == f"v1 at {result['predicted_at']}"


@pytest.mark.asyncio
async def test_a_version_that_cannot_be_read_does_not_stop_the_prediction(
    sessions, no_file_reads, manager, monkeypatch, caplog
):
    async with sessions() as session:
        models, model, _ = await _with_candidate(session, manager)

        async def failing_read(model_id, version_id):
            await session.execute(text("SELECT 1 / 0"))

        monkeypatch.setattr(models.versions.repository, "get_for_model", failing_read)
        result = await _run(monkeypatch, models, model.id)
        # The failed statement is undone alone: the run's transaction still works.
        assert (await session.execute(text("SELECT 1"))).scalar_one() == 1

    assert result["prediction"] == [1.0]
    assert result["model_version"] is None and result["model_version_id"] is None
    assert result["predicted_at"]
    assert "won't name it" in caplog.text


@pytest.mark.asyncio
async def test_a_promote_during_the_download_does_not_mix_versions(sessions, no_file_reads, manager, monkeypatch):
    """Recording the downloaded file refreshes the model row, which then holds v2."""
    async with sessions() as session:
        models, model, candidate = await _with_candidate(
            session, manager, inference_params={"featureDefaults": {"b": 5}}
        )
        v1_id, v1_file = model.active_version_id, str(model.pkl_file_id)

        async def promoted_meanwhile(record, service):
            await models.versions.promote(model.id, candidate.id)
            await session.commit()
            await models.record_local_pkl_file(model.id, "/ml_models/v1.pkl")
            return "/ml_models/v1.pkl"

        monkeypatch.setattr(inference_module, "local_model_file", promoted_meanwhile)
        result = await _run(monkeypatch, models, model.id)

    assert result["prediction"] == [1.0]
    assert (result["model_version"], result["model_version_id"]) == ("v1", str(v1_id))
    assert result["defaults_applied"] == []
    assert str(manager.calls[-1]["pkl_file_id"]) == v1_file


class TestAFileUsedInPlace:
    """A version whose local file is used in place is named only when the loaded file is its own."""

    SAVED = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def _version(self, checksum):
        return SimpleNamespace(pkl_file_id=None, file_sha256=checksum, created_at=self.SAVED)

    def test_with_a_checksum_only_the_content_counts(self):
        later = self.SAVED + timedelta(days=1)
        assert _doubt_about_file(self._version("one"), {"sha256": "one", "changed_at": later}) is None
        assert "has changed" in _doubt_about_file(self._version("one"), {"sha256": "two", "changed_at": self.SAVED})

    def test_without_a_checksum_a_newer_file_cannot_be_confirmed(self):
        for days, doubted in ((-1, False), (1, True)):
            file = {"sha256": "any", "changed_at": self.SAVED + timedelta(days=days)}
            doubt = _doubt_about_file(self._version(None), file)
            assert bool(doubt) is doubted
            assert "has changed" not in (doubt or "")

    @pytest.mark.asyncio
    async def test_a_replaced_file_answers_without_a_version_and_says_so(
        self, sessions, no_file_reads, manager, monkeypatch
    ):
        async with sessions() as session:
            models, model, _ = await _with_candidate(session, manager)
            monkeypatch.setattr(inference_module, "_doubt_about_file", lambda version, file: "has changed")
            result = await _run(monkeypatch, models, model.id)

        assert result["prediction"] == [1.0]
        assert result["model_version"] is None
        assert result["prediction_details"][0]["model_version"] is None
        assert any("doesn't say which version" in warning for warning in result["warnings"])


class TestTheFileNamedIsTheFileUsed:
    """A run that read the model just before a promote must not be answered by the
    promoted version's cached file while it names the earlier version."""

    @pytest.fixture
    def models(self, monkeypatch):
        manager = MLModelManager()
        for name in ("_cached_models", "_loading_locks", "_validated_files"):
            monkeypatch.setattr(manager, name, {})
        self.loads = []

        async def load(path):
            self.loads.append(path)
            return {"model": path, "metadata": {}}

        monkeypatch.setattr(manager, "_load_model_from_file", load)
        return manager

    @pytest.mark.asyncio
    @pytest.mark.parametrize("file_ids", [("file-1", "file-2"), (None, None), (None, "file-2")])
    async def test_an_earlier_read_gets_its_own_file(self, models, file_ids):
        model_id, now = uuid.uuid4(), datetime.now(timezone.utc)
        earlier = now - timedelta(seconds=1)
        promoted = await models.get_model(model_id, "/m/v2.pkl", file_ids[1], now)
        late = await models.get_model(model_id, "/m/v1.pkl", file_ids[0], earlier)
        following = await models.get_model(model_id, "/m/v2.pkl", file_ids[1], now)

        assert promoted["model"] == following["model"] == "/m/v2.pkl"
        assert late["model"] == "/m/v1.pkl"

    @pytest.mark.asyncio
    async def test_the_same_file_is_loaded_once(self, models):
        model_id, now = uuid.uuid4(), datetime.now(timezone.utc)
        await models.get_model(model_id, "/m/a.pkl", "file-1", now)
        await models.get_model(model_id, "/m/other-copy.pkl", "file-1", now)

        assert self.loads == ["/m/a.pkl"]

    @pytest.mark.asyncio
    async def test_a_cached_copy_tells_what_its_file_was_when_loaded(self, models, tmp_path):
        """The file is replaced on disk while the loaded one goes on answering."""
        path = tmp_path / "model.pkl"
        path.write_bytes(b"version one")
        model_id, now = uuid.uuid4(), datetime.now(timezone.utc)
        await models.get_model(model_id, str(path), None, now)
        path.write_bytes(b"another training")
        cached = await models.get_model(model_id, str(path), None, now)

        assert self.loads == [str(path)]
        assert cached["source_file"]["sha256"] == hashlib.sha256(b"version one").hexdigest()
