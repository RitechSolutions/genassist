"""Every signed-in user reads which features are on; only admins list or manage flags (GEN-145)."""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from starlette.routing import Match

from app.api.v1.routes import feature_flags as flag_routes
from app.auth.dependencies import auth, require_user_session
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.permissions.constants import ADMIN_ONLY_PERMISSIONS, Permissions as P
from app.db.models.feature_flag import FeatureFlagModel
from app.repositories.feature_flag import FeatureFlagRepository
from app.services.feature_flag import FeatureFlagService

ADMIN_ROUTES = {
    ("GET", ""): P.FeatureFlag.READ,
    ("GET", "/{flag_id}"): P.FeatureFlag.READ,
    ("POST", ""): P.FeatureFlag.CREATE,
    ("PATCH", "/{flag_id}"): P.FeatureFlag.UPDATE,
    ("DELETE", "/{flag_id}"): P.FeatureFlag.DELETE,
}


def _routes():
    return {
        (method, route.path): [depends.dependency for depends in route.dependencies]
        for route in flag_routes.router.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }


def test_states_need_a_signed_in_user_session():
    assert _routes()[("GET", "/states")] == [auth, require_user_session]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state, allowed",
    [
        (SimpleNamespace(user=object()), True),
        (SimpleNamespace(api_key=object()), False),
        (SimpleNamespace(user=object(), api_key=object()), False),
        (SimpleNamespace(), False),
    ],
)
async def test_only_a_signed_in_user_session_passes_not_an_api_key(state, allowed):
    request = SimpleNamespace(state=state)
    if allowed:
        await require_user_session(request)
        return
    with pytest.raises(AppException) as exc:
        await require_user_session(request)
    assert exc.value.status_code == 403
    assert exc.value.error_key == ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE


def test_listing_and_managing_flags_keep_their_admin_only_permission():
    routes = _routes()
    assert routes.keys() == ADMIN_ROUTES.keys() | {("GET", "/states")}
    for key, permission in ADMIN_ROUTES.items():
        first, *guards = routes[key]
        granted = [p for guard in guards for p in inspect.getclosurevars(guard).nonlocals["permissions"]]
        assert first is auth and granted == [permission], key
        assert permission in ADMIN_ONLY_PERMISSIONS, key


def test_a_states_request_is_not_read_as_a_flag_id():
    scope = {"type": "http", "method": "GET", "path": "/states", "root_path": ""}
    route = next(r for r in flag_routes.router.routes if r.matches(scope)[0] == Match.FULL)
    assert route.endpoint is flag_routes.list_feature_flag_states


@pytest.mark.asyncio
async def test_states_carry_the_key_value_and_switch_but_not_the_id_or_description():
    repo = AsyncMock(spec=FeatureFlagRepository)
    repo.get_all.return_value = [
        FeatureFlagModel(id=uuid4(), key="feature.templateMarketplace", val="true",
                         description="Template Marketplace", is_active=1),
        FeatureFlagModel(id=uuid4(), key="workflow.mlRedesign", val="false",
                         description="ML redesign", is_active=0),
    ]

    states = await FeatureFlagService(repo=repo).get_states()

    assert [state.model_dump() for state in states] == [
        {"key": "feature.templateMarketplace", "val": "true", "is_active": 1},
        {"key": "workflow.mlRedesign", "val": "false", "is_active": 0},
    ]
