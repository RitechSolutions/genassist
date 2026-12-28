"""Template review: only a platform admin opens a submission waiting for review, and gets its design."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute

from app.api.v1.routes import templates as template_routes
from app.auth.dependencies import auth
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.enums.template_status_enum import TemplateStatus
from app.services.template import TemplateService


def _review_route():
    return next(
        route
        for route in template_routes.router.routes
        if isinstance(route, APIRoute) and route.path == "/review/{template_id}" and "GET" in route.methods
    )


async def _status_after_sign_in(monkeypatch, granted, tenant):
    """What the review route answers a signed-in user with ``granted`` permissions in ``tenant``."""
    monkeypatch.setattr(template_routes, "get_tenant_context", lambda: tenant)
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(permissions=granted)))
    for depends in _review_route().dependencies:
        dependency = depends.dependency
        if dependency is auth:
            continue
        try:
            if dependency.__qualname__.startswith("permissions."):
                await dependency(request)
            else:
                await dependency()
        except AppException as exc:
            return exc.status_code
    return 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "granted, tenant, status",
    [
        (["approve:template"], "master", 200),
        (["*"], "master", 200),
        (["*"], "acme", 403),
        (["approve:template"], "acme", 403),
        (["read:template", "install:template", "publish:template"], "master", 403),
        ([], "master", 403),
    ],
    ids=[
        "platform admin",
        "master admin with every permission",
        "tenant admin",
        "tenant user with the approve permission",
        "master user without the approve permission",
        "master user without permissions",
    ],
)
async def test_only_a_platform_admin_opens_a_submission(monkeypatch, granted, tenant, status):
    assert await _status_after_sign_in(monkeypatch, granted, tenant) == status


def test_the_review_route_checks_sign_in_first():
    assert _review_route().dependencies[0].dependency is auth


def _row(status, *, is_deleted=0, graph=None):
    return SimpleNamespace(
        id=uuid4(),
        title="Support desk",
        description="Answers billing questions",
        graph=graph or {"nodes": [], "edges": []},
        agent_config={"welcome_message": "Hi"},
        is_deleted=is_deleted,
        status=status,
        source_tenant="acme",
        created_by=uuid4(),
    )


def _service(shared_row, private_row=None):
    master = AsyncMock()
    master.get_by_id.return_value = shared_row
    repository = AsyncMock()
    repository.get_locked.return_value = private_row
    service = TemplateService(repository=repository, workflow_service=AsyncMock(), agent_config_service=AsyncMock())

    @asynccontextmanager
    async def master_repo():
        yield master

    service._master_repo = master_repo
    return service


@pytest.mark.asyncio
async def test_a_submission_opens_with_its_design_cleaned_as_install_cleans_it():
    graph = {
        "nodes": [
            {
                "id": "agent",
                "type": "agentNode",
                "data": {"name": "Agent", "providerId": "provider-in-acme", "systemPrompt": "Be brief", "apiKey": "sk-1"},
            }
        ],
        "edges": [],
    }
    submission = _row(TemplateStatus.PENDING, graph=graph)

    read = await _service(submission).get_pending(submission.id)

    assert (read.id, read.publish_status, read.source_tenant) == (submission.id, "pending", "acme")
    assert read.agent_config == {"welcome_message": "Hi"}
    data = read.graph["nodes"][0]["data"]
    assert (data["providerId"], data["systemPrompt"]) == (None, "Be brief")
    assert "apiKey" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        None,
        _row(TemplateStatus.APPROVED),
        _row(TemplateStatus.REJECTED),
        _row(TemplateStatus.PRIVATE),
        _row(TemplateStatus.PENDING, is_deleted=1),
    ],
    ids=["missing", "approved", "rejected", "private", "withdrawn"],
)
async def test_only_a_submission_waiting_for_review_opens(row):
    with pytest.raises(AppException) as exc:
        await _service(row).get_pending(row.id if row else uuid4())

    assert (exc.value.status_code, exc.value.error_key) == (404, ErrorKey.TEMPLATE_NOT_FOUND)


UNSHOWABLE_DESIGNS = pytest.mark.parametrize(
    "nodes",
    [
        [{"id": 7, "type": "pythonCodeNode"}],
        [{"type": "pythonCodeNode"}],
        [{"id": "a", "type": "pythonCodeNode"}, {"id": "a", "type": "chatOutputNode"}],
        ["pythonCodeNode"],
    ],
    ids=["number as id", "no id", "shared id", "not a block"],
)


@pytest.mark.asyncio
@UNSHOWABLE_DESIGNS
async def test_a_design_the_review_page_cannot_show_is_not_submitted(nodes):
    template = _row(TemplateStatus.PRIVATE, graph={"nodes": nodes, "edges": []})

    with pytest.raises(AppException) as exc:
        await _service(None, template).publish(template.id, template.created_by)

    assert (exc.value.status_code, exc.value.error_key) == (400, ErrorKey.TEMPLATE_NODE_IDS_INVALID)


@pytest.mark.asyncio
@UNSHOWABLE_DESIGNS
async def test_a_submission_the_review_page_cannot_show_can_only_be_rejected(nodes):
    submission = _row(TemplateStatus.PENDING, graph={"nodes": nodes, "edges": []})
    service = _service(submission)

    with pytest.raises(AppException) as exc:
        await service.approve(submission.id, uuid4())
    assert (exc.value.status_code, exc.value.error_key) == (400, ErrorKey.TEMPLATE_NODE_IDS_INVALID)
    assert submission.status == TemplateStatus.PENDING

    await service.reject(submission.id, uuid4(), "Give each block its own ID")
    assert submission.status == TemplateStatus.REJECTED
