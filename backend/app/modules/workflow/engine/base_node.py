"""
Base node class for workflow execution with state management.
"""

import logging
import time
from abc import ABC, abstractmethod
from contextlib import nullcontext
from typing import Any, Dict, List, Literal, Optional

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app.core import turn_stream
from app.core.exceptions.error_messages import ErrorKey, get_error_message
from app.core.exceptions.error_policy import (
    client_safe_error_detail,
    exception_location,
    sanitize_error_detail,
)
from app.core.exceptions.exception_classes import AppException
from app.core.observability.otel import (
    is_otel_runtime_enabled,
    record_workflow_node_duration,
)
from app.core.utils.sensitive_data_utils import redact_sensitive_substrings
from app.core.utils.string_utils import truncate_for_log
from app.modules.workflow.engine.entry_nodes import is_entry_node_type
from app.modules.workflow.engine.loops import LOOP_BODY_HANDLE
from app.modules.workflow.engine.node_result import is_node_failure, node_failure
from app.modules.workflow.engine.utils import describe_exception, extract_code_params, replace_config_vars
from app.modules.workflow.engine.workflow_state import WorkflowState

logger = logging.getLogger(__name__)

# Node types whose work the chat widget may label. Only the coarse kind leaves the backend;
# node names, ids and types never do, and unlisted types send nothing.
_NODE_ACTIVITY_KINDS: dict[str, turn_stream.ActivityKind] = {
    "knowledgeBaseNode": "knowledge",
    "apiToolNode": "tool",
    "openApiNode": "tool",
    "pythonCodeNode": "tool",
    "sqlNode": "tool",
    "webSearchNode": "tool",
    "webScraperNode": "tool",
    "slackMessageNode": "tool",
    "gmailNode": "tool",
    "readMailsNode": "tool",
    "calendarEventNode": "tool",
    "whatsappToolNode": "tool",
    "zendeskTicketNode": "tool",
    "salesforceCaseNode": "tool",
    "jiraNode": "tool",
    "createWorkflowScheduleNode": "tool",
    "mlModelInferenceNode": "tool",
    "toolBuilderNode": "tool",
}


def _emit_node_activity(node_type: str, phase: turn_stream.ActivityPhase) -> None:
    kind = _NODE_ACTIVITY_KINDS.get(node_type)
    if kind:
        turn_stream.emit_activity(kind, phase)


class BaseNode(ABC):
    """
    Base class for all workflow nodes.

    This class provides:
    - State management access
    - Configuration handling
    - Execution tracking
    - Input/output processing
    """

    # Subclasses may opt into publishing only explicitly approved exception
    # details in workflow-test results. Most nodes retain their existing error
    # behavior until they are migrated deliberately.
    client_safe_failure_messages = False
    handles_provider_refusals = False

    def __init__(self, node_id: str, node_config: Dict[str, Any], state: WorkflowState):
        """
        Initialize the base node.

        Args:
            node_id: Unique identifier for the node
            node_config: Configuration data for the node
            state: Workflow state instance
        """
        self.node_id = node_id
        self.node_config = node_config or {}
        self.node_data: dict[str, Any] = node_config.get("data", {})
        self.state = state
        self.input_data = None
        self.output_data = None
        self.execution_start_time: Optional[float] = None
        self.execution_end_time: Optional[float] = None
        self.code_params: Dict[str, Any] = {}
        self.direct_input: Any = None
        # Set by the engine when it builds the node for a run; None when the node
        # is built as an agent tool. Lets a node run part of the graph (Loop).
        self.engine: Any = None

        # Validate configuration
        self._validate_config()

    def _validate_config(self) -> None:
        """Validate node configuration. Override in subclasses for custom validation."""
        if not self.node_id:
            raise ValueError("Node ID is required")
        if not self.node_config:
            logger.warning(f"Node {self.node_id} has no configuration")

    def _unresolved_config_fields(self) -> set[str]:
        """Return config fields a subclass must resolve during processing."""
        return set()

    def _resolve_config_data(
        self,
        source_output: Any,
        direct_input: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Resolve config variables while preserving subclass-owned fields."""
        config_data = self.node_config.get("data", {})
        unresolved_fields = self._unresolved_config_fields()
        config_to_resolve = {
            key: value
            for key, value in config_data.items()
            if key not in unresolved_fields
        }
        resolved_config_data, replacements = replace_config_vars(
            config=config_to_resolve,
            state=self.state,
            source_output=source_output,
            direct_input=direct_input,
        )
        resolved_config_data.update(
            {
                key: config_data[key]
                for key in unresolved_fields
                if key in config_data
            }
        )
        return resolved_config_data, replacements

    def get_name(self) -> str:
        """Get the node name from configuration."""
        return self.node_data.get("name", f"Node_{self.node_id}")

    def get_last_node_output(self) -> Any:
        """Get the output of the last node."""
        return self.state.get_last_node_output()

    def get_node_data(self) -> dict:
        """Get the node data from configuration."""
        return self.node_data

    def get_type(self) -> str:
        """Get the node type from configuration."""
        return self.node_config.get("type", "unknown")

    def is_deactivated(self) -> bool:
        """Whether the user has deactivated (bypassed) this node in the editor.

        A deactivated node does not run its own logic at execution time. The
        engine instead forwards the node's resolved input straight through as
        its output, so the workflow behaves as if the node were not present and
        data flows from the upstream node directly to the downstream node(s).
        The flag is stored on the node's ``data`` in the workflow's ``nodes``
        JSONB column, so it is persisted with the workflow.
        """
        return bool(self.node_data.get("deactivated", False))

    def get_bypass_next_nodes(self) -> Optional[List[str]]:
        """Nodes to continue with when this node is deactivated.

        ``None`` (the default) means every connected node. A node whose outputs
        are not all "what comes next" (a Loop's body) overrides this.
        """
        return None

    def get_node_config(self, node_id: str):
        """Get the node config and type."""
        workflow = self.state.workflow
        node_config = next(node for node in workflow["nodes"] if node["id"] == node_id)
        node_type = node_config.get("type", "")
        return node_config, node_type

    def get_handlers(self) -> list:
        """Get the node handlers from configuration."""
        return self.node_data.get("handlers", [])

    def get_description(self) -> str:
        """Get the node description from configuration."""
        return self.node_data.get("description", "")

    def get_input_schema(self) -> dict:
        """Get the node input schema from configuration."""
        return self.node_data.get("inputSchema", {})

    def get_state(self) -> WorkflowState:
        """Get the workflow state."""
        return self.state

    def set_node_output(self, output: Any) -> None:
        """Set the node output and save to state."""
        self.output_data = output
        self.state.set_node_output(self.node_id, output)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Node %s output set: %s", self.node_id, redact_sensitive_substrings(truncate_for_log(str(output))))

    def set_node_input(self, input_data: Any) -> None:
        """Set the node input and save to state."""
        self.input_data = input_data
        self.state.set_node_input(self.node_id, input_data)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Node %s input set: %s", self.node_id, redact_sensitive_substrings(truncate_for_log(str(input_data))))

    def get_input(self) -> Any:
        """Get the current input data."""
        return self.input_data

    def get_output(self) -> Any:
        """Get the current output data."""
        return self.output_data

    def get_memory(self):
        """Get the conversation memory."""
        return self.state.get_memory()

    def get_session_context(self) -> dict:
        """Get the session context (session data) from workflow state."""
        return self.state.get_session()

    def _is_unused_entry_source(self, source_id: str) -> bool:
        """True for an entry node (Chat Input / Webhook Trigger) that did not
        start this run. It never executes, so waiting on it would hang the
        downstream node and reading it would yield nothing."""
        entry_node_id = getattr(self.state, "entry_node_id", None)
        if not entry_node_id or source_id == entry_node_id:
            return False
        _, node_type = self.get_node_config(source_id)
        return is_entry_node_type(node_type)

    def get_source_nodes(self) -> List[str]:
        """Get all source nodes connected to this next node."""
        target_edges = self.state.target_edges
        incoming_edges = target_edges.get(self.node_id, [])
        source_nodes = []
        for edge in incoming_edges:
            source_id = edge.get("source")
            if source_id:
                _, node_type = self.get_node_config(source_id)
                if (
                    "toolBuilderNode" in node_type
                    or "mcpNode" in node_type
                    or "subAgentNode" in node_type
                    or "workflowBuilderToolsNode" in node_type
                ):
                    continue
                if self._is_unused_entry_source(source_id):
                    continue
                source_nodes.append(source_id)

        logger.debug(f"Found {len(source_nodes)} source nodes for next node {self.node_id}: {source_nodes}")
        return source_nodes

    def is_source_ready(self, source_id: str) -> bool:
        """Whether a source node has finished, so its output is there to read.

        A Loop keeps the pass context in its output while it iterates. That is
        for its body only: to every other node the loop has no output until it
        has finished, however long a parallel branch has been waiting for it.
        """
        if self.state.get_node_output(source_id) is None:
            return False
        if source_id not in self.state.active_loops:
            return True
        return any(
            edge.get("source") == source_id and edge.get("sourceHandle") == LOOP_BODY_HANDLE
            for edge in self.state.target_edges.get(self.node_id, [])
        )

    def check_if_requirement_satisfied(self) -> bool:
        """
        Check if all requirements for this node are satisfied.

        This method can be overridden by subclasses to implement
        custom requirement checking logic.

        Returns:
            True if all requirements are satisfied, False otherwise
        """
        source_nodes = self.get_source_nodes()

        # Check if all source nodes have outputs
        for source_id in source_nodes:
            if not self.is_source_ready(source_id):
                logger.debug(f"Source node {source_id} not ready for next node {self.node_id}")
                return False

        logger.debug(f"All requirements satisfied for node: {self.node_id}")
        return True

    def start_execution(self) -> None:
        """Start node execution tracking."""
        self.execution_start_time = time.time()
        self.state.start_node_execution(self.node_id)
        logger.debug(f"Node {self.node_id} execution started")

    def complete_execution(self, error: Optional[str] = None) -> None:
        """Complete node execution tracking."""
        self.execution_end_time = time.time()
        if error:
            self.state.complete_node_execution(self.node_id, self.output_data, error)
        else:
            self.state.complete_node_execution(self.node_id, self.output_data, None)
        logger.debug(f"Node {self.node_id} execution completed")

    def get_execution_time(self) -> float:
        """Get the execution time in seconds."""
        if self.execution_start_time and self.execution_end_time:
            return self.execution_end_time - self.execution_start_time
        return 0.0

    async def dummy_process(self, config: Optional[Dict[str, Any]] = None, node_input: Any = None) -> Any:
        if config is None:
            config = {}
        logger.info(f"Dummy process called for node {self.node_id}")
        logger.debug(f"Node input: {node_input}")
        logger.info("Node config: %s", truncate_for_log(str(config)))
        return f"Success on node_input: {node_input}"

    def _instantiate_workflow_node(self, node_id: Any) -> Optional["BaseNode"]:
        """The node object for ``node_id`` in this workflow, or None (logged) when the
        workflow, the node or its type is unknown"""
        from app.modules.workflow.engine.workflow_engine import WorkflowEngine

        workflow = self.get_state().workflow
        if not workflow:
            logger.warning("No workflow found in state for node %s", self.node_id)
            return None
        node_config = next((n for n in workflow.get("nodes", []) if n["id"] == node_id), None)
        if not node_config:
            logger.warning("Node config not found for node %s", node_id)
            return None
        node_type = node_config.get("type", "")
        node_class = WorkflowEngine._node_registry.get(node_type)
        if not node_class:
            logger.warning("Unknown node type: %s for node %s", node_type, node_id)
            return None
        return node_class(node_id, node_config, self.get_state())

    def attached_tool_nodes(self) -> list:
        """The node objects wired into this node's tools handle, in edge order"""
        target_edges = getattr(self.get_state(), "target_edges", None) or {}
        nodes = []
        for edge in target_edges.get(self.node_id, []):
            if "tools" not in (edge.get("targetHandle") or ""):
                continue
            node = self._instantiate_workflow_node(edge.get("source"))
            if node is not None:
                nodes.append(node)
        return nodes

    def get_connected_nodes(self, tag: Literal["tools", "starter", "true", "false", "default"]) -> list:
        """
        Get connected source nodes, optionally filtered by target handle, in BaseTool format.

        This method finds all nodes connected to this node through incoming edges
        and converts them to BaseTool format similar to the old workflow system.

        Args:
            target_handle: Optional target handle to filter edges (e.g., "input_tools")

        Returns:
            List of BaseTool objects for connected source nodes
        """

        connected_nodes = []

        # Get target edges information from the workflow state
        target_edges = self.state.target_edges
        source_edges = self.state.source_edges

        # Get all incoming edges for this node
        incoming_edges = target_edges.get(self.node_id, [])
        outgoing_edges = source_edges.get(self.node_id, [])

        all_edges = incoming_edges + outgoing_edges

        if not all_edges:
            logger.debug("No edges found for node %s", self.node_id)
            return []

        # Process each incoming edge
        for edge in incoming_edges:
            edge_target_handle = edge.get("targetHandle", "")

            if tag not in edge_target_handle:
                continue

            # Check if this is a "tools" type connection (for tools)
            if "tools" in edge_target_handle:
                from app.modules.workflow.agents.base_tool import BaseTool

                source_node_id = edge.get("source")
                node = self._instantiate_workflow_node(source_node_id)
                if node is None:
                    continue

                if node:
                    # Check if node exposes multiple tools (e.g., MCP node)
                    if hasattr(node, "get_tools") and callable(getattr(node, "get_tools")):
                        # Node exposes multiple tools (e.g. MCP)
                        tools = node.get_tools()
                        for t in tools:
                            t.agent_id = self.node_id
                            t.state = self.get_state()
                        connected_nodes.extend(tools)
                        logger.debug("Added %d tools from node %s", len(tools), source_node_id)
                    else:
                        # Standard single tool node
                        tool = BaseTool(
                            node_id=source_node_id,
                            name=node.get_name(),
                            description=node.get_description(),
                            parameters=node.get_input_schema(),
                            return_direct=node.get_node_data().get("returnDirect", False),
                            function=node.execute,
                            agent_id=self.node_id,
                            state=self.get_state(),
                        )
                        if node.get_node_data().get("skipToolResultCheck"):
                            tool.screen_results = False

                        connected_nodes.append(tool)
                        logger.debug("Added tool: %s from node %s", tool.name, source_node_id)

            else:
                source_node_id = edge.get("target")
                connected_nodes.append(source_node_id)
        for edge in outgoing_edges:
            edge_source_handle = edge.get("sourceHandle", "")
            if tag not in edge_source_handle:
                continue
            source_node_id = edge.get("target")
            connected_nodes.append(source_node_id)

        return connected_nodes

    async def execute(self, direct_input: Any = None) -> Any:  # pylint: disable=unused-argument
        """
        Execute the node with the given input data.

        This method:
        1. Sets up execution tracking
        2. Processes input data
        3. Calls the abstract process method with resolved config
        4. Tracks execution completion
        5. Returns the output

        Args:
            input_data: Input data for the node

        Returns:
            The processed output from the node
        """
        t0 = time.perf_counter()
        success = False
        span_cm = (
            trace.get_tracer(__name__).start_as_current_span(
                "workflow.node.execute",
                attributes={
                    "genassist.node.id": self.node_id,
                    "genassist.node.type": self.get_type(),
                    "genassist.workflow.id": str(self.state.workflow_id or ""),
                    "genassist.workflow.execution_id": str(getattr(self.state, "execution_id", "") or ""),
                },
            )
            if is_otel_runtime_enabled()
            else nullcontext()
        )

        path_token = turn_stream.node_path.set((*turn_stream.node_path.get(), self.node_id))
        _emit_node_activity(self.get_type(), "start")
        try:
            with span_cm as span:
                try:
                    # Start execution tracking
                    self.start_execution()
                    self.direct_input = direct_input

                    # Resolve configuration template variables
                    source_output = self.get_input_from_source()
                    resolved_config_data, replacements = self._resolve_config_data(
                        source_output,
                        direct_input,
                    )

                    # Log replacements for debugging
                    if replacements and logger.isEnabledFor(logging.DEBUG):
                        logger.debug(
                            "Node %s variable replacements: %s",
                            self.node_id,
                            redact_sensitive_substrings(truncate_for_log(str(replacements))),
                        )

                    # Extract params.get("varName") references from code fields
                    # so Python scripts can access them at execution time
                    self.code_params = extract_code_params(
                        data=resolved_config_data,
                        state=self.state,
                        source_output=source_output,
                        direct_input=direct_input,
                    )
                    if self.code_params:
                        logger.debug(
                            "Node %s code params: %s",
                            self.node_id,
                            redact_sensitive_substrings(str(self.code_params)),
                        )

                    self.set_node_input(replacements)
                    # Process the node (implemented by subclasses)
                    result = await self.process(resolved_config_data)

                    # A node can also fail WITHOUT raising — by returning an error
                    # envelope, an HTTP-500-style body, or a swallowed None. Detect
                    # that here so the failure is recorded, while still letting the
                    # workflow continue with the node's (partial) output so the user
                    # keeps getting a response. See node_result.is_node_failure.
                    failure = is_node_failure(result)
                    if failure is not None:
                        if self.handles_provider_refusals:
                            from app.modules.workflow.guardrails.turn import refusal_output

                            failure["output"] = refusal_output(self, failure)
                        if span is not None and span.is_recording():
                            reason = truncate_for_log(redact_sensitive_substrings(str(failure.get("error"))), 500)
                            span.set_status(Status(StatusCode.ERROR, reason))
                        flow_output = failure.get("output")
                        if flow_output is not None:
                            self.set_node_output(flow_output)
                        self.state.annotate_node_execution(self.node_id, failure_code=failure.get("code"))
                        self.complete_execution(error=failure.get("error"))
                        # Return the RAW result (not the unwrapped output) so a caller
                        # using this node as a tool can itself detect the failure.
                        return result

                    # Set output data
                    if result is not None:
                        self.set_node_output(result)

                    # Complete execution tracking
                    self.complete_execution()
                    success = True
                    return result

                except Exception as e:
                    safe_location = None
                    if self.client_safe_failure_messages:
                        if isinstance(e, AppException):
                            error_reason = client_safe_error_detail(e)
                            if not error_reason and e.error_key != ErrorKey.INTERNAL_ERROR:
                                error_reason = get_error_message(
                                    e.error_key,
                                    error_variables=e.error_variables,
                                )
                        else:
                            error_reason = None
                        error_reason = error_reason or get_error_message(ErrorKey.ML_EXTRACT_FAILED)
                        log_reason = sanitize_error_detail(
                            str(redact_sensitive_substrings(describe_exception(e))),
                            max_len=2_000,
                        ) or type(e).__name__
                        safe_location = exception_location(e)
                    else:
                        # Masked and capped: this text reaches the run status, the trace and the agent
                        error_reason = truncate_for_log(redact_sensitive_substrings(describe_exception(e)), 500)
                        log_reason = error_reason

                    if span is not None and span.is_recording():
                        if self.client_safe_failure_messages:
                            span.add_event(
                                "exception",
                                {
                                    "exception.type": type(e).__name__,
                                    "exception.message": log_reason,
                                    "genassist.exception.location": safe_location,
                                },
                            )
                            span.set_status(Status(StatusCode.ERROR, log_reason))
                        else:
                            span.record_exception(e)
                            span.set_status(Status(StatusCode.ERROR, log_reason))

                    error_msg = f"Error executing node {self.node_id}: {error_reason}"
                    if self.client_safe_failure_messages:
                        # Full tracebacks repeat the raw exception message and
                        # may include driver credentials. Keep a safe diagnostic
                        # plus the exception type and innermost code location.
                        logger.error(
                            "Error executing node %s: %s (%s)",
                            self.node_id,
                            log_reason,
                            safe_location,
                        )
                    else:
                        logger.error(
                            "Error executing node %s: %s",
                            self.node_id,
                            log_reason,
                            exc_info=True,
                        )
                    self.complete_execution(error=error_msg)
                    # Return a detectable failure envelope (not None) so a caller using
                    # this node as a tool learns it failed. Downstream engine flow is
                    # unchanged: no node output was stored and the envelope carries no
                    # `next_nodes` key.
                    return node_failure(error_msg, code=500)
        finally:
            record_workflow_node_duration(self.get_type(), time.perf_counter() - t0, success)
            _emit_node_activity(self.get_type(), "end")
            turn_stream.end_reply(self.node_id)
            turn_stream.node_path.reset(path_token)

    @abstractmethod
    async def process(self, config: Dict[str, Any]) -> Any:
        """
        Process the node with the resolved configuration.

        This is the main method that subclasses must implement.
        The config parameter contains the node configuration with all
        template variables resolved to their actual values.

        Args:
            config: The resolved configuration for the node

        Returns:
            The processed output from the node
        """
        raise NotImplementedError("Subclasses must implement the process method")

    def chat_token_sink(self) -> Optional[turn_stream.TokenSink]:
        """Where this node streams its reply text in a streamed chat turn, or None"""
        stream = turn_stream.current_stream.get()
        if stream is None or not self.state.registry_managed:
            return None
        types = {node["id"]: node.get("type") for node in self.state.workflow.get("nodes", [])}
        feeds_output = any(
            types.get(edge.get("target")) == "chatOutputNode" for edge in self.state.source_edges.get(self.node_id, [])
        )
        return stream.text_sink(self.node_id) if feeds_output else None

    def get_input_from_source(self) -> Any:
        """
        Get the output from the last connected source node.

        This method finds the most recently connected source node and returns its output.
        If multiple source nodes are connected, it returns the output from the last one
        (which would typically be the most recent in the execution order).

        Returns:
            The output from the last connected source node, or None if no sources
        """
        all_target_edges = self.get_state().target_edges
        target_edges = all_target_edges.get(self.node_id, [])
        input_edges = [
            edge
            for edge in target_edges
            if edge.get("targetHandle", "") == "input" and not self._is_unused_entry_source(edge["source"])
        ]
        if not input_edges:
            logger.debug("No target edges found for node %s", self.node_id)
            return None

        # Get the last edge (most recent source)
        if len(input_edges) == 1:
            last_edge = input_edges[-1]
            source_node_id = last_edge["source"]
            # Get the output from the source node
            source_output = self.get_state().get_node_output(source_node_id)

            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "Node %s retrieved output from source node %s: %s",
                    self.node_id,
                    source_node_id,
                    redact_sensitive_substrings(truncate_for_log(str(source_output))),
                )
        else:
            source_output = {}
            for edge in input_edges:
                source_node_id = edge["source"]
                source_output = {**source_output, **{source_node_id: self.get_state().get_node_output(source_node_id)}}

        return source_output

    def __str__(self) -> str:
        """String representation of the node."""
        return f"{self.__class__.__name__}(id={self.node_id}, name={self.get_name()})"

    def __repr__(self) -> str:
        """Detailed string representation of the node."""
        return f"{self.__class__.__name__}(id={self.node_id}, name={self.get_name()}, type={self.get_type()})"
