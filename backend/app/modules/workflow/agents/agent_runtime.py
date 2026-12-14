"""Shared agent invocation path"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union

from langchain_core.messages import SystemMessage

from app.modules.workflow.agents.document_attachments import turn_documents_block, with_documents
from app.modules.workflow.agents.image_attachments import IMAGE_ONLY_PROMPT, image_content_blocks
from app.modules.workflow.agents.react_agent import ReActAgent
from app.modules.workflow.agents.react_agent_lc import ReActAgentLC
from app.modules.workflow.agents.simple_tool_agent import SimpleToolAgent
from app.modules.workflow.agents.tool_agent import ToolAgent
from app.modules.workflow.llm.prompt_caching_chat_model import build_cacheable_system_message
from app.modules.workflow.llm.provider import LLMProvider

if TYPE_CHECKING:
    from app.core.turn_stream import TokenSink
    from app.modules.workflow.engine.workflow_state import WorkflowState

logger = logging.getLogger(__name__)


@dataclass
class AgentRunResult:
    """Normalized outcome of one agent invocation"""

    response: Any
    steps: List[Any]
    tools_used: List[Any]
    status: Optional[str]
    error: Optional[str]
    raw: Dict[str, Any]
    llm_model: Any


def _react_system_prompt(
    system_prompt: str, stable_volatile_parts: Optional[tuple[str, str]], llm_model: Any
) -> tuple[Union[str, SystemMessage], tuple[bool, Optional[str]]]:
    """A cacheable prefix plus its volatile tail, or the full string when ineligible,
    together with the (applied, reason) decision that produced it"""
    from app.modules.workflow.engine import prompt_cache_diagnostics as diagnostics

    applied, reason = diagnostics.cache_split_decision(stable_volatile_parts, llm_model)
    if not applied:
        return system_prompt, (False, reason)

    stable, volatile = stable_volatile_parts
    return build_cacheable_system_message(stable, volatile), (True, None)


def _turn_images(state: "WorkflowState", node_id: str) -> List[Dict[str, Any]]:
    """Image content blocks for the images the visitor sent with this turn.

    An image that cannot be read is left out rather than failing the agent's reply.
    """
    get_value = getattr(state, "get_value", None)
    if get_value is None:
        return []
    try:
        return image_content_blocks(get_value("attachments", []))
    except OSError as e:
        logger.warning("Agent node %s: an attached image could not be read, answering without images: %s", node_id, e)
        return []


def _log_run_usage(agent_type: str, node_id: str, result: Any) -> None:
    """One line per agent run with the numbers a cost question starts from: how many
    model calls the turn took and what they read and wrote. Best effort, never raises."""
    try:
        usage = result.get("llm_usage") if isinstance(result, dict) else None
        if not usage:
            return
        from app.core.utils.llm_usage_utils import extract_cache_tokens

        entries = [u for u in usage if isinstance(u, dict)]
        input_tokens = sum(int(u.get("input_tokens") or 0) for u in entries)
        output_tokens = sum(int(u.get("output_tokens") or 0) for u in entries)
        cached = sum(extract_cache_tokens(u.get("token_details"))[0] for u in entries)
        logger.info(
            "Agent run %s node=%s: %d model calls, %d input tokens (%d read from cache), %d output tokens",
            agent_type,
            node_id,
            len(entries),
            input_tokens,
            cached,
            output_tokens,
        )
    except Exception:
        logger.debug("Could not summarise the run's LLM usage", exc_info=True)


async def run_agent_once(
    *,
    state: "WorkflowState",
    node_id: str,
    provider_id: Optional[str],
    fallback_chain_id: Optional[str],
    agent_type: str,
    system_prompt: str,
    user_prompt: str,
    tools: List[Any],
    max_iterations: int,
    chat_history: Optional[List[Any]] = None,
    llm_model: Any = None,
    stable_volatile_parts: Optional[tuple[str, str]] = None,
    stable_tool_names: Optional[frozenset[str]] = None,
    prompt_caching_enabled: bool = False,
    on_token: Optional["TokenSink"] = None,
    min_max_tokens: Optional[int] = None,
    first_tool: Optional[str] = None,
    user_message: Optional[str] = None,
) -> AgentRunResult:
    """Pick the LLM if needed, create the agent for ``agent_type``, run it once,
    add its token usage to ``state``, and return a normalized result.
    ``min_max_tokens`` raises the provider's output limit for this agent (see LLMProvider).
    ``first_tool`` is called before each answer, with ``user_message`` when the model does
    not write its input; only ReActAgentLC supports them"""
    if llm_model is None:
        from app.dependencies.injector import injector

        llm_provider = injector.get(LLMProvider)
        llm_model = await llm_provider.get_model_for_node(
            provider_id, fallback_chain_id, prompt_caching_enabled, min_max_tokens=min_max_tokens
        )
        logger.info("Agent type selected: %s, LLM model: %s", agent_type, llm_model)

    # The decision always reads back the branch's own split outcome, so the diagnostic
    # can never claim caching that did not happen.
    decision: tuple[bool, Optional[str]] = (False, None)
    mode_never_splits = False

    if agent_type == "ReActAgent":
        agent = ReActAgent(
            llm_model=llm_model,
            system_prompt=system_prompt,
            tools=tools,
            max_iterations=max_iterations,
        )
        mode_never_splits = True
    elif agent_type == "ReActAgentLC":
        react_prompt, decision = _react_system_prompt(system_prompt, stable_volatile_parts, llm_model)
        agent = ReActAgentLC(
            llm_model=llm_model,
            system_prompt=react_prompt,
            tools=tools,
            max_iterations=max_iterations,
            on_token=on_token,
            first_tool=first_tool,
            user_message=user_message,
        )
    elif agent_type == "SimpleToolExecutor":
        agent = SimpleToolAgent(
            llm_model=llm_model,
            system_prompt=system_prompt,
            tools=tools,
        )
        mode_never_splits = True
    else:
        agent = ToolAgent(
            llm_model=llm_model,
            system_prompt=system_prompt,
            tools=tools,
            max_iterations=max_iterations,
            stable_volatile_parts=stable_volatile_parts,
            stable_tool_names=stable_tool_names,
        )
        # The agent's own stored decision, so a change to its split rule carries over here.
        decision = agent.cache_split_decision

    applied, split_reason = decision
    # A withheld verdict is config-truth and lands before the call; "applied" waits
    # until the invocation returns, so a failed run leaves no misleading marker
    if prompt_caching_enabled and not applied:
        from app.modules.workflow.engine import prompt_cache_diagnostics as diagnostics

        reason = diagnostics.REASON_UNSUPPORTED_MODE if mode_never_splits else split_reason
        diagnostics.record(state, node_id, applied=False, reason=reason)

    images = _turn_images(state, node_id)
    agent.images = images
    # Documents attached this turn go into the message as text (with a stand-in when the
    # user sent only a document); a message with only images gets the image stand-in.
    documents = await turn_documents_block(state)
    if documents:
        user_prompt = with_documents(user_prompt, documents)
    elif images and not (user_prompt or "").strip():
        user_prompt = IMAGE_ONLY_PROMPT

    result = await agent.invoke(user_prompt, chat_history=chat_history or [])
    logger.debug("Agent result: %s", result)

    from app.modules.workflow.engine.llm_usage_tracking import merge_llm_usage_from_result

    await merge_llm_usage_from_result(state, result, node_id, provider_id, prompt_caching_enabled)
    _log_run_usage(agent_type, node_id, result)

    if prompt_caching_enabled and applied and not (result.get("status") == "error" and not result.get("llm_usage")):
        from app.modules.workflow.engine import prompt_cache_diagnostics as diagnostics

        diagnostics.record(state, node_id, applied=True)

    steps_key = "reasoning_steps" if agent_type in ["ReActAgent", "ReActAgentLC"] else "steps"

    return AgentRunResult(
        response=result.get("response"),
        steps=result.get(steps_key, []),
        tools_used=result.get("tools_used", []),
        status=result.get("status"),
        error=result.get("error"),
        raw=result,
        llm_model=llm_model,
    )
