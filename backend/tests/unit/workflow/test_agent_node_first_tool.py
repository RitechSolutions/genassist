"""The agent step passes "Always call this tool first" to the agent, or warns why it could not"""

from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.utils.transcript_utils import VOICE_MESSAGE_PLACEHOLDER
from app.modules.workflow.agents.sub_agents.graph import delegation_tool_name
from app.modules.workflow.agents.sub_agents.models import SUB_AGENT_RESUME_KEY
from app.modules.workflow.engine.nodes.agent_node import AgentNode
from app.modules.workflow.engine.pii_anonymizer import PIIAnonymizer
from app.modules.workflow.engine.utils import replace_config_vars
from tests.unit.workflow.test_agent_node_delegation import _AGENT_ONCE, _env, _parent_node, _rr, _Tool

LONG_TOOL = "lookup_in_the_spare-parts_catalogue"
TOOLS = [_Tool("knowledge_base"), _Tool(LONG_TOOL), _Tool("save_note")]


USER_MESSAGE = "How long is the unlock code good for?"
INSTRUCTIONS = "Answer the customer's question below. Be brief and friendly.\n\nQuestion: "
FIRST_TOOL_ON = {"type": "ReActAgentLC", "firstTool": "Knowledge base"}


def _state(session: Optional[dict] = None):
    session = session or {}

    def session_value(name: str, default=None):
        return session.get(name.removeprefix("session."), default) if name.startswith("session.") else default

    return SimpleNamespace(
        set_node_input=MagicMock(),
        workflow={"nodes": [], "edges": []},
        initial_values={},
        get_memory=MagicMock(return_value=None),
        get_session=MagicMock(return_value=session),
        get_value=session_value,
        annotate_node_execution=MagicMock(),
    )


def _agent_step(template: str, session: dict) -> AgentNode:
    """An agent step with this User Prompt template, in a chat with these session values"""
    return AgentNode("node-1", {"type": "agentNode", "data": {"userPrompt": template}}, _state(session))


def _filled(template: str, session: dict, source_output: dict) -> str:
    """The template as the workflow engine fills it from the chat session and the step before the agent"""
    resolved, _ = replace_config_vars(
        config={"userPrompt": template}, state=_state(session), source_output=source_output
    )
    return resolved["userPrompt"]


async def _agent_run(
    node: AgentNode, config: dict, tools=TOOLS, delegation=([], {}), source_output=None, llm_model=None
) -> dict:
    """The arguments the agent step ran the agent with; ``llm_model`` is the model that run used"""
    result = _rr("answer")
    if llm_model is not None:
        result.llm_model = llm_model
    run_once = AsyncMock(return_value=result)
    with patch(_AGENT_ONCE, run_once), patch.object(AgentNode, "get_connected_nodes", return_value=list(tools)), \
            patch.object(AgentNode, "_build_delegation_tools", return_value=delegation), \
            patch.object(AgentNode, "get_input_from_source", return_value=source_output):
        await node.process({"providerId": "prov-1", "memory": False, **config})
    return run_once.await_args.kwargs


async def _message_passed_on(template: str, source_output: dict, session: dict) -> Optional[str]:
    """What the agent step passes on as the user's message for the tool that is called first"""
    config = {**FIRST_TOOL_ON, "userPrompt": _filled(template, session, source_output)}
    run_kwargs = await _agent_run(_agent_step(template, session), config, source_output=source_output)
    assert run_kwargs["first_tool"] == "knowledge_base"
    return run_kwargs["user_message"]


async def _process(config: dict, tools=TOOLS, delegation=([], {})):
    state = _state()
    node = AgentNode("node-1", {"type": "agentNode", "data": {}}, state)
    run_kwargs = await _agent_run(node, config, tools, delegation)
    return run_kwargs["first_tool"], state.annotate_node_execution


def _returns_directly(name: str) -> _Tool:
    tool = _Tool(name)
    tool.return_direct = True
    return tool


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("written", "expected"),
    [("Knowledge base", "knowledge_base"), (LONG_TOOL, LONG_TOOL), (f"  {LONG_TOOL} ", LONG_TOOL)],
    ids=["display name", "tool name", "surrounding spaces"],
)
async def test_a_connected_tool_is_passed_to_the_agent(written, expected):
    first_tool, annotate = await _process({"type": "ReActAgentLC", "firstTool": written})

    assert first_tool == expected
    annotate.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("written", [None, "", "   "], ids=repr)
async def test_an_empty_setting_lets_the_agent_decide(written):
    first_tool, annotate = await _process({"type": "ReActAgentLC", "firstTool": written})

    assert first_tool is None
    annotate.assert_not_called()


@pytest.mark.asyncio
async def test_a_tool_that_is_not_connected_is_skipped_with_a_warning():
    first_tool, annotate = await _process({"type": "ReActAgentLC", "firstTool": "Order lookup"})

    assert first_tool is None
    warning = annotate.call_args.kwargs["warnings"][0]
    assert "'Order lookup'" in warning and "not a tool connected to this agent" in warning


@pytest.mark.asyncio
async def test_a_tool_that_returns_its_result_directly_is_skipped_with_a_warning():
    tools = [*TOOLS, _returns_directly("order_lookup")]

    first_tool, annotate = await _process({"type": "ReActAgentLC", "firstTool": "Order lookup"}, tools=tools)

    assert first_tool is None
    assert "ends the agent's turn" in annotate.call_args.kwargs["warnings"][0]


def _sub_agent_attached(name: str):
    """What the agent step builds for one attached sub-agent with this name"""
    hand_over_tool = delegation_tool_name(name)
    return [_Tool(hand_over_tool)], {hand_over_tool: {"child_node_id": "child"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "written",
    ["Order helper", "order helper", "order_helper", "request_task_order_helper"],
    ids=["display name", "lower case", "snake case", "hand-over tool name"],
)
async def test_a_sub_agent_hand_off_is_skipped_with_a_warning(written):
    first_tool, annotate = await _process(
        {"type": "ReActAgentLC", "firstTool": written}, delegation=_sub_agent_attached("Order helper")
    )

    assert first_tool is None
    warning = annotate.call_args.kwargs["warnings"][0]
    assert f"'{written}'" in warning and "ends the agent's turn" in warning


@pytest.mark.asyncio
async def test_a_name_that_is_no_tool_and_no_sub_agent_is_still_reported_as_not_connected():
    first_tool, annotate = await _process(
        {"type": "ReActAgentLC", "firstTool": "Order lookup"}, delegation=_sub_agent_attached("Order helper")
    )

    assert first_tool is None
    assert "not a tool connected to this agent" in annotate.call_args.kwargs["warnings"][0]


@pytest.mark.asyncio
async def test_a_tool_that_shares_a_sub_agents_name_is_still_called_first():
    tools = [*TOOLS, _Tool("order_helper")]

    first_tool, annotate = await _process(
        {"type": "ReActAgentLC", "firstTool": "Order helper"},
        tools=tools,
        delegation=_sub_agent_attached("Order helper"),
    )

    assert first_tool == "order_helper"
    annotate.assert_not_called()


@pytest.mark.asyncio
async def test_a_tool_named_like_a_hand_over_is_not_found_by_the_shorter_name():
    tools = [*TOOLS, _Tool("request_task_order_helper")]

    first_tool, annotate = await _process({"type": "ReActAgentLC", "firstTool": "Order helper"}, tools=tools)

    assert first_tool is None
    assert "not a tool connected to this agent" in annotate.call_args.kwargs["warnings"][0]


@pytest.mark.asyncio
async def test_another_agent_type_is_skipped_with_a_warning():
    first_tool, annotate = await _process({"type": "ToolSelector", "firstTool": "Knowledge base"})

    assert first_tool is None
    assert "works only with the ReActAgentLC agent type" in annotate.call_args.kwargs["warnings"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template",
    ["{{source.message}}", INSTRUCTIONS + "{{source.message}}", INSTRUCTIONS + "{{session.message}}"],
    ids=["only the message", "instructions around the message", "the message from the chat session"],
)
async def test_what_the_user_typed_is_passed_on_when_the_prompt_was_built_from_it(template):
    session = {"message": f"  {USER_MESSAGE} "}

    passed_on = await _message_passed_on(template, {"message": USER_MESSAGE}, session)

    assert passed_on == USER_MESSAGE


FROM_EARLIER_STEP = "{{source.output}}"
NOT_FROM_THE_MESSAGE = {"output": "Daily summary of open orders"}
VOICE_MESSAGE = {"message": VOICE_MESSAGE_PLACEHOLDER}
PROMPTS_NOT_BUILT_FROM_WHAT_WAS_TYPED = {
    "voice message with a transcript": ("{{source.text}}", {"text": USER_MESSAGE}, VOICE_MESSAGE),
    "voice message without a transcript": (INSTRUCTIONS + "{{session.message}}", {}, VOICE_MESSAGE),
    "rewritten by an earlier step": (
        INSTRUCTIONS + FROM_EARLIER_STEP,
        {"output": USER_MESSAGE},
        {"message": "Wie lange gilt der Code?"},
    ),
    "short message that also occurs in the prompt": (
        FROM_EARLIER_STEP,
        {"output": "Is it ok to book the room?"},
        {"message": "ok"},
    ),
    "no chat message": (FROM_EARLIER_STEP, NOT_FROM_THE_MESSAGE, {}),
    "empty chat message": (FROM_EARLIER_STEP, NOT_FROM_THE_MESSAGE, {"message": None}),
    "blank chat message": (FROM_EARLIER_STEP, NOT_FROM_THE_MESSAGE, {"message": "   "}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("template", "source_output", "session"),
    PROMPTS_NOT_BUILT_FROM_WHAT_WAS_TYPED.values(),
    ids=PROMPTS_NOT_BUILT_FROM_WHAT_WAS_TYPED.keys(),
)
async def test_nothing_is_passed_on_when_the_prompt_was_not_built_from_what_the_user_typed(
    template, source_output, session
):
    assert await _message_passed_on(template, source_output, session) is None


class _RecordingTool(_Tool):
    """A connected tool that records the inputs it is run with"""

    def __init__(self, name: str):
        super().__init__(name)
        self.received: list = []

    def invoke(self, **inputs):
        self.received.append(inputs)


MESSAGES_WITH_PERSONAL_DATA = {
    "one email": "My email is ana@example.org, how long is the unlock code good for?",
    "the same email twice": "My email is ana@example.org. Please send the code to ana@example.org",
    "one email inside another": "Write to diana@example.org, not ana@example.org",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", MESSAGES_WITH_PERSONAL_DATA.values(), ids=MESSAGES_WITH_PERSONAL_DATA.keys())
async def test_with_pii_masking_the_prompts_own_stand_ins_are_passed_on_and_the_tool_gets_the_real_values(typed):
    template = INSTRUCTIONS + "{{source.message}}"
    session, source_output = {"message": typed}, {"message": typed}
    tool = _RecordingTool("knowledge_base")
    node = _agent_step(template, session)
    masked_prompt, stand_ins = PIIAnonymizer().mask(_filled(template, session, source_output))
    node._pii_prompt_token_items, node._pii_history_token_items = list(stand_ins["items"]), []
    config = {**FIRST_TOOL_ON, "userPrompt": masked_prompt, "piiMasking": True}

    run_kwargs = await _agent_run(node, config, tools=[tool], source_output=source_output)

    passed_on = run_kwargs["user_message"]
    assert "example.org" not in passed_on
    assert passed_on in masked_prompt
    assert node._pii_prompt_token_items == stand_ins["items"]
    tool.invoke(query=passed_on)
    assert tool.received == [{"query": typed}]


def _older_thinking_model() -> SimpleNamespace:
    return SimpleNamespace(thinking={"type": "enabled", "budget_tokens": 2000})


MODELS_ON_THE_OLDER_THINKING_MODE = {
    "the agent's own model": _older_thinking_model(),
    "a backup model in the fallback chain": SimpleNamespace(models=[SimpleNamespace(), _older_thinking_model()]),
}
MODELS_THE_SETTING_WORKS_WITH = {
    "no thinking": SimpleNamespace(),
    "adaptive thinking": SimpleNamespace(thinking={"type": "adaptive"}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm_model", MODELS_ON_THE_OLDER_THINKING_MODE.values(), ids=MODELS_ON_THE_OLDER_THINKING_MODE.keys()
)
async def test_a_model_on_the_older_thinking_mode_gives_a_step_warning(llm_model):
    state = _state()
    node = AgentNode("node-1", {"type": "agentNode", "data": {}}, state)

    await _agent_run(node, FIRST_TOOL_ON, llm_model=llm_model)

    warning = state.annotate_node_execution.call_args.kwargs["warnings"][0]
    assert "was not applied" in warning and "older extended thinking" in warning


@pytest.mark.asyncio
@pytest.mark.parametrize("llm_model", MODELS_THE_SETTING_WORKS_WITH.values(), ids=MODELS_THE_SETTING_WORKS_WITH.keys())
async def test_a_model_the_setting_works_with_gives_no_step_warning(llm_model):
    state = _state()
    node = AgentNode("node-1", {"type": "agentNode", "data": {}}, state)

    await _agent_run(node, FIRST_TOOL_ON, llm_model=llm_model)

    state.annotate_node_execution.assert_not_called()


@pytest.mark.asyncio
async def test_with_sub_agents_the_older_thinking_mode_gives_the_step_warning_too():
    only_run = _rr("final answer")
    only_run.llm_model = _older_thinking_model()

    with patch.object(AgentNode, "_warn_first_tool_skipped") as warn:
        await _delegation_runs(_parent_node(), [only_run])

    warn.assert_called_once()


async def _delegation_runs(node, results) -> list:
    """The arguments of each agent run in one turn of an agent with a sub-agent"""
    with patch(_AGENT_ONCE, AsyncMock(side_effect=results)) as run_once:
        await node._run_agent_with_delegations(
            config={"piiMasking": False}, provider_id="p", fallback_chain_id=None, agent_type="ReActAgentLC",
            system_prompt="s", prompt="q", all_tools=[_Tool("request_task_child"), _Tool("knowledge_base")],
            delegation_map={"request_task_child": {"child_node_id": "child", "mode": "single_turn"}},
            max_iterations=7, chat_history=[], first_tool="knowledge_base", user_message=USER_MESSAGE,
        )
    return [call.kwargs for call in run_once.await_args_list]


def _first_tools(runs: list) -> list:
    return [run["first_tool"] for run in runs]


@pytest.mark.asyncio
async def test_with_sub_agents_the_tool_is_called_first_only_on_the_users_message():
    results = [
        _rr(_env("completed", "child answer"), return_direct=True, tool="request_task_child"),
        _rr("final answer"),
    ]

    runs = await _delegation_runs(_parent_node(), results)

    assert _first_tools(runs) == ["knowledge_base", None]
    assert runs[0]["user_message"] == USER_MESSAGE


@pytest.mark.asyncio
async def test_a_resumed_turn_after_a_sub_agent_does_not_call_it_again():
    node = _parent_node()
    resumed = (0, [], [], "continue")
    node.get_state().initial_values[SUB_AGENT_RESUME_KEY] = {"marker": True}
    with patch.object(AgentNode, "_apply_sub_agent_resume", return_value=resumed):
        runs = await _delegation_runs(node, [_rr("final answer")])

    assert _first_tools(runs) == [None]
