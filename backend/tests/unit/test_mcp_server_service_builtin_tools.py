"""Saving an MCP server with built-in tools: the four rules, checked on the state after the save"""

from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette_context import context, request_cycle_context

from app.auth.dependencies import _set_user_context
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.schemas.mcp_server import MCPServerCreate, MCPServerUpdate
from app.services.mcp_server import MCPServerService

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
API_KEY = "test-" + "k" * 40
DASHBOARD = ["read:dashboard", "write:mcp_server"]
NO_DASHBOARD = ["write:mcp_server"]
BOTH = ["read:dashboard", "read:conversation"]
CONVERSATION = ["read:conversation"]
NO_ACCESS_DETAIL = "You do not have access to these built-in tools"


def _workflow_link(tool_name):
    return SimpleNamespace(
        id=uuid4(),
        mcp_server_id=uuid4(),
        workflow_id=uuid4(),
        tool_name=tool_name,
        tool_description="A workflow tool",
        created_at=NOW,
        updated_at=NOW,
    )


def _server(builtin_tools=(), tool_names=()):
    return SimpleNamespace(
        id=uuid4(),
        name="Stats",
        auth_type="api_key",
        auth_values={},
        workflows=[_workflow_link(name) for name in tool_names],
        builtin_tools=list(builtin_tools),
        description=None,
        is_active=1,
        is_deleted=0,
        user_id=uuid4(),
        created_at=NOW,
        updated_at=NOW,
    )


class FakeRepo:
    def __init__(self, existing=None):
        self.existing = existing
        self.created = None
        self.updated = None

    async def get_by_name(self, name, user_id):
        return None

    async def get_by_id(self, mcp_server_id, user_id=None):
        return self.existing

    async def create(self, **kwargs):
        self.created = kwargs
        server = _server(kwargs.get("builtin_tools") or [])
        server.workflows = [_workflow_link(wf["tool_name"]) for wf in kwargs.get("workflows") or []]
        return server

    async def update(self, **kwargs):
        self.updated = kwargs
        return self.existing


class FakeWorkflows:
    async def get_by_ids(self, ids):
        return [SimpleNamespace(id=workflow_id, user_id=None) for workflow_id in ids]

    async def get_by_id(self, workflow_id):
        return SimpleNamespace(nodes=[], edges=[])


class FakeUsers:
    def __init__(self, permissions=None):
        self.permissions = permissions
        self.calls = 0

    async def get_by_id_for_auth(self, user_id):
        self.calls += 1
        return SimpleNamespace(
            permissions=context["user_permissions"] if self.permissions is None else self.permissions
        )


def _service(repo, owner=None):
    return MCPServerService(repo, FakeWorkflows(), FakeUsers(owner))


@contextmanager
def caller(permissions):
    with request_cycle_context():
        _set_user_context(
            SimpleNamespace(id=uuid4(), roles=[], operator=None, group_id=None, permissions=permissions),
            [],
        )
        yield


def _create(builtin_tools=None, tool_names=()):
    payload = {
        "name": "Stats",
        "api_key": API_KEY,
        "workflows": [
            {"workflow_id": str(uuid4()), "tool_name": name, "tool_description": "A workflow tool"}
            for name in tool_names
        ],
    }
    if builtin_tools is not None:
        payload["builtin_tools"] = builtin_tools
    return MCPServerCreate(**payload)


async def _refusal(call):
    with pytest.raises(AppException) as raised:
        await call
    return raised.value.status_code, raised.value.error_key, raised.value.error_detail


@pytest.mark.asyncio
async def test_a_server_can_be_created_with_only_built_in_tools():
    repo = FakeRepo()
    with caller(DASHBOARD):
        response = await _service(repo).create(_create(["analytics"]))
    assert repo.created["builtin_tools"] == ["analytics"]
    assert repo.created["workflows"] == []
    assert response.builtin_tools == ["analytics"]


@pytest.mark.asyncio
async def test_a_server_needs_a_workflow_or_a_built_in_tool():
    with caller(DASHBOARD):
        refusal = await _refusal(_service(FakeRepo()).create(_create()))
    assert refusal == (400, ErrorKey.MCP_SERVER_CONFIG_INVALID, "At least one workflow or built-in tool is required")


@pytest.mark.asyncio
async def test_an_owner_who_holds_none_of_a_groups_permissions_cannot_turn_it_on():
    with caller(NO_DASHBOARD):
        refusal = await _refusal(_service(FakeRepo()).create(_create(["analytics"])))
    assert refusal == (403, ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, NO_ACCESS_DETAIL)


@pytest.mark.asyncio
async def test_a_workflow_tool_cannot_take_a_built_in_name_while_its_group_is_on():
    with caller(DASHBOARD):
        refusal = await _refusal(
            _service(FakeRepo()).create(_create(["analytics"], ["get_topics"]))
        )
        repo = FakeRepo()
        await _service(repo).create(_create(tool_names=["get_topics"]))
    assert refusal == (
        400,
        ErrorKey.MCP_SERVER_CONFIG_INVALID,
        "Tool name 'get_topics' is taken by a built-in tool. Rename the workflow tool",
    )
    assert repo.created["builtin_tools"] == []


@pytest.mark.asyncio
async def test_an_unknown_group_is_refused():
    with caller(DASHBOARD):
        refusal = await _refusal(_service(FakeRepo()).create(_create(["reports"])))
    assert refusal == (400, ErrorKey.MCP_SERVER_CONFIG_INVALID, "Unknown built-in tools: reports")


@pytest.mark.asyncio
async def test_update_rules_read_the_state_after_the_save():
    workflow_only = FakeRepo(_server(tool_names=["summarise"]))
    analytics_and_workflow = FakeRepo(_server(["analytics"], ["summarise"]))
    analytics_only = FakeRepo(_server(["analytics"]))
    with caller(DASHBOARD):
        no_tools = await _refusal(
            _service(workflow_only).update(uuid4(), MCPServerUpdate(workflows=[]))
        )
        await _service(analytics_and_workflow).update(uuid4(), MCPServerUpdate(workflows=[]))
        nothing_left = await _refusal(
            _service(analytics_only).update(uuid4(), MCPServerUpdate(builtin_tools=[]))
        )
    expected = (400, ErrorKey.MCP_SERVER_CONFIG_INVALID, "At least one workflow or built-in tool is required")
    assert no_tools == expected and nothing_left == expected
    assert workflow_only.updated is None and analytics_only.updated is None
    assert analytics_and_workflow.updated["workflows"] == []


@pytest.mark.asyncio
async def test_a_caller_without_dashboard_access_cannot_change_a_server_that_has_built_in_tools():
    with caller(NO_DASHBOARD):
        rotate = FakeRepo(_server(["analytics"], ["summarise"]))
        rotated = await _refusal(
            _service(rotate, owner=BOTH).update(uuid4(), MCPServerUpdate(api_key="new-" + "k" * 40))
        )
        rename = FakeRepo(_server(["analytics"], ["summarise"]))
        renamed = await _refusal(_service(rename, owner=BOTH).update(uuid4(), MCPServerUpdate(name="renamed")))
        untick = FakeRepo(_server(["analytics"], ["summarise"]))
        await _service(untick).update(uuid4(), MCPServerUpdate(name="renamed", builtin_tools=[]))
        plain = FakeRepo(_server(tool_names=["summarise"]))
        plain_service = _service(plain)
        await plain_service.update(uuid4(), MCPServerUpdate(name="renamed"))

    assert rotated == (403, ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, NO_ACCESS_DETAIL)
    assert renamed == rotated
    assert rotate.updated is None and rename.updated is None
    assert untick.updated["builtin_tools"] == []
    assert plain.updated["name"] == "renamed"
    assert plain_service.user_service.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("key_permissions", [CONVERSATION, ["read:dashboard"]], ids=["conversation", "dashboard"])
async def test_a_key_cannot_save_a_server_that_serves_more_than_the_key_holds(key_permissions):
    created = FakeRepo()
    updated = FakeRepo(_server(["analytics"], ["summarise"]))
    with caller(key_permissions):
        create_refusal = await _refusal(_service(created, owner=BOTH).create(_create(["analytics"])))
        update_refusal = await _refusal(
            _service(updated, owner=BOTH).update(uuid4(), MCPServerUpdate(api_key="new-" + "k" * 40))
        )
    assert create_refusal == (403, ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, NO_ACCESS_DETAIL)
    assert update_refusal == create_refusal
    assert created.created is None and updated.updated is None


@pytest.mark.asyncio
async def test_a_narrow_owner_can_save_what_it_will_be_served():
    repo = FakeRepo()
    with caller(CONVERSATION):
        await _service(repo).create(_create(["analytics"]))
    assert repo.created["builtin_tools"] == ["analytics"]


@pytest.mark.asyncio
async def test_a_stored_group_name_is_not_rechecked_when_the_save_leaves_groups_alone():
    repo = FakeRepo(_server(["analytics", "reports"], ["summarise"]))
    with caller(DASHBOARD):
        await _service(repo).update(uuid4(), MCPServerUpdate(name="renamed"))
    assert repo.updated["builtin_tools"] is None


@pytest.mark.asyncio
async def test_duplicate_groups_are_saved_once():
    repo = FakeRepo()
    with caller(DASHBOARD):
        await _service(repo).create(_create(["analytics", "analytics"]))
    assert repo.created["builtin_tools"] == ["analytics"]
