from unittest.mock import MagicMock

import pandas as pd
import pytest

import app.modules.workflow.utils as workflow_utils
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.node_result import is_node_failure
from app.modules.workflow.engine.nodes import data_mapper_node, external_agent_node, python_tool_node
from app.modules.workflow.engine.nodes.data_mapper_node import DataMapperNode
from app.modules.workflow.engine.nodes.external_agent_node import ExternalAgentNode
from app.modules.workflow.engine.nodes.ml import ml_utils
from app.modules.workflow.engine.nodes.python_tool_node import PythonToolNode
from app.modules.workflow.engine.workflow_engine import WorkflowEngine
from app.modules.workflow.engine.workflow_state import WorkflowState

RUNNER_ERROR = {"error": "Execution timed out after 600 seconds", "traceback": "", "output": "", "errors": ""}
SCRIPT_ERROR = {
    "result": None,
    "output": "",
    "errors": "\nGlobal errors: Error processing parameters: KeyError: 'x'",
    "script_error": "Error processing parameters: KeyError: 'x'",
}
STDERR_ONLY = {
    "result": {"year": 2026},
    "output": "",
    "errors": "FutureWarning: Series.__getitem__ treating keys as positions",
}
NONE_WITH_WARNING = {"result": None, "output": "", "errors": "<string>:3: FutureWarning: fillna with 'method'"}
MAPPER = {"id": "m1", "type": "dataMapperNode", "data": {"name": "Mapper", "pythonScript": "result = 1"}}
EXTERNAL = {"id": "e1", "type": "externalAgentNode", "data": {"name": "External"}}


async def _runner_error(*_args, **_kwargs):
    return dict(RUNNER_ERROR)


async def _run_data_mapper(monkeypatch, response):
    async def runner(*_args, **_kwargs):
        return dict(response)

    monkeypatch.setattr(data_mapper_node, "execute_python_code", runner)
    state = WorkflowState(
        workflow={"nodes": [MAPPER], "source_edges": {}, "target_edges": {}},
        initial_values={},
        thread_id="thread-1",
    )
    returned = await DataMapperNode("m1", MAPPER, state).execute()
    return state, returned


@pytest.mark.asyncio
async def test_data_mapper_runner_error_is_recorded_but_flows_unchanged(monkeypatch):
    state, returned = await _run_data_mapper(monkeypatch, RUNNER_ERROR)

    assert state.node_execution_status["m1"]["status"] == "failed"
    assert (
        state.node_execution_status["m1"]["error"] == "Data mapper script failed: Execution timed out after 600 seconds"
    )
    assert state.get_node_output("m1") == RUNNER_ERROR
    assert is_node_failure(returned) is not None


@pytest.mark.asyncio
async def test_data_mapper_script_exception_is_recorded(monkeypatch):
    state, returned = await _run_data_mapper(monkeypatch, SCRIPT_ERROR)

    assert state.node_execution_status["m1"]["status"] == "failed"
    assert "KeyError: 'x'" in state.node_execution_status["m1"]["error"]
    assert state.get_node_output("m1") == SCRIPT_ERROR
    assert is_node_failure(returned) is not None


@pytest.mark.asyncio
async def test_data_mapper_stderr_with_a_result_stays_success(monkeypatch):
    state, returned = await _run_data_mapper(monkeypatch, STDERR_ONLY)

    assert state.node_execution_status["m1"]["status"] == "success"
    assert returned == STDERR_ONLY


@pytest.mark.asyncio
async def test_data_mapper_none_result_with_a_warning_stays_success(monkeypatch):
    state, returned = await _run_data_mapper(monkeypatch, NONE_WITH_WARNING)

    assert state.node_execution_status["m1"]["status"] == "success"
    assert returned == NONE_WITH_WARNING


OWN_ERROR_RESULT = {"result": {"error": "Order not found"}, "output": "", "errors": ""}


async def _run_python_tool(monkeypatch, response, unwrap=False):
    async def runner(*_args, **_kwargs):
        return dict(response)

    monkeypatch.setattr(python_tool_node, "execute_python_code", runner)
    node = {"id": "p1", "type": "pythonCodeNode", "data": {"name": "Lookup", "code": "x = 1", "unwrap": unwrap}}
    state = WorkflowState(
        workflow={"nodes": [node], "source_edges": {}, "target_edges": {}},
        initial_values={},
        thread_id="thread-1",
    )
    returned = await PythonToolNode("p1", node, state).execute()
    return state, returned


@pytest.mark.asyncio
@pytest.mark.parametrize("unwrap", [False, True])
@pytest.mark.parametrize(
    ("response", "error"),
    [
        (SCRIPT_ERROR, "Python tool script failed: Error processing parameters: KeyError: 'x'"),
        (RUNNER_ERROR, "Python tool script failed: Execution timed out after 600 seconds"),
    ],
)
async def test_python_tool_that_raises_is_recorded_and_flows_unchanged(monkeypatch, response, error, unwrap):
    state, returned = await _run_python_tool(monkeypatch, response, unwrap=unwrap)

    assert state.node_execution_status["p1"]["status"] == "failed"
    assert state.node_execution_status["p1"]["error"] == error
    assert state.get_node_output("p1") == (None if unwrap else response)
    assert is_node_failure(returned) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [STDERR_ONLY, NONE_WITH_WARNING, OWN_ERROR_RESULT])
async def test_python_tool_without_a_script_error_stays_success(monkeypatch, response):
    state, returned = await _run_python_tool(monkeypatch, response)

    assert state.node_execution_status["p1"]["status"] == "success"
    assert returned == response


def _tool_with_steps(*steps):
    nodes = [
        {"id": "agent", "type": "agentNode", "data": {"name": "Shop assistant"}},
        {
            "id": "tool",
            "type": "toolBuilderNode",
            "data": {
                "name": "Look up order",
                "description": "Looks up an order",
                "inputSchema": {"order": {"type": "string", "required": True}},
                "forwardTemplate": '{"source.order":"{{direct_input.parameters.order}}"}',
            },
        },
        *steps,
    ]
    chain = ["tool", *[step["id"] for step in steps]]
    edges = [{"source": "tool", "target": "agent", "sourceHandle": "output_tool", "targetHandle": "input_tools"}]
    for source, target in zip(chain, chain[1:]):
        handle = "starter_processor" if source == "tool" else "output"
        edges.append({"source": source, "target": target, "sourceHandle": handle, "targetHandle": "input"})
    engine = WorkflowEngine({"id": "wf-shop", "nodes": nodes, "edges": edges})
    state = WorkflowState(workflow=engine.get_workflow(), thread_id="shop-thread-1", initial_values={"message": "Hi"})
    return engine.executable_node("agent", state).get_connected_nodes("tools")[0], state


LOOKUP_STEP = {"id": "lookup", "type": "pythonCodeNode", "data": {"name": "Lookup", "code": "x = 1"}}


@pytest.mark.asyncio
async def test_a_tool_whose_python_step_raised_is_a_failed_tool_call(monkeypatch):
    monkeypatch.setattr(python_tool_node, "execute_python_code", _runner_error)
    tool, state = _tool_with_steps(LOOKUP_STEP)

    answer = await tool.invoke(order="A1")

    assert str(answer).startswith("ERROR: the 'look_up_order' tool did not complete successfully")
    assert state.tool_events[-1]["status"] == "failed"
    assert state.tool_events[-1]["error"] == "Lookup: Python tool script failed: Execution timed out after 600 seconds"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "lookup", "failure"),
    [
        (python_tool_node, LOOKUP_STEP, "Python tool script failed"),
        (python_tool_node, {**LOOKUP_STEP, "data": {**LOOKUP_STEP["data"], "unwrap": True}}, "Python tool script failed"),
        (data_mapper_node, {**MAPPER, "id": "lookup", "data": {**MAPPER["data"], "name": "Lookup"}}, "Data mapper script failed"),
    ],
)
async def test_a_tool_whose_script_step_raised_names_the_steps_that_already_ran(monkeypatch, module, lookup, failure):
    monkeypatch.setattr(module, "execute_python_code", _runner_error)
    create = {"id": "create", "type": "templateNode", "data": {"name": "Create the ticket", "template": "Ticket created"}}
    tool, _ = _tool_with_steps(create, lookup)

    answer = await tool.invoke(order="A1")

    assert str(answer).startswith(
        "ERROR: the 'look_up_order' tool only partly ran. These steps finished: Create the ticket. "
        f"Failed: Lookup: {failure}: Execution timed out after 600 seconds."
    )


@pytest.mark.asyncio
async def test_a_tool_whose_last_step_failed_with_output_names_the_steps_that_already_ran():
    create = {"id": "create", "type": "templateNode", "data": {"name": "Create the ticket", "template": "Ticket created"}}
    save = {"id": "save", "type": "setStateNode", "data": {"name": "Save", "states": []}}
    tool, state = _tool_with_steps(create, save)

    answer = await tool.invoke(order="A1")

    assert str(answer).startswith(
        "ERROR: the 'look_up_order' tool only partly ran. These steps finished: Create the ticket. "
        "Failed: Save: No states configured."
    )
    assert state.tool_events[-1]["status"] == "failed"


@pytest.mark.asyncio
async def test_a_tool_that_recovers_after_a_failed_step_still_succeeds(monkeypatch):
    monkeypatch.setattr(python_tool_node, "execute_python_code", _runner_error)
    reply = {"id": "reply", "type": "templateNode", "data": {"name": "Reply", "template": "Order not found"}}
    tool, state = _tool_with_steps(LOOKUP_STEP, reply)

    answer = await tool.invoke(order="A1")

    assert answer == "Order not found"
    assert state.tool_events[-1]["status"] == "succeeded"


async def _map_external_response(monkeypatch, response):
    async def runner(*_args, **_kwargs):
        return dict(response)

    monkeypatch.setattr(external_agent_node, "execute_python_code", runner)
    node = ExternalAgentNode("e1", EXTERNAL, MagicMock())
    return await node._apply_mapping_script("result = {'message': 'hi'}", {})


@pytest.mark.asyncio
async def test_external_agent_mapping_stderr_with_a_result_stays_success(monkeypatch):
    mapped = await _map_external_response(monkeypatch, {**STDERR_ONLY, "result": {"message": "hi"}})

    assert mapped == {"message": "hi", "steps": []}


@pytest.mark.asyncio
async def test_external_agent_mapping_runner_error_is_a_failure(monkeypatch):
    returned = await _map_external_response(monkeypatch, RUNNER_ERROR)

    assert is_node_failure(returned)["error"] == "Mapping script error: Execution timed out after 600 seconds"


@pytest.mark.asyncio
async def test_preprocessing_stderr_with_a_result_stays_success(monkeypatch):
    async def runner(*_args, **_kwargs):
        return {**STDERR_ONLY, "result": [{"year": 2026}]}

    monkeypatch.setattr(workflow_utils, "execute_python_code", runner)

    processed, errors, _ = await ml_utils.execute_and_process_preprocessing_code("", None, "", raise_on_error=False)

    assert errors is None
    assert processed.to_dict("records") == [{"year": 2026}]


@pytest.mark.asyncio
async def test_preprocessing_script_exception_is_reported(monkeypatch):
    async def runner(*_args, **_kwargs):
        return dict(SCRIPT_ERROR)

    monkeypatch.setattr(workflow_utils, "execute_python_code", runner)

    processed, errors, response = await ml_utils.execute_and_process_preprocessing_code(
        "", None, "", raise_on_error=False
    )

    assert processed is None
    assert errors == "KeyError: 'x'"
    assert response == SCRIPT_ERROR


@pytest.mark.asyncio
async def test_preprocessing_none_result_reports_the_script_stderr(monkeypatch):
    stderr = "\nGlobal errors: Error processing parameters: name 'executable_function' is not defined"

    async def runner(*_args, **_kwargs):
        return {"result": None, "output": "", "errors": stderr}

    monkeypatch.setattr(workflow_utils, "execute_python_code", runner)

    processed, errors, _ = await ml_utils.execute_and_process_preprocessing_code("", None, "", raise_on_error=False)

    assert processed is None
    assert errors == "name 'executable_function' is not defined"


@pytest.mark.asyncio
async def test_preprocessing_sends_df_only_with_its_own_cap(monkeypatch):
    calls = []

    async def runner(code, params, wrap_code=True, **kwargs):
        calls.append((params, kwargs))
        return {"result": params["df"], "output": "", "errors": ""}

    monkeypatch.setattr(workflow_utils, "execute_python_code", runner)
    df = pd.DataFrame({"a": [1]})

    processed, errors, _ = await ml_utils.execute_and_process_preprocessing_code("", df, "")

    params, kwargs = calls[0]
    assert params["data"] is None and params["df"] is df
    assert kwargs["max_result_bytes"] == ml_utils._PREPROCESS_MAX_RESULT_BYTES
    assert errors is None and processed is df


@pytest.mark.asyncio
async def test_preprocessing_rebuilds_data_only_for_scripts_that_name_it(monkeypatch):
    preludes = []

    async def runner(code, params, wrap_code=True, **kwargs):
        preludes.append(kwargs["prelude"])
        return {"result": params["df"], "output": "", "errors": ""}

    monkeypatch.setattr(workflow_utils, "execute_python_code", runner)
    df = pd.DataFrame({"a": [1]})

    await ml_utils.execute_and_process_preprocessing_code("result = params['df']  # data", df, "")
    await ml_utils.execute_and_process_preprocessing_code("result = params.get('data')", df, "")
    await ml_utils.execute_and_process_preprocessing_code("result = {'data': []}", df, "")

    assert preludes == ["", ml_utils._DATA_FROM_DF, ""]


@pytest.mark.asyncio
async def test_preprocessing_rebuilds_data_from_df_in_the_sandbox():
    df = pd.DataFrame({"a": [1, 2], "b": [3.5, 4.5]})
    code = (
        "def executable_function(params):\n"
        "    assert params['data'] == params['df'].to_dict('records')\n"
        "    return params['df']\n"
    )

    processed, errors, _ = await ml_utils.execute_and_process_preprocessing_code(code, df, "", raise_on_error=False)

    assert errors is None
    pd.testing.assert_frame_equal(processed, df)


@pytest.mark.asyncio
async def test_preprocessing_runner_error_raises_when_raise_on_error(monkeypatch):
    monkeypatch.setattr(workflow_utils, "execute_python_code", _runner_error)

    with pytest.raises(AppException) as exc:
        await ml_utils.execute_and_process_preprocessing_code("result = df", None, "", raise_on_error=True)

    assert exc.value.error_detail == "Execution timed out after 600 seconds"


@pytest.mark.asyncio
async def test_preprocessing_runner_error_returned_when_not_raising(monkeypatch):
    monkeypatch.setattr(workflow_utils, "execute_python_code", _runner_error)

    df, errors, response = await ml_utils.execute_and_process_preprocessing_code(
        "result = df", None, "", raise_on_error=False
    )

    assert df is None
    assert errors == "Execution timed out after 600 seconds"
    assert response == RUNNER_ERROR
