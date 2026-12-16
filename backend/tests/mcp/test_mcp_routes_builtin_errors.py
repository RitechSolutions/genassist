"""How the JSON-RPC and REST tool-call routes answer a built-in tool's refusal"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from app.api.v1.routes import mcp
from app.modules.workflow.mcp.builtin_tools import BuiltinToolError
from app.services.mcp_server import MCPServerService

HEADERS = {"Authorization": "Bearer test-key"}


class FakeServers:
    async def authenticate_mcp_bearer(self, bearer):
        return SimpleNamespace(is_active=1)


@pytest.fixture
def client_raising(monkeypatch):
    def build(error: Exception) -> TestClient:
        class RaisingAdapter:
            def __init__(self, mcp_server, workflow_repo):
                pass

            async def call_tool(self, name, arguments):
                raise error

        monkeypatch.setattr(mcp, "WorkflowMCPServerAdapter", RaisingAdapter)
        monkeypatch.setattr(mcp, "injector", SimpleNamespace(get=lambda cls: None))
        container = Injector()
        container.binder.bind(MCPServerService, to=FakeServers())
        app = FastAPI()
        app.include_router(mcp.router, prefix="/api/mcp")
        attach_injector(app, container)
        return TestClient(app)

    return build


def _jsonrpc_call(client: TestClient):
    body = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "get_topics", "arguments": {}}}
    return client.post("/api/mcp", json=body, headers=HEADERS)


def _rest_call(client: TestClient):
    return client.post("/api/mcp/tools/call", json={"tool": "get_topics", "arguments": {}}, headers=HEADERS)


def test_a_refused_built_in_call_is_a_tool_error_on_json_rpc_and_a_400_on_rest(client_raising):
    client = client_raising(BuiltinToolError("from_date must be a date like 2026-11-01"))

    rpc = _jsonrpc_call(client).json()
    assert rpc["error"] is None
    assert rpc["result"] == {
        "content": [{"type": "text", "text": "from_date must be a date like 2026-11-01"}],
        "isError": True,
    }

    rest = _rest_call(client)
    assert rest.status_code == 400
    assert rest.json() == {"detail": "from_date must be a date like 2026-11-01"}


def test_a_plain_value_error_still_answers_not_found(client_raising):
    client = client_raising(ValueError("Tool 'x' not found or not exposed by this server"))

    rpc = _jsonrpc_call(client).json()
    assert rpc["result"] is None
    assert rpc["error"] == {"code": -32601, "message": "Tool 'x' not found or not exposed by this server"}

    rest = _rest_call(client)
    assert rest.status_code == 404
    assert rest.json() == {"detail": "Tool 'x' not found or not exposed by this server"}
