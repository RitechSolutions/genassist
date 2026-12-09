"""Makes an agent's first move on each message a call to one chosen tool"""

import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from langchain.agents.middleware.types import AgentMiddleware, ModelResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.core.utils.sensitive_data_utils import redact_sensitive_substrings
from app.core.utils.string_utils import truncate_for_log
from app.modules.workflow.llm.fallback_exceptions import _extract_status_code, is_retryable

logger = logging.getLogger(__name__)

NAMED_TOOL_CHOICE = "tool"
THINKING_ON_TYPES = ("enabled", "adaptive")
MANUAL_THINKING_TYPE = "enabled"
# Claude models that reject a named tool choice on every request, in any provider's id spelling.
REJECTS_NAMED_TOOL = re.compile(r"claude-(?:(?:opus|sonnet)-5[-.]5|(?:fable|mythos)-5[-.][12])(?!\d)")
# How a provider answers a request it rejects as invalid, such as a tool choice it does not support.
REJECTED_REQUEST_STATUSES = (400, 422)
# Raised while the tool choice is set up, before any request is sent.
SETUP_ERRORS = (ValueError, TypeError, NotImplementedError)
MAX_WRAPPED_ERRORS = 5
IGNORES_TOOL_CHOICE = ("ChatOllama",)
CATCH_ALL_INPUT = "kwargs"
TEXT_INPUT_TYPE = "string"


def _wrapped_error(error: BaseException) -> Optional[BaseException]:
    """The error this one was raised from, if any"""
    if error.__cause__ is not None:
        return error.__cause__
    return None if error.__suppress_context__ else error.__context__


def _status_code(error: BaseException) -> Optional[int]:
    """The HTTP status of the error, or of the provider error it wraps"""
    current: Optional[BaseException] = error
    for _ in range(MAX_WRAPPED_ERRORS):
        if current is None:
            return None
        status = _extract_status_code(current)
        if status is not None:
            return status
        current = _wrapped_error(current)
    return None


def _cannot_be_told(error: Exception) -> bool:
    """True when the error means the model rejects being told which tool to call; any other error fails the step"""
    if is_retryable(error):
        return False
    status = _status_code(error)
    if status is not None:
        return status in REJECTED_REQUEST_STATUSES
    return isinstance(error, SETUP_ERRORS)


def _models_behind(model: Any) -> List[Any]:
    """The chat models a fallback chain or a prompt-caching wrapper sends requests to"""
    fallback_models = getattr(model, "models", None)
    if fallback_models:
        return [inner for each_model in fallback_models for inner in _models_behind(each_model)]
    wrapped_model = getattr(model, "inner", None)
    if wrapped_model is not None:
        return _models_behind(wrapped_model)
    return [model]


def _thinking_is_on(model: Any) -> bool:
    """Anthropic rejects a forced tool call while extended thinking is on"""
    thinking = getattr(model, "thinking", None)
    return isinstance(thinking, dict) and thinking.get("type") in THINKING_ON_TYPES


def _uses_manual_thinking(model: Any) -> bool:
    """Anthropic's manual thinking needs the model's own thinking on every tool step, which a forced call lacks"""
    thinking = getattr(model, "thinking", None)
    return isinstance(thinking, dict) and thinking.get("type") == MANUAL_THINKING_TYPE


def can_force_a_tool_call(model: Any) -> bool:
    """False when any model the agent may use runs Anthropic's manual thinking"""
    return not any(_uses_manual_thinking(each_model) for each_model in _models_behind(model))


def _model_name(model: Any) -> str:
    name = getattr(model, "model", None) or getattr(model, "model_id", None) or getattr(model, "model_name", None)
    return str(name or "").lower()


def _ignores_named_tool(model: Any) -> bool:
    """True when the model cannot bind a named tool, or accepts the setting but ignores it"""
    if type(model).__name__ in IGNORES_TOOL_CHOICE:
        return True
    if REJECTS_NAMED_TOOL.search(_model_name(model)):
        return True
    supported_choices = getattr(model, "supports_tool_choice_values", None)
    choices_are_listed = supported_choices is not None
    return choices_are_listed and NAMED_TOOL_CHOICE not in supported_choices


def model_can_be_told_which_tool(model: Any) -> bool:
    """False when any model cannot bind a named tool, or the model tried first has thinking on"""
    models = _models_behind(model)
    if any(_ignores_named_tool(each_model) for each_model in models):
        return False
    return not _thinking_is_on(models[0])


def _messages_since_user_message(messages: List[BaseMessage]) -> List[BaseMessage]:
    user_message_positions = [position for position, message in enumerate(messages) if isinstance(message, HumanMessage)]
    last_user_position = user_message_positions[-1] if user_message_positions else -1
    return messages[last_user_position + 1:]


def _tool_name(tool: Any) -> Optional[str]:
    return tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None)


def _response_messages(response: Any) -> List[Any]:
    return response.result if isinstance(response, ModelResponse) else [response]


def _calls_tool(response: Any, tool_name: str) -> bool:
    return any(
        call.get("name") == tool_name
        for message in _response_messages(response)
        for call in (getattr(message, "tool_calls", None) or [])
    )


def _was_cut_off(response: Any) -> bool:
    """Whether the provider cut the reply off at its output limit, leaving any tool call in it incomplete"""
    # Imported here because react_agent_lc imports this module.
    from app.modules.workflow.agents.react_agent_lc import was_truncated

    return any(was_truncated(message) for message in _response_messages(response))


def _billing_metadata(reply: Any) -> Dict[str, Any]:
    """The reply's provider data without how it ended, which does not describe the call that replaces it"""
    # Imported here because react_agent_lc imports this module.
    from app.modules.workflow.agents.react_agent_lc import STOP_REASON_KEYS

    metadata = getattr(reply, "response_metadata", None) or {}
    return {key: value for key, value in metadata.items() if key not in STOP_REASON_KEYS}


def _with_usage_of(direct_call: ModelResponse, replaced: Optional[Any]) -> ModelResponse:
    """The direct call, carrying the billed usage of the model reply it replaces"""
    if replaced is None:
        return direct_call
    messages = _response_messages(replaced)
    billed = next((message for message in messages if getattr(message, "usage_metadata", None)), None)
    if billed is not None:
        stand_in = direct_call.result[0]
        stand_in.usage_metadata = billed.usage_metadata
        stand_in.response_metadata = _billing_metadata(billed)
    return direct_call


def _input_schema(tool: Any) -> Optional[Tuple[Dict[str, Any], List[str]]]:
    """The tool's inputs and required input names, leaving out the catch-all of a tool with no inputs"""
    try:
        schema = tool.get_input_schema().model_json_schema()
    except Exception:
        return None
    properties = {name: spec for name, spec in (schema.get("properties") or {}).items() if name != CATCH_ALL_INPUT}
    required = [name for name in (schema.get("required") or []) if name in properties]
    return properties, required


def _single_input(properties: Dict[str, Any], required: List[str]) -> Optional[str]:
    """The tool's only required input, or its only input"""
    if len(required) == 1:
        return required[0]
    if len(properties) == 1:
        return next(iter(properties))
    return None


def _accepts_text(spec: Dict[str, Any]) -> bool:
    allowed_types = {spec.get("type")} | {option.get("type") for option in spec.get("anyOf") or []}
    return TEXT_INPUT_TYPE in allowed_types


def _direct_call_args(tool: Any, user_text: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """Arguments that fill the tool from the user's message, or None and the reason it cannot be done"""
    schema = _input_schema(tool)
    if schema is None:
        return None, "its inputs could not be read"
    properties, required = schema
    if not properties:
        return {}, ""
    input_name = _single_input(properties, required)
    if input_name is None:
        return None, "it needs more than one input"
    if not _accepts_text(properties[input_name]):
        return None, f"its input '{input_name}' does not take text"
    return {input_name: user_text}, ""


class FirstToolCallMiddleware(AgentMiddleware):
    """Calls the chosen tool before the agent answers each message"""

    def __init__(self, tool_name: str, user_message: Optional[str] = None):
        super().__init__()
        self.tool_name = tool_name
        self.user_message = user_message
        self.forced_this_run = False

    async def awrap_model_call(self, request, handler):
        if self.forced_this_run or not self._is_first_move(request):
            return await handler(request)
        self.forced_this_run = True
        if not can_force_a_tool_call(request.model):
            logger.warning(
                f"'{self.tool_name}' is not called first: the model uses Anthropic's manual extended thinking, "
                "which rejects a tool call it did not think through; the agent runs as usual"
            )
            return await handler(request)

        response = await self._told_to_call_tool(request, handler)
        if response is not None and self._made_the_call(response):
            return response

        direct_call = self._call_with_user_message(request)
        if direct_call is not None:
            return _with_usage_of(direct_call, response)
        return response if response is not None else await handler(request)

    async def _told_to_call_tool(self, request, handler) -> Optional[Any]:
        """Reply when told to call the tool, None if it cannot be told or refuses; any other error raises"""
        if not model_can_be_told_which_tool(request.model):
            return None
        try:
            response = await handler(request.override(tool_choice=self.tool_name))
        except Exception as error:
            if not _cannot_be_told(error):
                raise
            reason = truncate_for_log(redact_sensitive_substrings(str(error)))
            logger.warning(
                f"The model refused to be told to call '{self.tool_name}' ({type(error).__name__}: {reason}); "
                "calling it with the user's message"
            )
            return None
        if not self._made_the_call(response):
            logger.warning(
                f"The model did not call '{self.tool_name}' when told to, or its reply was cut off; "
                "calling it with the user's message"
            )
        return response

    def _made_the_call(self, response: Any) -> bool:
        """True when the reply holds a whole call to the tool, not one cut off at the output limit"""
        return _calls_tool(response, self.tool_name) and not _was_cut_off(response)

    def _user_text(self, request) -> Optional[str]:
        """What the user typed when the agent step passed it on; otherwise the prompt the agent step sent"""
        if self.user_message:
            return self.user_message
        prompts = [message for message in request.messages if isinstance(message, HumanMessage)]
        return prompts[-1].text if prompts else None

    def _is_first_move(self, request) -> bool:
        tool_offered = any(_tool_name(tool) == self.tool_name for tool in request.tools)
        recent_messages = _messages_since_user_message(request.messages)
        model_moved_already = any(isinstance(message, AIMessage) for message in recent_messages)
        return tool_offered and not model_moved_already

    def _call_with_user_message(self, request) -> Optional[ModelResponse]:
        tool = next(tool for tool in request.tools if _tool_name(tool) == self.tool_name)
        user_text = self._user_text(request)
        if user_text is None:
            logger.warning(f"'{self.tool_name}' cannot be called with the user's message: there is no user message")
            return None
        args, reason = _direct_call_args(tool, user_text)
        if args is None:
            logger.warning(f"'{self.tool_name}' cannot be called with the user's message: {reason}")
            return None
        tool_call = {
            "name": self.tool_name,
            "args": args,
            "id": f"call_{uuid.uuid4().hex}",
            "type": "tool_call",
        }
        return ModelResponse(result=[AIMessage(content="", tool_calls=[tool_call])])
