import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.modules.workflow.engine.workflow_state import WorkflowState
from app.repositories.agent_response_log import AgentResponseLogRepository
from app.services.agent_response_log import AgentResponseLogService

TOKEN = "tok-live-5f2a9c"
API_NODE, TOOL_NODE = "api-node-1", "tool-builder-1"
WF = {
    "config": {"id": "wf-1"},
    "nodes": [
        {"id": API_NODE, "type": "apiToolNode", "data": {"name": "Order API"}},
        {"id": TOOL_NODE, "type": "toolBuilderNode", "data": {"name": "order_lookup"}},
    ],
    "edges": [],
}
API_RESULT = {"status": 200, "data": {"order_id": "A-1001", "access_token": TOKEN}}
TOKEN_USAGE = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}

HIDDEN_KEYS = [
    "access_token", "refresh_token", "id_token", "token", "api_key", "apiKey", "x-api-key", "Authorization",
    "Set-Cookie", "cookie", "password", "client_secret", "secret", "private_key", "card_number",
    "accessToken", "APIKey", "X-API-KEY", "cookies",
    "Ocp-Apim-Subscription-Key", "pwd", "passcode",
    "clientsecret", "accesstoken", "refreshtoken",
]
KEPT_KEYS = [
    "token_usage", "input_tokens", "token_type", "session_id", "session.region", "reasoning", "author", "warning",
    "tax_rate", "business_hours",
    "tokens", "card_type", "accessTokenExpiresAt",
    "token_count", "tokentype", "output_tokens",
]


def _agent_response(initial_values: dict | None = None) -> dict:
    state = WorkflowState(
        workflow=WF,
        thread_id="11111111-1111-1111-1111-111111111111",
        initial_values=initial_values or {"message": "where is A-1001"},
    )
    for node_id in (API_NODE, TOOL_NODE):
        state.start_node_execution(node_id)
        state.set_node_output(node_id, API_RESULT)
        state.complete_node_execution(node_id, API_RESULT, None)
    state.record_workflow_output("Order A-1001 has shipped.")
    return {"row_agent_response": state.format_state_as_response(), "token_usage": TOKEN_USAGE, "cost_usd": 0.01}


def _step_response(step: dict) -> dict:
    return {"row_agent_response": {"state": {"nodeExecutionStatus": {"step-1": step}}}}


async def _stored(agent_response) -> dict:
    repo = AsyncMock(spec=AgentResponseLogRepository)
    await AgentResponseLogService(repo).log_response_for_message(uuid4(), uuid4(), agent_response)
    return repo.log_response.await_args.kwargs


@pytest.mark.asyncio
async def test_the_stored_trace_hides_a_tool_token_in_step_outputs():
    agent_response = _agent_response()

    stored = await _stored(agent_response)

    steps = stored["raw_response"]["row_agent_response"]["state"]["nodeExecutionStatus"]
    assert steps[API_NODE]["output"]["data"] == {"order_id": "A-1001", "access_token": "[REDACTED]"}
    assert steps[TOOL_NODE]["output"]["data"] == {"order_id": "A-1001", "access_token": "[REDACTED]"}
    assert steps[API_NODE]["type"] == "apiToolNode"
    assert TOKEN not in json.dumps(stored["raw_response"])
    assert stored["raw_response"]["token_usage"] == TOKEN_USAGE
    assert (stored["input_tokens"], stored["output_tokens"], stored["total_tokens"]) == (10, 5, 15)


@pytest.mark.asyncio
async def test_the_stored_trace_hides_a_credential_in_the_chat_metadata():
    stored = await _stored(_agent_response({"message": "where is A-1001", "api_key": TOKEN, "user_id": "u-7"}))

    run = stored["raw_response"]["row_agent_response"]
    assert run["state"]["input"] == {"message": "where is A-1001", "api_key": "[REDACTED]", "user_id": "u-7"}
    assert run["input"] == "where is A-1001"
    assert TOKEN not in json.dumps(stored["raw_response"])


@pytest.mark.asyncio
async def test_a_turn_without_a_message_hides_the_metadata_credential_in_its_input():
    stored = await _stored(_agent_response({"message": "", "api_key": TOKEN}))

    assert stored["raw_response"]["row_agent_response"]["input"] == {"message": "", "api_key": "[REDACTED]"}
    assert TOKEN not in json.dumps(stored["raw_response"])


@pytest.mark.asyncio
async def test_the_live_response_keeps_the_token_for_the_rest_of_the_turn():
    agent_response = _agent_response()

    await _stored(agent_response)

    steps = agent_response["row_agent_response"]["state"]["nodeExecutionStatus"]
    assert steps[API_NODE]["output"]["data"]["access_token"] == TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_KEYS)
async def test_a_credential_key_is_hidden_in_step_input_and_output(key):
    stored = await _stored(_step_response({"input": {key: "value"}, "output": {"headers": [{key: "value"}]}}))

    step = stored["raw_response"]["row_agent_response"]["state"]["nodeExecutionStatus"]["step-1"]
    assert step == {"input": {key: "[REDACTED]"}, "output": {"headers": [{key: "[REDACTED]"}]}}


@pytest.mark.asyncio
@pytest.mark.parametrize("key", KEPT_KEYS)
async def test_a_key_that_only_resembles_a_credential_stays_readable(key):
    step = {"input": {key: "value"}, "output": {"headers": [{key: "value"}]}}

    stored = await _stored(_step_response(step))

    assert stored["raw_response"]["row_agent_response"]["state"]["nodeExecutionStatus"]["step-1"] == step


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent_response",
    [
        {},
        {"row_agent_response": None},
        {"row_agent_response": {"state": None}},
        {"row_agent_response": {"state": {"nodeExecutionStatus": None}}},
        {"row_agent_response": {"state": {"nodeExecutionStatus": []}}},
        _step_response(None),
        _step_response({"type": "agentNode", "input": None, "output": "plain text", "error": None}),
        _step_response({"output": ["a", 1, None]}),
    ],
)
async def test_a_response_without_step_data_is_stored_as_it_is(agent_response):
    stored = await _stored(agent_response)

    assert stored["raw_response"] == agent_response
