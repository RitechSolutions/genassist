"""How many loaded models a server process keeps in memory for predictions.

Real model files, trained here on synthetic rows, go through the real loader.
"""

import asyncio
import gc
import os
import pickle
import uuid
import weakref
from datetime import datetime, timezone

import numpy as np
import pytest
from pydantic import ValidationError
from sklearn.linear_model import LinearRegression

from app.core.config.settings import ProjectSettings, settings
from app.services import ml_model_manager
from app.services.ml_model_manager import MLModelManager
from tests.unit.ml_training_fixtures import training_sandbox

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
ROWS = np.array([[1.0], [2.0]])


@pytest.fixture
def manager(monkeypatch):
    """The manager is one per process: give each test an empty cache of its own, for 2 models."""
    manager = MLModelManager()
    for name in ("_cached_models", "_loading_locks", "_validated_files"):
        monkeypatch.setattr(manager, name, {})
    monkeypatch.setattr(settings, "ML_MODEL_CACHE_MAX_MODELS", 2)
    return manager


@pytest.fixture
def loads(monkeypatch, manager):
    """The files loaded from disk, in order."""
    seen: list = []

    async def record(pkl_file):
        seen.append(pkl_file)
        return await MLModelManager._load_model_from_file(manager, pkl_file)

    monkeypatch.setattr(manager, "_load_model_from_file", record)
    return seen


@pytest.fixture
def model_file(monkeypatch, tmp_path):
    """Writes a model that predicts its slope times the input."""
    training_sandbox(monkeypatch, tmp_path)
    os.makedirs(ml_model_manager.ML_MODELS_UPLOAD_DIR, exist_ok=True)

    def write(slope: float) -> str:
        path = f"{ml_model_manager.ML_MODELS_UPLOAD_DIR}/{uuid.uuid4()}.pkl"
        model = LinearRegression().fit(ROWS, ROWS[:, 0] * slope)
        with open(path, "wb") as file:
            pickle.dump({"model": model, "metadata": {}, "version": "v2.0"}, file)
        return path

    return write


async def _use(manager, model_id, path, key=None):
    return await manager.get_model(model_id, path, None, NOW, cache_key=key)


@pytest.mark.asyncio
async def test_the_least_recently_used_model_is_dropped(manager, model_file):
    a, b, c = ((uuid.uuid4(), model_file(slope)) for slope in (1, 2, 3))
    await _use(manager, *a)
    await _use(manager, *b)
    await _use(manager, *a)  # b is now the one used longest ago

    await _use(manager, *c)

    assert list(manager._cached_models) == [str(a[0]), str(c[0])]


@pytest.mark.asyncio
async def test_a_dropped_model_loads_again_and_predicts_the_same(manager, model_file, loads):
    a, b, c = ((uuid.uuid4(), model_file(slope)) for slope in (1.7, 2, 3))
    before = (await _use(manager, *a))["model"].predict(ROWS)
    await _use(manager, *b)
    await _use(manager, *c)
    assert str(a[0]) not in manager._cached_models

    after = (await _use(manager, *a))["model"].predict(ROWS)

    np.testing.assert_array_equal(before, after)
    assert loads == [a[1], b[1], c[1], a[1]]


@pytest.mark.asyncio
async def test_a_model_dropped_while_it_predicts_still_answers_then_frees_its_memory(manager, model_file):
    a, b, c = ((uuid.uuid4(), model_file(slope)) for slope in (5, 2, 3))
    started, finish = asyncio.Event(), asyncio.Event()
    in_use = []

    async def predict():
        payload = await _use(manager, *a)
        in_use.append(weakref.ref(payload["model"]))
        started.set()
        await finish.wait()
        return payload["model"].predict(ROWS)

    running = asyncio.create_task(predict())
    await started.wait()
    await _use(manager, *b)
    await _use(manager, *c)
    assert str(a[0]) not in manager._cached_models

    finish.set()

    np.testing.assert_allclose(await running, [5.0, 10.0])
    del running
    gc.collect()
    assert in_use[0]() is None


@pytest.mark.asyncio
async def test_a_pinned_version_counts_as_a_model_of_its_own(manager, model_file):
    model_id, active, pinned = uuid.uuid4(), model_file(1), model_file(2)
    other = (uuid.uuid4(), model_file(3))
    key = f"{model_id}:{uuid.uuid4()}"
    await _use(manager, model_id, active)
    await _use(manager, model_id, pinned, key)
    assert len(manager._cached_models) == 2

    await _use(manager, *other)

    assert list(manager._cached_models) == [key, str(other[0])]


@pytest.mark.asyncio
async def test_a_reloaded_model_replaces_its_own_copy_and_drops_no_other(manager, model_file, loads):
    a, b = ((uuid.uuid4(), model_file(slope)) for slope in (1, 2))
    await _use(manager, *a)
    await _use(manager, *b)

    await manager.get_model(a[0], a[1], None, datetime(2026, 2, 1, tzinfo=timezone.utc))

    assert len(loads) == 3
    assert list(manager._cached_models) == [str(b[0]), str(a[0])]


@pytest.mark.asyncio
async def test_many_loads_at_once_stay_within_the_limit(manager, model_file, loads):
    models = [(uuid.uuid4(), model_file(slope)) for slope in range(1, 7)]

    payloads = await asyncio.gather(*(_use(manager, *model) for model in models for _ in range(3)))

    assert len(manager._cached_models) == 2
    slopes = [round(payload["model"].predict(ROWS)[0], 6) for payload in payloads]
    assert slopes == [float(slope) for slope in range(1, 7) for _ in range(3)]


def test_the_limit_comes_from_the_server_settings(monkeypatch, manager):
    monkeypatch.delenv("ML_MODEL_CACHE_MAX_MODELS", raising=False)
    assert ProjectSettings(_env_file=None).ML_MODEL_CACHE_MAX_MODELS == 20
    monkeypatch.setenv("ML_MODEL_CACHE_MAX_MODELS", "7")
    assert ProjectSettings(_env_file=None).ML_MODEL_CACHE_MAX_MODELS == 7
    monkeypatch.setenv("ML_MODEL_CACHE_MAX_MODELS", "0")
    with pytest.raises(ValidationError):
        ProjectSettings(_env_file=None)
    assert manager.get_cache_stats()["max_cached_models"] == 2


def test_a_dropped_model_loads_again_in_a_later_celery_task(manager, model_file, loads):
    """Each Celery task runs in an event loop of its own, and two branches of a workflow
    can ask for the same model at once."""
    a, b, c = ((uuid.uuid4(), model_file(slope)) for slope in (1, 2, 3))

    async def two_branches():
        return await asyncio.gather(_use(manager, *a), _use(manager, *a))

    async def others():
        await _use(manager, *b)
        await _use(manager, *c)

    asyncio.run(two_branches())
    asyncio.run(others())
    first, second = asyncio.run(two_branches())

    assert first is second
    assert loads == [a[1], b[1], c[1], a[1]]
