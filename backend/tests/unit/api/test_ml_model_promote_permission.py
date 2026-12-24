"""
GEN-91 (scope item 1.10): putting a candidate live by hand needs its own
permission, promote:ml_model, once the ML redesign switch is on. Admins hold
"*". A scheduled run put live automatically doesn't call the promote route.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Request

from app.api.v1.routes import ml_model_pipeline as routes
from app.core.exceptions.exception_classes import AppException
from app.core.permissions.constants import Permissions as P
from app.core.permissions.constants import get_all_permission_constants


def _request(*, user_permissions=None, api_key_permissions=None) -> Request:
    request = Request({"type": "http", "headers": [], "query_string": b""})
    if user_permissions is not None:
        request.state.user = SimpleNamespace(permissions=user_permissions)
    if api_key_permissions is not None:
        request.state.api_key = SimpleNamespace(permissions=api_key_permissions)
    return request


def _flags(on: bool):
    return SimpleNamespace(is_enabled=AsyncMock(return_value=on))


def test_the_promote_permission_is_its_own_and_synced_to_every_tenant():
    assert P.MlModel.PROMOTE == "promote:ml_model"
    assert P.MlModel.PROMOTE != P.MlModel.UPDATE
    assert P.MlModel.PROMOTE in get_all_permission_constants()


def test_the_promote_route_checks_the_promote_permission():
    route = next(r for r in routes.router.routes if r.path.endswith("/pipeline-runs/{run_id}/promote"))
    calls = [d.dependency for d in route.dependencies]
    assert routes.require_promote_permission in calls


class TestSwitchOn:
    @pytest.mark.asyncio
    async def test_a_user_who_can_edit_models_but_not_promote_is_refused(self):
        flags = _flags(True)
        with pytest.raises(AppException) as exc:
            await routes.require_promote_permission(
                _request(user_permissions=[P.MlModel.READ, P.MlModel.UPDATE, P.MlModel.CREATE]), flags
            )
        assert exc.value.status_code == 403
        flags.is_enabled.assert_awaited_once_with("workflow.mlRedesign")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("granted", [[P.MlModel.READ, P.MlModel.PROMOTE], ["*"]])
    async def test_a_user_with_the_promote_permission_or_an_admin_may_promote(self, granted):
        await routes.require_promote_permission(_request(user_permissions=granted), _flags(True))

    @pytest.mark.asyncio
    async def test_an_api_key_needs_the_promote_permission_too(self):
        with pytest.raises(AppException):
            await routes.require_promote_permission(_request(api_key_permissions=[P.MlModel.UPDATE]), _flags(True))
        await routes.require_promote_permission(_request(api_key_permissions=[P.MlModel.PROMOTE]), _flags(True))


class TestSwitchOff:
    @pytest.mark.asyncio
    async def test_editing_models_is_enough_as_before(self):
        await routes.require_promote_permission(_request(user_permissions=[P.MlModel.UPDATE]), _flags(False))

    @pytest.mark.asyncio
    async def test_the_promote_permission_alone_is_not_enough(self):
        with pytest.raises(AppException) as exc:
            await routes.require_promote_permission(_request(user_permissions=[P.MlModel.PROMOTE]), _flags(False))
        assert exc.value.status_code == 403


class TestReplacingTheFileByEdit:
    """PUT /ml-models/{id}: with the switch on a new file is only a candidate, while
    removing the live file changes what is live, like a promote."""

    def _service(self, **current):
        model = SimpleNamespace(**{"pkl_file_id": None, "pkl_file": None, **current})
        return SimpleNamespace(
            get_by_id=AsyncMock(return_value=model),
            update=AsyncMock(return_value=model),
            update_with_candidate=AsyncMock(return_value=model),
            with_waiting_file=AsyncMock(return_value=None),
        )

    async def _put(self, body: dict, user_permissions, flag_on, service):
        from app.api.v1.routes import ml_models as model_routes
        from app.schemas.ml_model import MLModelUpdate

        # The gate is what's tested; the read schema needs a full model row.
        with patch.object(model_routes, "_model_read", AsyncMock(side_effect=lambda _service, model, _notices=None: model)):
            return await model_routes.update_ml_model(
                ml_model_id=uuid.uuid4(),
                ml_model_update=MLModelUpdate(**body),
                request=_request(user_permissions=user_permissions),
                service=service,
                flags=_flags(flag_on),
            )

    @pytest.mark.asyncio
    async def test_switch_on_a_new_file_is_a_candidate_and_needs_only_update(self):
        service = self._service(pkl_file_id="live-file")
        await self._put({"pkl_file_id": "run-file"}, [P.MlModel.UPDATE], True, service)
        service.update_with_candidate.assert_awaited_once()
        service.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_switch_on_removing_the_live_file_needs_the_promote_permission(self):
        service = self._service(pkl_file_id="live-file")
        with pytest.raises(AppException) as exc:
            await self._put({"pkl_file_id": None}, [P.MlModel.UPDATE], True, service)
        assert exc.value.status_code == 403
        service.update.assert_not_awaited()
        await self._put({"pkl_file_id": None}, [P.MlModel.UPDATE, P.MlModel.PROMOTE], True, service)
        service.update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_switch_on_other_edits_and_the_same_file_sent_back_need_only_update(self):
        service = self._service(pkl_file_id="live-file")
        await self._put({"description": "notes"}, [P.MlModel.UPDATE], True, service)
        await self._put({"pkl_file_id": "live-file", "description": "x"}, [P.MlModel.UPDATE], True, service)
        assert service.update.await_count == 2

    @pytest.mark.asyncio
    async def test_switch_on_a_local_path_ignored_by_the_update_needs_only_update(self):
        # The service drops pkl_file while the uploaded file stays, so nothing goes live.
        service = self._service(pkl_file_id="live-file", pkl_file="ml_models/live.pkl")
        await self._put({"pkl_file": None, "description": "x"}, [P.MlModel.UPDATE], True, service)
        service.update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_switch_on_a_new_local_path_is_a_candidate_too(self):
        service = self._service(pkl_file="ml_models/live.pkl")
        await self._put({"pkl_file": "ml_models/other.pkl"}, [P.MlModel.UPDATE], True, service)
        service.update_with_candidate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_switch_off_a_new_file_needs_only_update_as_before(self):
        service = self._service(pkl_file_id="live-file")
        await self._put({"pkl_file_id": "run-file"}, [P.MlModel.UPDATE], False, service)
        service.get_by_id.assert_not_awaited()
        service.update.assert_awaited_once()
        service.update_with_candidate.assert_not_awaited()


class TestPromoteAccess:
    """The model page asks the server, since only admins can read flags."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "granted, flag_on, allowed, requires",
        [
            ([P.MlModel.UPDATE], True, False, P.MlModel.PROMOTE),
            ([P.MlModel.PROMOTE], True, True, P.MlModel.PROMOTE),
            (["*"], True, True, P.MlModel.PROMOTE),
            ([P.MlModel.UPDATE], False, True, P.MlModel.UPDATE),
            ([P.MlModel.READ], False, False, P.MlModel.UPDATE),
        ],
    )
    async def test_it_answers_for_the_caller(self, granted, flag_on, allowed, requires):
        from app.api.v1.routes import ml_models as model_routes

        assert await model_routes.get_promote_access(_request(user_permissions=granted), _flags(flag_on)) == {
            "allowed": allowed,
            "requires": requires,
        }

    def test_the_access_path_is_not_read_as_a_model_id(self):
        # Two segments, so GET /{ml_model_id} (one segment) never matches it.
        from app.api.v1.routes import ml_models as model_routes

        route = next(r for r in model_routes.router.routes if r.path.endswith("/permissions/promote"))
        assert "GET" in route.methods
        assert route.path.count("/") == 2
