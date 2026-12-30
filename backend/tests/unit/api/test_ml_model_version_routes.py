"""GET /ml-models/{id}/versions and /ml-models/{id}/versions/{version_id}.

Calls the route functions with the real services on a throwaway Postgres
database (see test_ml_model_versions_service). Synthetic models only.
"""

import os
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app.api.v1.routes.ml_models import (
    get_ml_model,
    get_ml_model_validation_rows,
    get_ml_model_version,
    list_ml_model_versions,
    router,
)
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.model_validator import ML_MODELS_DIR
from app.modules.workflow.engine.nodes.ml import validation_rows
from app.schemas.ml_model import MLModelRead, MLModelUpdate
from app.services.ml_model_versions import VersionOrigin
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    SHA,
    _create,
    _services,
    database_url,
    no_file_reads,
    sessions,
)


async def _model_with_two_versions(session):
    service, versions = _services(session)
    model = await service.create(_create(), training_metrics={"r2": 0.8})
    model = await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": 1}}))
    await session.commit()
    return service, versions, model


@pytest.mark.asyncio
async def test_lists_versions_newest_first_with_the_active_one_marked(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert [(v.version_number, v.stage) for v in listed] == [(2, "active"), (1, "retired")]
    newest, oldest = listed
    assert newest.id == model.active_version_id
    assert (newest.source, newest.score_status, newest.training_metrics) == ("edit", "scored", {"r2": 0.8})
    assert newest.inference_params == {"feature_defaults": {"a": 1}}
    assert oldest.inference_params is None
    assert (oldest.file_sha256, oldest.model_type.value) == (SHA, "linear_regression")


@pytest.mark.asyncio
async def test_reads_one_version(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        oldest = (await list_ml_model_versions(model.id, service=service, versions=versions))[-1]
        read = await get_ml_model_version(model.id, oldest.id, service=service, versions=versions)

    assert read == oldest


@pytest.mark.asyncio
async def test_a_candidate_that_is_not_active_reads_as_candidate(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        v2, v1 = await list_ml_model_versions(model.id, service=service, versions=versions)
        await versions.activate(model.id, v1.id)
        # A version made Active and then replaced again is kept as a candidate, not retired.
        (await versions.repository.get_for_model(model.id, v2.id)).stage = "candidate"
        await session.commit()
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert [(v.version_number, v.stage) for v in listed] == [(2, "candidate"), (1, "active")]


@pytest.mark.asyncio
async def test_the_model_read_names_its_active_version(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        read = MLModelRead.model_validate(await get_ml_model(model.id, service=service))
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert read.active_version_id == listed[0].id


@pytest.mark.asyncio
async def test_a_version_of_another_model_is_not_found(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        other = await service.create(_create())
        (other_version,) = await list_ml_model_versions(other.id, service=service, versions=versions)
        with pytest.raises(AppException) as error:
            await get_ml_model_version(model.id, other_version.id, service=service, versions=versions)
    assert error.value.error_key is ErrorKey.ML_MODEL_VERSION_NOT_FOUND
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_a_deleted_or_unknown_model_has_no_versions_to_read(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        await service.repository.delete(model.id)
        await session.commit()
        for model_id in (model.id, uuid.uuid4()):
            with pytest.raises(AppException) as error:
                await list_ml_model_versions(model_id, service=service, versions=versions)
            assert error.value.error_key is ErrorKey.ML_MODEL_NOT_FOUND
            assert error.value.status_code == 404
        with pytest.raises(AppException) as error:
            await get_ml_model_version(model.id, uuid.uuid4(), service=service, versions=versions)
        assert (error.value.error_key, error.value.status_code) == (ErrorKey.ML_MODEL_NOT_FOUND, 404)


# -- File names ----------------------------------------------------------------


async def _uploaded(session, name):
    from app.db.models.file import FileModel

    record = FileModel(name=name, path=f"ml_models/{uuid.uuid4().hex}", storage_path="/data", storage_provider="local")
    session.add(record)
    await session.flush()
    return record


@pytest.mark.asyncio
async def test_each_version_names_its_uploaded_file_also_after_the_file_is_deleted(sessions):
    async with sessions() as session:
        service, versions = _services(session)
        first, second = await _uploaded(session, "first.pkl"), await _uploaded(session, "second.pkl")
        model = await service.create(_create(pkl_file_id=str(first.id)))
        await service.update(model.id, MLModelUpdate(pkl_file_id=str(second.id)))
        first.is_deleted = 1
        await session.commit()
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)
        oldest = await get_ml_model_version(model.id, listed[-1].id, service=service, versions=versions)

    assert [v.file_name for v in listed] == ["second.pkl", "first.pkl"]
    assert oldest.file_name == "first.pkl"


@pytest.mark.asyncio
async def test_a_version_whose_file_has_no_record_has_no_file_name(sessions):
    async with sessions() as session:
        service, versions = _services(session)
        model = await service.create(_create())
        not_an_id = await service.create(_create())
        (await versions.list_versions(not_an_id.id))[0].pkl_file_id = "not-a-file-id"
        await session.commit()
        (unknown,) = await list_ml_model_versions(model.id, service=service, versions=versions)
        (malformed,) = await list_ml_model_versions(not_an_id.id, service=service, versions=versions)

    assert (unknown.file_name, malformed.file_name) == (None, None)


@pytest.mark.asyncio
async def test_a_local_file_has_its_registered_name_not_its_copys(sessions, no_file_reads):
    (no_file_reads["local"] / "synthetic.pkl").write_bytes(b"model")
    async with sessions() as session:
        service, versions = _services(session)
        model = await service.create(
            _create(pkl_file_id=None, pkl_file=os.path.join(ML_MODELS_DIR, "synthetic.pkl"))
        )
        await session.commit()
        (read,) = await list_ml_model_versions(model.id, service=service, versions=versions)
        assert read.file_name == "synthetic.pkl"
        assert not read.pkl_file.endswith("synthetic.pkl")

        # A copy from before its original path was recorded: the random name isn't shown.
        (await versions.list_versions(model.id))[0].source_pkl_file = None
        await session.commit()
        (read,) = await list_ml_model_versions(model.id, service=service, versions=versions)
    assert read.file_name is None


@pytest.mark.asyncio
async def test_a_migrated_local_file_keeps_its_own_name(sessions):
    async with sessions() as session:
        service, versions = _services(session)
        model = await service.create(_create())
        (version,) = await versions.list_versions(model.id)
        version.pkl_file_id, version.pkl_file = None, os.path.join(ML_MODELS_DIR, "older.pkl")
        await session.commit()
        (read,) = await list_ml_model_versions(model.id, service=service, versions=versions)
    assert read.file_name == "older.pkl"


# -- Promote, Roll back and the history (GEN-85) -------------------------------


def _promote_routes(monkeypatch):
    """The routes with the model cache replaced, so its clearing can be seen."""
    from unittest.mock import MagicMock

    from app.api.v1.routes import ml_models as routes

    manager = MagicMock()
    monkeypatch.setattr(routes, "get_ml_model_manager", lambda: manager)
    return routes, manager


async def _model_with_a_candidate(session, features=("a", "b")):
    service, versions = _services(session)
    model = await service.create(_create())
    candidate = await service.register_candidate(
        model.id,
        MLModelUpdate(features=list(features), target_variable="y", pkl_file_id=str(uuid.uuid4()), pkl_file=None),
        VersionOrigin(source="training"),
    )
    await session.commit()
    return service, versions, model, candidate


@pytest.mark.asyncio
async def test_promote_makes_the_candidate_active_and_the_list_says_who_and_when(sessions, monkeypatch):
    from app.auth.utils import socket_user_id
    from app.schemas.ml_model import MLModelVersionPromote

    routes, manager = _promote_routes(monkeypatch)
    user = uuid.uuid4()
    async with sessions() as session:
        service, versions, model, candidate = await _model_with_a_candidate(session)
        token = socket_user_id.set(user)
        try:
            entry = await routes.promote_ml_model_version(
                model.id, candidate.id, MLModelVersionPromote(reason="better scores"),
                service=service, versions=versions,
            )
            await session.commit()
        finally:
            socket_user_id.reset(token)
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)
        history = await routes.list_ml_model_promotions(model.id, service=service, versions=versions)

    assert (entry.action, entry.from_version_number, entry.to_version_number) == ("promote", 1, 2)
    assert (entry.reason, entry.created_by) == ("better scores", user)
    manager.invalidate_model.assert_called_once_with(model.id)
    v2, v1 = listed
    assert (v2.stage, v2.promoted_by, v2.promoted_at) == ("active", user, entry.created_at)
    assert (v1.stage, v1.promoted_by) == ("retired", None)
    # Newest first: the promotion, then the upload that made v1 Active.
    assert history[0] == entry
    assert [(e.action, e.to_version_number, e.from_version_number) for e in history] == [
        ("promote", 2, 1), ("upload", 1, None)
    ]


@pytest.mark.asyncio
async def test_roll_back_returns_to_a_retired_version_and_is_listed_first(sessions, monkeypatch):
    from app.schemas.ml_model import MLModelVersionPromote

    routes, _ = _promote_routes(monkeypatch)
    async with sessions() as session:
        service, versions, model, candidate = await _model_with_a_candidate(session)
        v1_id = model.active_version_id
        await routes.promote_ml_model_version(
            model.id, candidate.id, MLModelVersionPromote(), service=service, versions=versions
        )
        await session.commit()
        back = await routes.roll_back_ml_model_version(
            model.id, v1_id, MLModelVersionPromote(reason="v2 drifted"), service=service, versions=versions
        )
        await session.commit()
        history = await routes.list_ml_model_promotions(model.id, service=service, versions=versions)
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert (back.action, back.from_version_number, back.to_version_number) == ("roll_back", 2, 1)
    assert [(e.action, e.to_version_number) for e in history] == [("roll_back", 1), ("promote", 2), ("upload", 1)]
    assert [(v.version_number, v.stage) for v in listed] == [(2, "retired"), (1, "active")]
    # v2 was Active before it was retired, so the list offers Roll back on it.
    assert [(v.version_number, v.has_been_active) for v in listed] == [(2, True), (1, True)]


@pytest.mark.asyncio
async def test_a_candidate_that_never_went_live_is_listed_as_never_active(sessions, monkeypatch):
    routes, _ = _promote_routes(monkeypatch)
    async with sessions() as session:
        service, versions, model, candidate = await _model_with_a_candidate(session)
        await versions.retire(model.id, candidate.id)
        await session.commit()
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)
        one = await get_ml_model_version(model.id, candidate.id, service=service, versions=versions)

    assert [(v.version_number, v.stage, v.has_been_active) for v in listed] == [
        (2, "retired", False), (1, "active", True)
    ]
    assert one.has_been_active is False


@pytest.mark.asyncio
async def test_different_inputs_answer_409_until_confirmed(sessions, monkeypatch):
    from app.schemas.ml_model import MLModelVersionPromote

    routes, manager = _promote_routes(monkeypatch)
    async with sessions() as session:
        service, versions, model, candidate = await _model_with_a_candidate(session, features=("a", "c"))
        model_id, candidate_id = model.id, candidate.id
        with pytest.raises(AppException) as error:
            await routes.promote_ml_model_version(
                model_id, candidate_id, MLModelVersionPromote(), service=service, versions=versions
            )
        await session.rollback()
        manager.invalidate_model.assert_not_called()
        entry = await routes.promote_ml_model_version(
            model_id, candidate_id, MLModelVersionPromote(confirm=True), service=service, versions=versions
        )

    assert (error.value.error_key, error.value.status_code) == (ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER, 409)
    assert error.value.error_detail == "v2 adds c; drops b."
    assert entry.to_version_id == candidate_id


def test_promote_and_roll_back_need_the_promote_check_and_history_is_read_only():
    from app.api.v1.routes import ml_models as routes
    from app.auth.ml_promote import require_promote_permission

    by_path = {}
    for route in routes.router.routes:
        by_path.setdefault(route.path, set()).update(route.methods)
        if route.path.endswith(("/promote", "/roll-back")) and "/versions/" in route.path:
            calls = [d.dependency for d in route.dependencies]
            assert require_promote_permission in calls
    assert by_path["/{ml_model_id}/promotions"] == {"GET"}
    assert not any("promotions/" in path for path in by_path)


@pytest.mark.asyncio
async def test_promoting_after_a_settings_edit_lists_the_edit_as_based_on_the_promoted_version(
    sessions, monkeypatch
):
    from app.schemas.ml_model import MLModelVersionPromote

    routes, _ = _promote_routes(monkeypatch)
    async with sessions() as session:
        service, versions, model, candidate = await _model_with_a_candidate(session)
        # v3: settings edited on the model after v2 trained.
        await service.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 5}}))
        await session.commit()
        await routes.promote_ml_model_version(
            model.id, candidate.id, MLModelVersionPromote(), service=service, versions=versions
        )
        await session.commit()
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)
        one = await get_ml_model_version(model.id, listed[0].id, service=service, versions=versions)

    # v4 is v2's file and scores with the edited settings, and is what Inference serves.
    assert [(v.version_number, v.stage, v.source, v.based_on_version_number) for v in listed] == [
        (4, "active", "edit", 2), (3, "retired", "edit", 1), (2, "retired", "training", None),
        (1, "retired", "upload", None),
    ]
    assert (listed[0].pkl_file_id, listed[0].inference_params) == (
        candidate.pkl_file_id, {"featureDefaults": {"a": 5}}
    )
    assert one.based_on_version_number == 2


# --- Who created a model and each version, with names ---

class TestCreatorNames:
    def test_a_model_read_carries_its_creator_and_editors_names(self):

        creator, editor = uuid.uuid4(), uuid.uuid4()
        row = SimpleNamespace(
            id=uuid.uuid4(), name="demand", description=None, model_type="xgboost",
            pkl_file=None, pkl_file_id=None, target_variable="y", features=["a"],
            inference_params=None, training_metrics=None, active_version_id=None,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
            created_by=creator, updated_by=editor,
        )
        read = MLModelRead.of(row, {creator: "ana"}, ["note"])
        assert (read.created_by, read.created_by_name) == (creator, "ana")
        # An editor the lookup didn't find keeps the id and has no name.
        assert (read.updated_by, read.updated_by_name) == (editor, None)
        assert read.registration_notices == ["note"]

    @pytest.mark.asyncio
    async def test_user_names_skips_blanks_and_queries_once(self):
        from unittest.mock import AsyncMock, MagicMock
        from app.repositories.ml_models import MLModelsRepository

        user = uuid.uuid4()
        db = MagicMock()
        result = MagicMock()
        result.all.return_value = [SimpleNamespace(id=user, username="ana")]
        db.execute = AsyncMock(return_value=result)
        repository = MLModelsRepository(db)

        assert await repository.user_names([None, None]) == {}
        db.execute.assert_not_awaited()
        assert await repository.user_names([user, user, None]) == {user: "ana"}
        db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_model_and_its_versions_name_who_created_them(sessions):
    import sqlalchemy as sa
    from app.auth.utils import run_as_user

    user, user_type = uuid.uuid4(), uuid.uuid4()
    name = f"builder-{user.hex[:8]}"
    async with sessions() as session:
        await session.execute(
            sa.text("INSERT INTO user_types (id, name, is_deleted) VALUES (:id, :name, 0)"),
            {"id": user_type, "name": f"type-{user_type.hex[:8]}"},
        )
        await session.execute(
            sa.text(
                "INSERT INTO users (id, username, email, hashed_password, user_type_id, is_active, is_deleted) "
                "VALUES (:id, :name, :email, 'x', :type, 1, 0)"
            ),
            {"id": user, "name": name, "email": f"{name}@example.com", "type": user_type},
        )
        await session.commit()
        # As a training job writes them: no request, the job's user set.
        with run_as_user(user):
            service, versions, model = await _model_with_two_versions(session)
        read = await get_ml_model(model.id, service=service)
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert (read.created_by, read.created_by_name) == (user, name)
    assert (read.updated_by, read.updated_by_name) == (user, name)
    assert [(v.created_by, v.created_by_name) for v in listed] == [(user, name), (user, name)]


@pytest.mark.asyncio
@pytest.mark.parametrize("removal", ["is_active = 0", "is_deleted = 1"], ids=["deactivated", "deleted"])
async def test_a_removed_creator_keeps_their_name(sessions, removal):
    import sqlalchemy as sa
    from app.auth.utils import run_as_user

    user, user_type = uuid.uuid4(), uuid.uuid4()
    name = f"gone-{user.hex[:8]}"
    async with sessions() as session:
        await session.execute(
            sa.text("INSERT INTO user_types (id, name, is_deleted) VALUES (:id, :name, 0)"),
            {"id": user_type, "name": f"type-{user_type.hex[:8]}"},
        )
        await session.execute(
            sa.text(
                "INSERT INTO users (id, username, email, hashed_password, user_type_id, is_active, is_deleted) "
                "VALUES (:id, :name, :email, 'x', :type, 1, 0)"
            ),
            {"id": user, "name": name, "email": f"{name}@example.com", "type": user_type},
        )
        await session.commit()
        with run_as_user(user):
            service, versions, model = await _model_with_two_versions(session)
        await session.execute(sa.text(f"UPDATE users SET {removal} WHERE id = :id"), {"id": user})
        await session.commit()
        read = await get_ml_model(model.id, service=service)
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert (read.created_by_name, read.updated_by_name) == (name, name)
    assert [v.created_by_name for v in listed] == [name, name]


@pytest.mark.asyncio
async def test_reads_the_rows_a_version_was_scored_on_a_page_at_a_time(sessions):
    scored = validation_rows.Scored(np.arange(5), np.arange(5.0), np.arange(5.0) + 0.5)
    rows = validation_rows.build(scored, "cross_validation", pd.Series(np.arange(1, 6)), None, None)
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        v2, v1 = await list_ml_model_versions(model.id, service=service, versions=versions)
        none = await get_ml_model_validation_rows(model.id, v2.id, 0, 1000, service=service, versions=versions)
        await versions.save_validation_rows(v1.id, rows)
        await session.commit()
        page = await get_ml_model_validation_rows(model.id, v1.id, 3, 10, service=service, versions=versions)
        with pytest.raises(AppException) as other_model:
            await get_ml_model_validation_rows(uuid.uuid4(), v1.id, 0, 10, service=service, versions=versions)

    assert (none.scored_by, none.total, none.rows) == (None, 0, [])
    assert (page.scored_by, page.total, page.offset, page.target_variable) == ("cross_validation", 5, 3, "y")
    assert [r.model_dump() for r in page.rows] == [
        {"row": 4, "date": None, "actual": 3.0, "predicted": 3.5},
        {"row": 5, "date": None, "actual": 4.0, "predicted": 4.5},
    ]
    assert other_model.value.status_code == 404


def test_the_rows_need_the_same_permission_as_the_model():
    routes = {route.path: route for route in router.routes if "GET" in route.methods}
    needed = lambda path: [getattr(d.dependency, "__qualname__", "") for d in routes[path].dependencies]  # noqa: E731
    rows, version = (needed(p) for p in (
        "/{ml_model_id}/versions/{version_id}/validation-rows", "/{ml_model_id}/versions/{version_id}"
    ))
    assert len(rows) == 2 and rows == version
