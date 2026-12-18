from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.exceptions.error_messages import get_error_message
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.workflow_engine import WorkflowEngine
from app.modules.workflow.engine.workflow_state import WorkflowState

WORKFLOW = {"nodes": [], "edges": []}


@pytest.mark.parametrize(
    "initial_values, message",
    [
        pytest.param(
            {"ticket": "T-42", "ticket.message": "kept"},
            "The metadata key 'ticket.message' can't be set because 'ticket' is not an object.",
            id="plain key first",
        ),
        pytest.param(
            {"ticket.message": "kept", "ticket": "T-42"},
            "The metadata key 'ticket.message' can't be set because 'ticket' is not an object.",
            id="dotted key first",
        ),
        pytest.param(
            {"a.b.c": 2, "a.b": 1},
            "The metadata key 'a.b.c' can't be set because 'a.b' is not an object.",
            id="dotted under dotted",
        ),
        pytest.param(
            {"ticket": "T-42", "ticket.meta.source": "crm"},
            "The metadata key 'ticket.meta.source' can't be set because 'ticket' is not an object.",
            id="deeper than the conflict",
        ),
        pytest.param(
            {"thread_id.x": 1},
            "The metadata key 'thread_id.x' can't be set because 'thread_id' is not an object.",
            id="a run state field",
        ),
    ],
)
def test_a_dotted_key_under_a_value_that_is_not_an_object_is_refused(initial_values, message):
    with pytest.raises(AppException) as raised:
        WorkflowState(workflow=WORKFLOW, initial_values=initial_values)

    assert raised.value.status_code == 400
    assert get_error_message(raised.value.error_key, error_variables=raised.value.error_variables) == message


@pytest.mark.parametrize(
    "initial_values",
    [
        pytest.param({"ticket": {"id": 7}, "ticket.message": "kept"}, id="object first"),
        pytest.param({"ticket.message": "kept", "ticket": {"id": 7}}, id="dotted key first"),
    ],
)
def test_a_dotted_key_merges_into_an_object_in_either_key_order(initial_values):
    state = WorkflowState(workflow=WORKFLOW, initial_values=initial_values)

    assert state.ticket == {"id": 7, "message": "kept"}


def test_keys_that_do_not_conflict_set_values_as_before():
    state = WorkflowState(
        workflow=WORKFLOW, initial_values={"ticket": "T-42", "language": "en", "customer.name": "Ana"}
    )

    assert (state.ticket, state.language, state.customer) == ("T-42", "en", {"name": "Ana"})


FORM_WORKFLOW = {
    "id": "wf",
    "nodes": [
        {
            "id": "start",
            "type": "chatInputNode",
            "data": {"name": "Start", "inputSchema": {"message": {"type": "string", "required": True}}},
        },
        {
            "id": "hitl",
            "type": "humanInTheLoopNode",
            "data": {"name": "Form", "ask_once": False, "form_fields": [{"name": "email", "type": "text"}]},
        },
        {"id": "out", "type": "chatOutputNode", "data": {"name": "Out"}},
    ],
    "edges": [
        {"source": "start", "target": "hitl", "sourceHandle": "output", "targetHandle": "input"},
        {"source": "hitl", "target": "out", "sourceHandle": "output", "targetHandle": "input"},
    ],
}


@pytest.mark.asyncio
async def test_a_form_resume_that_conflicts_with_its_saved_turn_fails_the_form_step():
    saved = {
        "paused_node_outputs": {"start": {"message": "hi"}},
        "paused_request_context": {"initial_values": {"ticket": "T-42"}, "session": {}},
    }
    memory = MagicMock()
    memory.get_metadata = AsyncMock(side_effect=lambda key, default=None: saved.get(key, default))
    memory.set_metadata = AsyncMock()
    memory.add_input_output = AsyncMock()

    with patch.object(WorkflowState, "get_memory", return_value=memory):
        state = await WorkflowEngine(FORM_WORKFLOW).execute_from_node(
            start_node_id="hitl",
            input_data={
                "message": "form",
                "human_in_the_loop_node_id": "hitl",
                "human_in_the_loop_from_form": {"email": "a@b.c"},
                "ticket.message": "kept",
            },
            persist=False,
        )

    response = state.format_state_as_response()
    assert response["status"] == "failed"
    assert response["failed_nodes"] == [
        {
            "node_id": "hitl",
            "name": "Form",
            "type": "humanInTheLoopNode",
            "error": "Error executing node hitl: The metadata key 'ticket.message' can't be set because 'ticket' is not an object.",
        }
    ]
