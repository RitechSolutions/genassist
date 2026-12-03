"""The agent calls the chosen tool before answering each message"""

from types import SimpleNamespace
from typing import Any, List, Optional

import pytest
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from pydantic import Field

from app.modules.workflow.agents.first_tool_call import (
    FirstToolCallMiddleware,
    can_force_a_tool_call,
    model_can_be_told_which_tool,
)
from app.modules.workflow.agents.react_agent_lc import ReActAgentLC

KNOWLEDGE_TOOL = "knowledge_base"
OTHER_TOOL = "save_note"
USER_MESSAGE = "and how long is the code good for?"


class ScriptedChatModel(BaseChatModel):
    """Answers with prepared replies and records the tool choice of every call"""

    replies: List[AIMessage] = Field(default_factory=list)
    tool_choices: List[Any] = Field(default_factory=list)
    supports_tool_choice_values: Optional[tuple] = None
    error_when_told: Optional[Any] = None
    thinking: Optional[dict] = None

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, tool_choice=None, **kwargs):
        self.tool_choices.append(tool_choice)
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        told_which_tool = bool(self.tool_choices and self.tool_choices[-1])
        if self.error_when_told is not None and told_which_tool:
            raise self.error_when_told
        return ChatResult(generations=[ChatGeneration(message=self.replies.pop(0))])


class ProviderError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"provider answered {status_code}")
        self.status_code = status_code


def _tool_call(name: str, args: dict) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}", "type": "tool_call"}])


def _recording_tool(name: str, calls: list) -> StructuredTool:
    async def search(query: str) -> str:
        calls.append(query)
        return "The unlock code is valid for 95 seconds."

    return StructuredTool.from_function(coroutine=search, name=name, description=f"{name} tool")


def _two_input_tool(calls: list) -> StructuredTool:
    async def lookup(order_id: str, email: str) -> str:
        calls.append((order_id, email))
        return "found"

    return StructuredTool.from_function(coroutine=lookup, name=KNOWLEDGE_TOOL, description="needs two inputs")


async def _run(model: ScriptedChatModel, tools: list, history: Optional[list] = None) -> list:
    agent = create_agent(model=model, tools=tools, middleware=[FirstToolCallMiddleware(KNOWLEDGE_TOOL)])
    result = await agent.ainvoke({"messages": [*(history or []), HumanMessage(content=USER_MESSAGE)]})
    return result["messages"]


@pytest.mark.asyncio
async def test_the_model_is_told_to_call_the_tool_first_and_writes_its_input():
    searches = []
    model = ScriptedChatModel(replies=[
        _tool_call(KNOWLEDGE_TOOL, {"query": "unlock code validity"}),
        AIMessage(content="It is valid for 95 seconds."),
    ])

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert model.tool_choices == [KNOWLEDGE_TOOL, None]
    assert searches == ["unlock code validity"]
    assert messages[-1].content == "It is valid for 95 seconds."


@pytest.mark.asyncio
async def test_only_the_first_move_of_the_latest_message_is_forced():
    searches = []
    earlier_turn = [HumanMessage(content="How do I unlock a bike?"), AIMessage(content="Scan the code on the bike.")]
    model = ScriptedChatModel(replies=[
        _tool_call(KNOWLEDGE_TOOL, {"query": "unlock code validity"}),
        AIMessage(content="It is valid for 95 seconds."),
    ])

    await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)], history=earlier_turn)

    assert model.tool_choices == [KNOWLEDGE_TOOL, None]
    assert len(searches) == 1


@pytest.mark.asyncio
async def test_a_model_that_ignores_the_instruction_gets_the_tool_called_with_the_user_message():
    searches = []
    model = ScriptedChatModel(replies=[
        AIMessage(content="I think it is about a minute."),
        AIMessage(content="It is valid for 95 seconds."),
    ])

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert searches == [USER_MESSAGE]
    assert messages[-1].content == "It is valid for 95 seconds."
    assert not any(m.content == "I think it is about a minute." for m in messages)


@pytest.mark.asyncio
async def test_a_model_that_cannot_be_told_gets_the_tool_called_without_an_extra_model_call():
    searches = []
    model = ScriptedChatModel(
        replies=[AIMessage(content="It is valid for 95 seconds.")],
        supports_tool_choice_values=("auto", "any"),
    )

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert searches == [USER_MESSAGE]
    assert model.tool_choices == [None]
    assert any(isinstance(m, ToolMessage) for m in messages)
    assert messages[-1].content == "It is valid for 95 seconds."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rejection",
    [ValueError("tool_choice of type tool is not supported"), ProviderError(400)],
    ids=["rejected when binding", "rejected by the provider"],
)
async def test_a_provider_that_rejects_the_instruction_gets_the_tool_called_and_the_agent_answers(rejection):
    searches = []
    model = ScriptedChatModel(replies=[AIMessage(content="It is valid for 95 seconds.")], error_when_told=rejection)

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert model.tool_choices == [KNOWLEDGE_TOOL, None]
    assert searches == [USER_MESSAGE]
    assert messages[-1].content == "It is valid for 95 seconds."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [TimeoutError("provider timed out"), ProviderError(429), ProviderError(503),
     ProviderError(401), ProviderError(403), ProviderError(404)],
    ids=["timeout", "rate limited", "unavailable", "bad key", "no model access", "model not found"],
)
async def test_an_outage_or_account_error_fails_the_step_without_calling_the_tool(error):
    searches = []
    model = ScriptedChatModel(replies=[], error_when_told=error)

    with pytest.raises(type(error)):
        await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert model.tool_choices == [KNOWLEDGE_TOOL]
    assert searches == []


@pytest.mark.asyncio
async def test_a_tool_with_several_inputs_is_not_called_with_the_user_message():
    calls = []
    model = ScriptedChatModel(replies=[AIMessage(content="Please give me your order number.")])

    messages = await _run(model, [_two_input_tool(calls)])

    assert calls == []
    assert messages[-1].content == "Please give me your order number."


def _cannot_be_told(reply: str) -> ScriptedChatModel:
    return ScriptedChatModel(replies=[AIMessage(content=reply)], supports_tool_choice_values=("auto", "any"))


@pytest.mark.asyncio
async def test_a_tool_with_no_inputs_is_called_without_any():
    calls = []

    async def list_offers(**kwargs) -> str:
        calls.append(kwargs)
        return "Two offers are open."

    tool = StructuredTool.from_function(coroutine=list_offers, name=KNOWLEDGE_TOOL, description="no inputs")

    messages = await _run(_cannot_be_told("There are two offers."), [tool])

    assert calls == [{}]
    assert messages[-1].content == "There are two offers."


@pytest.mark.asyncio
async def test_a_tool_whose_only_input_is_not_text_is_not_called_with_the_user_message():
    calls = []

    async def lookup(order_number: int) -> str:
        calls.append(order_number)
        return "found"

    tool = StructuredTool.from_function(coroutine=lookup, name=KNOWLEDGE_TOOL, description="number input")

    messages = await _run(_cannot_be_told("Please give me your order number."), [tool])

    assert calls == []
    assert not any(isinstance(message, ToolMessage) for message in messages)
    assert messages[-1].content == "Please give me your order number."


@pytest.mark.asyncio
async def test_an_optional_text_input_is_filled_with_the_user_message():
    searches = []

    async def search(query: Optional[str] = None) -> str:
        searches.append(query)
        return "The unlock code is valid for 95 seconds."

    tool = StructuredTool.from_function(coroutine=search, name=KNOWLEDGE_TOOL, description="optional text")

    await _run(_cannot_be_told("It is valid for 95 seconds."), [tool])

    assert searches == [USER_MESSAGE]


class ChatOllama(ScriptedChatModel):
    """Same class name as the Ollama chat model, which accepts a tool choice but ignores it"""


@pytest.mark.asyncio
async def test_an_ollama_model_is_never_told_and_gets_the_tool_called_directly():
    searches = []
    model = ChatOllama(replies=[AIMessage(content="It is valid for 95 seconds.")])

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert model_can_be_told_which_tool(model) is False
    assert model.tool_choices == [None]
    assert searches == [USER_MESSAGE]
    assert messages[-1].content == "It is valid for 95 seconds."


@pytest.mark.asyncio
async def test_nothing_is_forced_when_the_tool_is_not_offered():
    model = ScriptedChatModel(replies=[AIMessage(content="Hello.")])

    messages = await _run(model, [_recording_tool(OTHER_TOOL, [])])

    assert model.tool_choices == [None]
    assert messages[-1].content == "Hello."


@pytest.mark.parametrize(
    ("choices", "expected"),
    [(None, True), (("auto", "any", "tool"), True), (("auto", "any"), False), ((), False)],
    ids=["not stated", "named tool supported", "named tool missing", "no tool choice"],
)
def test_whether_a_model_can_be_told_which_tool(choices, expected):
    assert model_can_be_told_which_tool(SimpleNamespace(supports_tool_choice_values=choices)) is expected


def test_a_fallback_chain_can_be_told_only_when_every_model_can():
    capable = SimpleNamespace(supports_tool_choice_values=("auto", "any", "tool"))
    unable = SimpleNamespace(supports_tool_choice_values=("auto",))

    assert model_can_be_told_which_tool(SimpleNamespace(models=[capable, capable])) is True
    assert model_can_be_told_which_tool(SimpleNamespace(models=[capable, unable])) is False


@pytest.mark.parametrize(
    ("thinking", "expected"),
    [({"type": "enabled", "budget_tokens": 2000}, False), ({"type": "adaptive"}, False), ({"type": "disabled"}, True), (None, True)],
    ids=["thinking on", "adaptive thinking", "thinking off", "no thinking setting"],
)
def test_an_anthropic_model_with_thinking_on_cannot_be_told(thinking, expected):
    assert model_can_be_told_which_tool(SimpleNamespace(thinking=thinking)) is expected


@pytest.mark.parametrize(
    ("name_field", "model_name", "expected"),
    [
        ("model", "claude-opus-5-5", False),
        ("model", "claude-sonnet-5-5", False),
        ("model", "claude-fable-5-2", False),
        ("model", "claude-mythos-5-1", False),
        ("model_id", "anthropic.claude-sonnet-5-5-v1:0", False),
        ("model", "claude-haiku-5-5", True),
        ("model", "claude-sonnet-4-5", True),
        ("model_name", "gpt-6.1", True),
    ],
)
def test_claude_models_that_reject_a_named_tool_are_not_told(name_field, model_name, expected):
    assert model_can_be_told_which_tool(SimpleNamespace(**{name_field: model_name})) is expected


@pytest.mark.parametrize(
    ("thinking", "expected"),
    [({"type": "enabled", "budget_tokens": 2000}, False), ({"type": "adaptive"}, True), (None, True)],
    ids=["manual thinking", "adaptive thinking", "no thinking"],
)
def test_a_tool_call_is_forced_only_without_manual_thinking(thinking, expected):
    assert can_force_a_tool_call(SimpleNamespace(thinking=thinking)) is expected


def test_manual_thinking_anywhere_in_a_fallback_chain_stops_the_forced_call():
    manual = SimpleNamespace(thinking={"type": "enabled"})

    assert can_force_a_tool_call(SimpleNamespace(models=[SimpleNamespace(), manual])) is False
    assert can_force_a_tool_call(SimpleNamespace(inner=manual)) is False


@pytest.mark.asyncio
async def test_a_model_with_manual_thinking_runs_without_a_forced_call():
    searches = []
    model = ScriptedChatModel(
        replies=[AIMessage(content="Let me answer from what I know.")],
        thinking={"type": "enabled", "budget_tokens": 2000},
    )

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert searches == []
    assert model.tool_choices == [None]
    assert not any(isinstance(m, ToolMessage) for m in messages)
    assert messages[-1].content == "Let me answer from what I know."


@pytest.mark.asyncio
async def test_a_model_with_adaptive_thinking_gets_the_tool_called_directly():
    searches = []
    model = ScriptedChatModel(replies=[AIMessage(content="It is valid for 95 seconds.")], thinking={"type": "adaptive"})

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, searches)])

    assert searches == [USER_MESSAGE]
    assert model.tool_choices == [None]
    assert messages[-1].content == "It is valid for 95 seconds."


def test_only_the_first_model_of_a_fallback_chain_is_checked_for_thinking():
    thinking_model = SimpleNamespace(thinking={"type": "enabled"})
    plain_model = SimpleNamespace()

    assert model_can_be_told_which_tool(SimpleNamespace(models=[plain_model, thinking_model])) is True
    assert model_can_be_told_which_tool(SimpleNamespace(models=[thinking_model, plain_model])) is False


def test_the_model_inside_a_prompt_caching_wrapper_is_the_one_checked():
    thinking_model = SimpleNamespace(thinking={"type": "enabled"})
    unable = SimpleNamespace(supports_tool_choice_values=("auto",))

    assert model_can_be_told_which_tool(SimpleNamespace(inner=thinking_model)) is False
    assert model_can_be_told_which_tool(SimpleNamespace(models=[SimpleNamespace(inner=unable)])) is False
    assert model_can_be_told_which_tool(SimpleNamespace(inner=SimpleNamespace())) is True


async def _run_with_agent_middleware(model: ScriptedChatModel, tools: list, max_iterations: int) -> list:
    """Runs with the agent's own middleware list, including its model-call budget."""
    settings = SimpleNamespace(max_iterations=max_iterations, first_tool=KNOWLEDGE_TOOL)
    agent = create_agent(model=model, tools=tools, middleware=ReActAgentLC._middleware(settings))
    config = {"recursion_limit": ReActAgentLC._recursion_limit(settings)}
    result = await agent.ainvoke({"messages": [HumanMessage(content=USER_MESSAGE)]}, config=config)
    return result["messages"]


@pytest.mark.asyncio
async def test_the_first_call_fits_in_the_agent_budget_and_the_agent_still_answers():
    searches = []
    model = ScriptedChatModel(replies=[
        _tool_call(KNOWLEDGE_TOOL, {"query": "unlock code validity"}),
        AIMessage(content="It is valid for 95 seconds."),
    ])

    messages = await _run_with_agent_middleware(model, [_recording_tool(KNOWLEDGE_TOOL, searches)], max_iterations=1)

    assert model.tool_choices[0] == KNOWLEDGE_TOOL
    assert searches == ["unlock code validity"]
    assert messages[-1].content == "It is valid for 95 seconds."


@pytest.mark.asyncio
async def test_the_first_call_counts_as_a_tool_round_of_the_agent_budget():
    searches, notes = [], []
    model = ScriptedChatModel(replies=[
        _tool_call(KNOWLEDGE_TOOL, {"query": "unlock code validity"}),
        AIMessage(content="It is valid for 95 seconds.", tool_calls=_tool_call(OTHER_TOOL, {"query": "note"}).tool_calls),
    ])
    tools = [_recording_tool(KNOWLEDGE_TOOL, searches), _recording_tool(OTHER_TOOL, notes)]

    messages = await _run_with_agent_middleware(model, tools, max_iterations=1)

    assert searches == ["unlock code validity"]
    assert notes == []
    assert not messages[-1].tool_calls


@pytest.mark.asyncio
async def test_a_direct_first_call_also_fits_in_the_agent_budget():
    searches, notes = [], []
    model = ScriptedChatModel(
        replies=[
            AIMessage(content="", tool_calls=_tool_call(OTHER_TOOL, {"query": "note"}).tool_calls),
            AIMessage(content="It is valid for 95 seconds."),
        ],
        supports_tool_choice_values=("auto", "any"),
    )
    tools = [_recording_tool(KNOWLEDGE_TOOL, searches), _recording_tool(OTHER_TOOL, notes)]

    messages = await _run_with_agent_middleware(model, tools, max_iterations=2)

    assert searches == [USER_MESSAGE]
    assert notes == ["note"]
    assert messages[-1].content == "It is valid for 95 seconds."


@pytest.mark.asyncio
async def test_a_direct_first_call_with_one_round_ends_in_a_reply_within_the_step_limit():
    searches, notes = [], []
    model = ScriptedChatModel(
        replies=[
            AIMessage(content="", tool_calls=_tool_call(OTHER_TOOL, {"query": "note"}).tool_calls),
            AIMessage(content="It is valid for 95 seconds."),
        ],
        supports_tool_choice_values=("auto", "any"),
    )
    tools = [_recording_tool(KNOWLEDGE_TOOL, searches), _recording_tool(OTHER_TOOL, notes)]

    messages = await _run_with_agent_middleware(model, tools, max_iterations=1)

    assert searches == [USER_MESSAGE]
    assert notes == []
    assert not messages[-1].tool_calls


@pytest.mark.asyncio
async def test_a_reply_replaced_by_the_direct_call_keeps_its_usage():
    usage = {"input_tokens": 120, "output_tokens": 15, "total_tokens": 135}
    served_by = {"model_provider": "anthropic", "model_name": "backup-model"}
    model = ScriptedChatModel(replies=[
        AIMessage(content="I will answer without searching.", usage_metadata=usage, response_metadata=served_by),
        AIMessage(content="It is valid for 95 seconds."),
    ])

    messages = await _run(model, [_recording_tool(KNOWLEDGE_TOOL, [])])

    stand_in = next(m for m in messages if isinstance(m, AIMessage) and m.tool_calls)
    assert stand_in.usage_metadata == usage
    assert stand_in.response_metadata["model_name"] == "backup-model"
