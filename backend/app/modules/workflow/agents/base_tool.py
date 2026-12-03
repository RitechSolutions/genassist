import inspect
import logging
import weakref
from typing import Any, Callable, Protocol

logger = logging.getLogger(__name__)

FAILURE_SHOWN_TO_USER = "Sorry, this could not be completed. Please check the details and try again."


def is_empty_parameter_value(value: Any) -> bool:
    """Whether a tool argument should count as not provided."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return False


def to_snake_case(not_snake_case):
    final = ''
    for i in range(len(not_snake_case)):
        item = not_snake_case[i]
        next_char_will_be_underscored = False
        if i < len(not_snake_case) - 1:
            next_char_will_be_underscored = (
                not_snake_case[i+1] == "_" or
                not_snake_case[i+1] == " " or
                not_snake_case[i+1].isupper()
            )
        if (item == " " or item == "_") and next_char_will_be_underscored:
            continue
        elif (item == " " or item == "_"):
            final += "_"
        elif item.isupper():
            final += "_"+item.lower()
        else:
            final += item
    if final and final[0] == "_":
        final = final[1:]
    return final

class Tool(Protocol):
    """Protocol for tools"""
    name: str
    description: str
    
    def invoke(self, **kwargs) -> str:
        """Execute the tool with given arguments"""
        ...

class BaseTool(Tool):
    """Base class for tools"""
    screen_results = True

    def __init__(self, node_id: str, name: str, description: str, parameters: dict, function: Callable, return_direct: bool = False, agent_id: str = None, state: Any = None):
        self.node_id = node_id
        self.name = to_snake_case(name)
        self.description = description
        filtered_params = {k: v for k, v in parameters.items() if "session." not in k}
        self.parameters = filtered_params
        self.function = function
        self.return_direct = return_direct
        # Owning agent node and workflow state, bound when the tool is attached to
        # an agent, so each call can be recorded for evaluation.
        self.agent_id = agent_id
        self.state = state

    @property
    def state(self) -> Any:
        """The owning WorkflowState, held weakly so a tool never creates a
        reference cycle back into the state it is serialized inside."""
        return self._state_ref() if self._state_ref is not None else None

    @state.setter
    def state(self, value: Any) -> None:
        if value is None:
            self._state_ref = None
            return
        try:
            self._state_ref = weakref.ref(value)
        except TypeError:
            # Non-weak-referenceable (e.g. a test double): keep a plain reference.
            self._state_ref = lambda v=value: v

    async def invoke(self, **kwargs) -> Any:
        """Execute the tool with the given arguments.

        A tool's underlying function is a node's ``execute`` method. When that node
        fails it no longer raises — it returns a failure envelope (or an HTTP-error
        body / None). Detect that here and hand the agent an explicit error
        observation instead of the raw ``None``/error dict, so the agent does not
        silently treat the failure as success (e.g. claim a Zendesk ticket was
        created when it never was). Successful results pass through unchanged.

        A call whose required parameters are missing or empty is refused before
        the function runs, so the agent is told to collect the values instead of
        the node acting on blanks.
        """
        # Imported lazily to avoid any import-time coupling with the engine package.
        from app.modules.workflow.engine.node_result import is_input_rejection, is_node_failure
        from app.modules.workflow.engine.workflow_state import WorkflowPausedException

        missing_parameters = self._missing_required_parameters(kwargs)
        if missing_parameters:
            return self._refuse_missing_parameters(kwargs, missing_parameters)

        try:
            result = self.function({"parameters": kwargs})
            if inspect.isawaitable(result):
                result = await result
        except WorkflowPausedException:
            # Human-in-the-loop: the tool paused for human input. It was used but
            # has not completed, so record it as paused (counts as used, not
            # successful) before the pause propagates.
            self._record_event(kwargs, None, status="paused", error=None)
            raise
        except Exception as exc:
            self._record_event(kwargs, None, status="failed", error=str(exc))
            raise

        failure = is_node_failure(result)
        if failure is not None:
            reason = failure.get("error") or "the tool did not complete its action"
            self._record_event(kwargs, result, status="failed", error=reason)
            if self.return_direct:
                return self._failure_shown_to_user(reason)
            finished_steps = (failure.get("details") or {}).get("finished_steps")
            if finished_steps:
                return self._partly_run_observation(reason, finished_steps)
            if is_input_rejection(failure):
                return self._refused_input_observation(reason)
            logger.warning("Tool '%s' (node %s) failed: %s", self.name, self.node_id, reason)
            return (
                f"ERROR: the '{self.name}' tool did not complete successfully and no "
                f"action was taken. Reason: {reason}. Do not tell the user this "
                f"succeeded — report that it could not be completed."
            )
        self._record_event(kwargs, result, status="succeeded", error=None)
        if self.return_direct or not self.screen_results:
            return result
        from app.modules.workflow.guardrails.turn import screen_tool_result

        return await screen_tool_result(self, result)

    def _missing_required_parameters(self, arguments: dict) -> list:
        """Names of required parameters that were not given a usable value.

        Skipped for return_direct tools: their result ends the agent loop, so the
        model could never act on a refusal.
        """
        if self.return_direct:
            return []
        missing = []
        for name, info in self.parameters.items():
            is_required = isinstance(info, dict) and bool(info.get("required", False))
            if is_required and is_empty_parameter_value(arguments.get(name)):
                missing.append(name)
        return missing

    def _refuse_missing_parameters(self, arguments: dict, missing: list) -> str:
        """Record the refused call and tell the agent what it still needs."""
        fields = ", ".join(missing)
        reason = f"required parameters are missing or empty: {fields}"
        logger.warning("Tool '%s' (node %s) not run: %s", self.name, self.node_id, reason)
        self._record_event(arguments, None, status="failed", error=reason)
        return (
            f"ERROR: the '{self.name}' tool was not run and no action was taken. "
            f"Required parameters are missing or empty: {fields}. Collect these values "
            f"(ask the user if you do not have them), then call the tool again."
        )

    def _failure_shown_to_user(self, reason: str) -> str:
        """Reply of a return_direct tool that failed: it goes to the user as written, so it holds no instructions."""
        logger.warning("Tool '%s' (node %s) failed: %s", self.name, self.node_id, reason)
        return FAILURE_SHOWN_TO_USER

    def _partly_run_observation(self, reason: str, finished_steps: list[str]) -> str:
        """Tell the agent which steps already ran, so it does not repeat their actions."""
        logger.warning("Tool '%s' (node %s) partly ran: %s", self.name, self.node_id, reason)
        steps = ", ".join(finished_steps)
        return (
            f"ERROR: the '{self.name}' tool only partly ran. These steps finished: {steps}. "
            f"Failed: {reason}. Do not call the tool again if a finished step "
            f"already did what the user asked; tell the user what was done and what was not."
        )

    def _refused_input_observation(self, reason: str) -> str:
        """Tell the agent a value was refused, so it corrects the value instead of reporting a failure."""
        logger.warning("Tool '%s' (node %s) not run: %s", self.name, self.node_id, reason)
        return (
            f"ERROR: the '{self.name}' tool was not run and no action was taken. {reason}. "
            f"Correct the value (ask the user if you do not have it), then call the tool again. "
            f"This is not a failure, so do not tell the user that anything failed."
        )

    def _record_event(self, arguments: dict, result: Any, *, status: str, error: str = None) -> None:
        """Record this call on the workflow state; never let telemetry break execution."""
        state = self.state
        if state is None or not hasattr(state, "add_tool_event"):
            return
        try:
            state.add_tool_event(
                agent_id=self.agent_id,
                tool_id=self.node_id,
                tool_name=self.name,
                arguments=arguments,
                result=result,
                status=status,
                error=error,
            )
        except Exception:
            logger.debug("Failed to record tool event for '%s'", self.name, exc_info=True)
