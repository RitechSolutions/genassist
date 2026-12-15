"""The template page: who can open a template, who can use it, and the name the new agent gets."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute

from app.api.v1.routes import templates as template_routes
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.enums.template_status_enum import TemplateStatus
from app.schemas.template import TemplateRead
from app.services.template import TemplateService


def _route(path, method):
    return next(
        route
        for route in template_routes.router.routes
        if isinstance(route, APIRoute) and route.path == path and method in route.methods
    )


async def _passes_permission_checks(route, granted):
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(permissions=granted)))
    for depends in route.dependencies:
        dependency = depends.dependency
        if dependency.__qualname__.startswith("permissions."):
            try:
                await dependency(request)
            except AppException:
                return False
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, method, needed",
    [
        ("/{template_id}", "GET", "read:template"),
        ("/{template_id}/install", "POST", "install:template"),
    ],
)
async def test_opening_needs_read_and_using_needs_install(path, method, needed):
    route = _route(path, method)
    other = "install:template" if needed == "read:template" else "read:template"

    assert await _passes_permission_checks(route, [needed])
    assert await _passes_permission_checks(route, ["*"])
    assert not await _passes_permission_checks(route, [other])
    assert not await _passes_permission_checks(route, [])


def _row(status, created_by, *, is_deleted=0):
    return SimpleNamespace(
        id=uuid4(),
        title="Support desk",
        graph={"nodes": [], "edges": []},
        is_deleted=is_deleted,
        status=status,
        created_by=created_by,
    )


def _service(shared_row=None, private_row=None):
    """``shared_row`` is what the master database holds, ``private_row`` what the caller's own database holds."""
    master = AsyncMock()
    master.get_by_id.return_value = shared_row
    repository = AsyncMock()
    repository.get_by_id.return_value = private_row
    service = TemplateService(repository=repository, workflow_service=AsyncMock(), agent_config_service=AsyncMock())

    @asynccontextmanager
    async def master_repo():
        yield master

    service._master_repo = master_repo
    return service


@pytest.fixture(autouse=True)
def no_official_templates(monkeypatch):
    monkeypatch.setattr("app.services.template.get_official_template", lambda template_id: None)


@pytest.mark.asyncio
async def test_an_official_template_opens_for_everyone(monkeypatch):
    template_id = uuid4()
    official = {"id": template_id, "title": "Starter", "graph": {"nodes": [], "edges": []}, "is_official": True}
    monkeypatch.setattr("app.services.template.get_official_template", lambda requested: official)

    read = await _service().get_template(template_id, uuid4())

    assert (read.id, read.is_official) == (template_id, True)


@pytest.mark.asyncio
async def test_an_approved_shared_template_opens_for_everyone():
    shared = _row(TemplateStatus.APPROVED, created_by=uuid4())

    read = await _service(shared_row=shared).get_template(shared.id, uuid4())

    assert (read.id, read.is_global) == (shared.id, True)


@pytest.mark.asyncio
async def test_the_callers_own_private_template_opens():
    user = uuid4()
    own = _row(TemplateStatus.PRIVATE, created_by=user)

    read = await _service(private_row=own).get_template(own.id, user)

    assert (read.id, read.is_global, read.is_official) == (own.id, False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [TemplateStatus.PENDING, TemplateStatus.REJECTED])
async def test_a_shared_copy_waiting_for_review_or_rejected_is_not_found(status):
    # In the master scope the caller's own database is the master database, so the copy is found twice.
    user = uuid4()
    copy = _row(status, created_by=user)
    service = _service(shared_row=copy, private_row=copy)

    with pytest.raises(AppException) as exc:
        await service.get_template(copy.id, user)

    assert (exc.value.status_code, exc.value.error_key) == (404, ErrorKey.TEMPLATE_NOT_FOUND)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [None, _row(TemplateStatus.PRIVATE, created_by=uuid4())],
    ids=["missing", "someone else's"],
)
async def test_a_template_the_caller_cant_see_is_not_found(row):
    with pytest.raises(AppException) as exc:
        await _service(private_row=row).get_template(row.id if row else uuid4(), uuid4())

    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_a_deleted_template_is_not_found():
    user = uuid4()
    deleted = _row(TemplateStatus.PRIVATE, created_by=user, is_deleted=1)

    with pytest.raises(AppException) as exc:
        await _service(private_row=deleted).get_template(deleted.id, user)

    assert exc.value.status_code == 404


def _installable_service(agent_config=None):
    service = _service()
    template_id = uuid4()
    service.get_template = AsyncMock(
        return_value=TemplateRead(
            id=template_id,
            title="Support desk template",
            graph={"nodes": [], "edges": []},
            agent_config=agent_config,
        )
    )
    service.workflow_service.create.return_value = SimpleNamespace(id=uuid4())
    service.agent_config_service.create.return_value = SimpleNamespace(id=uuid4())
    return service, template_id


@pytest.mark.asyncio
async def test_the_new_agent_and_its_workflow_take_the_name_typed_in_the_prompt():
    service, template_id = _installable_service()

    await service.install(template_id, "  Billing desk  ", uuid4())

    agent = service.agent_config_service.create.call_args.args[0]
    workflow = service.workflow_service.create.call_args.args[0]
    assert (agent.name, workflow.name) == ("Billing desk", "Billing desk Workflow")
    assert agent.is_active is False


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, "", "   "])
async def test_without_a_name_the_agent_is_named_after_the_template(name):
    service, template_id = _installable_service()

    await service.install(template_id, name, uuid4())

    assert service.agent_config_service.create.call_args.args[0].name == "Support desk template"


@pytest.mark.asyncio
async def test_a_copy_waiting_for_review_cannot_be_used():
    user = uuid4()
    copy = _row(TemplateStatus.PENDING, created_by=user)
    service = _service(shared_row=copy, private_row=copy)

    with pytest.raises(AppException) as exc:
        await service.install(copy.id, "Billing desk", user)

    assert exc.value.status_code == 404
    service.workflow_service.create.assert_not_awaited()
    service.agent_config_service.create.assert_not_awaited()
