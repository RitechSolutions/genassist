"""Tool Builder forward templates must survive agent parameters with line breaks or quotes.

Mirrors what ToolBuilderNode does at runtime: the node config is resolved with
``replace_config_vars`` (direct_input = the agent's tool arguments), then the node parses
``config["forwardTemplate"]`` with ``json.loads``. The template is JSON nested inside the
config JSON, so values need two levels of escaping.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.modules.workflow.engine.node_result import is_node_failure
from app.modules.workflow.engine.nodes.tool_builder_node import ToolBuilderNode
from app.modules.workflow.engine.utils import replace_config_vars
from app.modules.workflow.engine.workflow_state import WorkflowState

_WORKFLOW_ENGINE = "app.modules.workflow.engine.workflow_engine.WorkflowEngine"

TICKET_FORWARD_TEMPLATE = (
    '{"source.email":"{{direct_input.parameters.email}}",'
    '"source.reason":"{{direct_input.parameters.reason}}",'
    '"source.subject":"{{direct_input.parameters.subject}}",'
    '"source.description":"{{direct_input.parameters.description}}",'
    '"source.phone_number":"{{direct_input.parameters.phone_number}}",'
    '"source.transaction_id":"{{direct_input.parameters.transaction_id}}"}'
)

ONE_PARAGRAPH = (
    "Charged 16.72 for two hours at location 12345; the posted rate is 3 per hour, "
    "so the correct charge is 6.00. Requesting a refund of the difference."
)

WITH_LINE_BREAKS = (
    "Charged 16.72 for two hours at location 12345. The posted rate is 3 per hour.\n\n"
    "I therefore request:\n"
    "- Reimbursement of the overcharged amount.\n"
    "- Confirmation that the billing error has been corrected.\n"
    "- Clarification of how this discrepancy occurred"
)

WITH_DOUBLE_QUOTES = 'The sign said "3 per hour" but I was charged 16.72.'

WITH_TAB = "Location 12345\tcharged 16.72 instead of 6.00."

WITH_BACKSLASH = "Receipt saved under C:\\documents\\receipt.pdf"


def _resolve_forward_template(description: str) -> str:
    direct_input = {
        "parameters": {
            "email": "customer@example.com",
            "reason": "refund_other",
            "subject": "Refund request for an overcharge",
            "description": description,
            "phone_number": "07000000000",
            "transaction_id": "1700000000000",
        }
    }
    resolved, _ = replace_config_vars(
        config={"forwardTemplate": TICKET_FORWARD_TEMPLATE},
        state=WorkflowState(workflow={"nodes": [], "edges": []}),
        source_output=None,
        direct_input=direct_input,
    )
    return resolved["forwardTemplate"]


class TestToolBuilderForwardTemplateEscaping:
    def test_plain_description_round_trips(self):
        template = json.loads(_resolve_forward_template(ONE_PARAGRAPH))

        assert template["source.description"] == ONE_PARAGRAPH
        assert template["source.email"] == "customer@example.com"

    @pytest.mark.parametrize(
        "description",
        [
            pytest.param(WITH_LINE_BREAKS, id="line-breaks"),
            pytest.param(WITH_DOUBLE_QUOTES, id="double-quotes"),
            pytest.param(WITH_TAB, id="tab"),
            pytest.param(WITH_BACKSLASH, id="backslash"),
        ],
    )
    def test_special_characters_round_trip(self, description):
        template = json.loads(_resolve_forward_template(description))

        assert template["source.description"] == description
        assert template["source.transaction_id"] == "1700000000000"

    def test_other_string_fields_keep_single_escaping(self):
        resolved, _ = replace_config_vars(
            config={"systemPrompt": "Customer said: {{direct_input.text}}"},
            state=WorkflowState(workflow={"nodes": [], "edges": []}),
            source_output=None,
            direct_input={"text": 'line one\nsaid "hi"'},
        )

        assert resolved["systemPrompt"] == 'Customer said: line one\nsaid "hi"'


def _tool_in_a_chat(session: dict) -> ToolBuilderNode:
    """A Tool Builder with no steps inside, in a chat with these session values"""
    node = {"id": "tb", "type": "toolBuilderNode", "data": {"name": "TB"}}
    state = WorkflowState(
        workflow={"nodes": [node], "edges": []},
        thread_id="11111111-1111-1111-1111-111111111111",
        initial_values=session,
    )
    state.start_node_execution("tb")
    return ToolBuilderNode("tb", node, state)


class TestEmptyForwardTemplate:
    @staticmethod
    async def _run(template):
        return await _tool_in_a_chat({"message": "hi"}).process({"forwardTemplate": template})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored", [None, ""], ids=repr)
    async def test_an_empty_stored_template_runs_as_an_empty_one(self, stored):
        assert await self._run(stored) == await self._run("{}")

    @pytest.mark.asyncio
    async def test_a_set_template_is_kept(self):
        assert await self._run('{"source.a":"x"}') == {"a": "x"}


class TestWhatTheToolReturns:
    TEMPLATE = '{"source.topic":"billing"}'

    @staticmethod
    async def _run(template):
        session = {"message": "hi", "metadata": {"language": "en"}}
        return await _tool_in_a_chat(session).process({"forwardTemplate": template})

    @staticmethod
    def _finished_steps(last_step_output: dict) -> WorkflowState:
        """The run of a tool's steps, ended on a step with this output"""
        steps_run = WorkflowState(workflow={"nodes": [], "edges": []})
        steps_run.execution_path = ["step"]
        steps_run.node_outputs = {"step": last_step_output}
        return steps_run

    @pytest.mark.asyncio
    async def test_a_tool_with_no_steps_returns_only_what_its_template_names(self):
        assert await self._run(self.TEMPLATE) == {"topic": "billing"}

    @pytest.mark.asyncio
    async def test_a_template_with_no_values_returns_a_fixed_result_and_no_session_values(self):
        assert await self._run("{}") == {"status": "success"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored", ["null", "[]", '"text"', "5"])
    async def test_a_template_that_is_not_an_object_fails_the_tool_call(self, stored):
        assert is_node_failure(await self._run(stored))

    @pytest.mark.asyncio
    async def test_a_tool_with_steps_gives_them_the_session_and_returns_the_last_steps_output(self):
        engine = MagicMock(execute_from_node=AsyncMock(return_value=self._finished_steps({"status": "shipped"})))
        with patch(_WORKFLOW_ENGINE, return_value=engine), \
                patch.object(ToolBuilderNode, "get_connected_nodes", return_value=["step"]):
            result = await self._run(self.TEMPLATE)

        given_to_the_steps = engine.execute_from_node.await_args.kwargs["input_data"]
        assert given_to_the_steps["session.message"] == "hi"
        assert given_to_the_steps["session.metadata.language"] == "en"
        assert result == {"status": "shipped"}
