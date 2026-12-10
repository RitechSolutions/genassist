"""
Workflow engine for building and executing workflows with state management.
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set

from fastapi_injector import RequestScopeFactory
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.observability.otel import is_otel_runtime_enabled
from app.core.tenant_scope import get_tenant_context, set_tenant_context
from app.core.utils.background_tasks import spawn
from app.core.utils.date_time_utils import utc_now
from app.dependencies.injector import injector
from app.modules.workflow.engine.base_node import BaseNode
from app.modules.workflow.engine.entry_nodes import ENTRY_NODE_TYPES, is_entry_node_type
from app.modules.workflow.engine.nodes import (
    AgentNode,
    AggregatorNode,
    ApiToolNode,
    CalendarEventsNode,
    ChatInputNode,
    ChatOutputNode,
    CreateWorkflowScheduleNode,
    DataMapperNode,
    ExternalAgentNode,
    FileReaderNode,
    FilterNode,
    FinalizeConversationNode,
    GmailToolNode,
    GuardrailNliNode,
    GuardrailNode,
    GuardrailProvenanceNode,
    HtmlToImageNode,
    HumanInTheLoopNode,
    JiraNode,
    KnowledgeToolNode,
    LLMModelNode,
    LoopNode,
    MCPNode,
    WorkflowBuilderToolsNode,
    MLModelInferenceNode,
    NLPNode,
    OpenAPINode,
    PythonToolNode,
    ReadMailsToolNode,
    RouterNode,
    SalesforceToolNode,
    SetStateNode,
    SlackToolNode,
    SQLNode,
    STTNode,
    SubAgentNode,
    SwitchNode,
    TemplateNode,
    ThreadRAGNode,
    ToolBuilderNode,
    TrainDataSourceNode,
    TrainModelNode,
    TrainPreprocessNode,
    TTSNode,
    VoiceAgentNode,
    WebScraperNode,
    WebSearchNode,
    WebhookTriggerNode,
    WhatsAppToolNode,
    WorkflowExecutorNode,
    ZendeskToolNode,
)
from app.modules.workflow.engine.utils import describe_exception
from app.modules.workflow.engine.workflow_state import WorkflowPausedException, WorkflowState
from app.modules.workflow.guardrails.turn import guard_state_reply
from app.modules.workflow.usage_context import WorkflowUsageContext
from app.modules.workflow.utils import process_path_based_input_data

logger = logging.getLogger(__name__)


# Node types that exist only in the editor and never execute. A "groupNode" is a visual container
# that frames related nodes on the canvas (see frontend utils/nodeGroups.ts); it has no edges or
# handles. Dropped on load so it can't become an inferred starting node or count towards steps.
EDITOR_ONLY_NODE_TYPES = frozenset({"groupNode"})


def executable_nodes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The workflow's nodes minus editor-only ones (visual groups)."""
    return [node for node in nodes if node.get("type") not in EDITOR_ONLY_NODE_TYPES]


class MemoryPersistenceError(Exception):
    """Raised when an awaited memory write fails, leaving the thread incomplete."""


def should_persist_to_memory(
    initial_values: Dict[str, Any], persist: bool, status: str
) -> bool:
    """Persist a completed turn on presence of a message field, so an intentionally
    empty turn and its response still enter memory while a failed run never does."""
    return bool(persist) and status == "completed" and "message" in initial_values


def _sanitize_output_for_memory(output: Any) -> Any:
    """What of a turn's output goes into conversation memory: an agent's reply
    without its steps, a sub-agent pause's question, and outputs without their
    nested audio payloads (base64 blobs). A bare audio dict (e.g. a TTS node's
    output, where the dict itself IS the audio) is kept as-is."""
    # A sub-agent pause stores a control envelope as the output; persist only the
    # child's plain question to the root history, not the control JSON
    if (
        isinstance(output, dict)
        and output.get("status") == "awaiting_input"
        and isinstance(output.get("sub_agent"), dict)
    ):
        return output["sub_agent"].get("message", "")
    # An agent's output carries its working (steps, tool calls) next to the reply.
    # Only the reply is the assistant's turn; the working would otherwise be re-sent
    # in every later model call of the conversation.
    if (
        isinstance(output, dict)
        and isinstance(output.get("message"), str)
        and ("steps" in output or "tools_used" in output)
    ):
        return output["message"]
    if (
        isinstance(output, dict)
        and isinstance(output.get("audio"), dict)
        and output["audio"].get("type") == "audio"
    ):
        return {k: v for k, v in output.items() if k != "audio"}
    return output


class WorkflowEngine:
    """
    Engine for building and executing workflows.

    Features:
    - Build workflows from configuration
    - Execute workflows with state tracking
    - Handle special nodes (router, aggregator)
    - Execute from specific starting nodes
    - Parallel execution support
    """

    # Class-level node registry - initialized once when module loads
    _node_registry: Dict[str, type] = {}
    _registry_initialized = False

    @classmethod
    def _initialize_node_registry(cls):
        """Initialize the node type registry (called once at class level)."""
        if cls._registry_initialized:
            return

        cls._node_registry["chatInputNode"] = ChatInputNode
        cls._node_registry["chatOutputNode"] = ChatOutputNode
        cls._node_registry["routerNode"] = RouterNode
        cls._node_registry["switchNode"] = SwitchNode
        cls._node_registry["filterNode"] = FilterNode
        cls._node_registry["loopNode"] = LoopNode
        cls._node_registry["agentNode"] = AgentNode
        cls._node_registry["externalAgentNode"] = ExternalAgentNode
        cls._node_registry["apiToolNode"] = ApiToolNode
        cls._node_registry["openApiNode"] = OpenAPINode
        cls._node_registry["templateNode"] = TemplateNode
        cls._node_registry["llmModelNode"] = LLMModelNode
        cls._node_registry["knowledgeBaseNode"] = KnowledgeToolNode
        cls._node_registry["createWorkflowScheduleNode"] = CreateWorkflowScheduleNode
        cls._node_registry["pythonCodeNode"] = PythonToolNode
        cls._node_registry["dataMapperNode"] = DataMapperNode
        cls._node_registry["toolBuilderNode"] = ToolBuilderNode
        cls._node_registry["slackMessageNode"] = SlackToolNode
        cls._node_registry["calendarEventNode"] = CalendarEventsNode
        cls._node_registry["readMailsNode"] = ReadMailsToolNode
        cls._node_registry["gmailNode"] = GmailToolNode
        cls._node_registry["whatsappToolNode"] = WhatsAppToolNode
        cls._node_registry["zendeskTicketNode"] = ZendeskToolNode
        cls._node_registry["salesforceCaseNode"] = SalesforceToolNode
        cls._node_registry["sqlNode"] = SQLNode
        cls._node_registry["aggregatorNode"] = AggregatorNode
        cls._node_registry["jiraNode"] = JiraNode
        cls._node_registry["mlModelInferenceNode"] = MLModelInferenceNode
        cls._node_registry["trainDataSourceNode"] = TrainDataSourceNode
        cls._node_registry["preprocessingNode"] = TrainPreprocessNode
        cls._node_registry["trainModelNode"] = TrainModelNode
        cls._node_registry["threadRAGNode"] = ThreadRAGNode
        cls._node_registry["mcpNode"] = MCPNode
        cls._node_registry["workflowBuilderToolsNode"] = WorkflowBuilderToolsNode
        cls._node_registry["workflowExecutorNode"] = WorkflowExecutorNode
        cls._node_registry["humanInTheLoopNode"] = HumanInTheLoopNode
        cls._node_registry["setStateNode"] = SetStateNode
        cls._node_registry["guardrailProvenanceNode"] = GuardrailProvenanceNode
        cls._node_registry["guardrailNliNode"] = GuardrailNliNode
        cls._node_registry["guardrailNode"] = GuardrailNode
        cls._node_registry["fileReaderNode"] = FileReaderNode
        cls._node_registry["ttsNode"] = TTSNode
        cls._node_registry["sttNode"] = STTNode
        cls._node_registry["voiceAgentNode"] = VoiceAgentNode
        cls._node_registry["webScraperNode"] = WebScraperNode
        cls._node_registry["webSearchNode"] = WebSearchNode
        cls._node_registry["htmlToImageNode"] = HtmlToImageNode
        cls._node_registry["finalizeConversationNode"] = FinalizeConversationNode
        cls._node_registry["nlpNode"] = NLPNode
        cls._node_registry["subAgentNode"] = SubAgentNode
        cls._node_registry["webhookTriggerNode"] = WebhookTriggerNode

        cls._registry_initialized = True
        logger.debug(f"Initialized node registry with {len(cls._node_registry)} node types")

    def _node_needs_db_access(self, node_type: str) -> bool:
        """
        Determine if a node type requires database access.

        This helps optimize connection pool usage by only creating DB connections
        for nodes that actually need them.

        Args:
            node_type: The type identifier of the node

        Returns:
            True if the node needs DB access, False otherwise
        """
        # Node types that do NOT require database access
        # All other nodes are assumed to need DB access
        no_db_nodes = {
            "templateNode",
            "routerNode",
            "switchNode",
            "filterNode",
            "loopNode",
            "chatInputNode",
            "chatOutputNode",
            "pythonCodeNode",
            "apiToolNode",
            "dataMapperNode",
            "toolBuilderNode",
            "aggregatorNode",
            "humanInTheLoopNode",
            "setStateNode",
            "nlpNode",
            "webSearchNode",
            "webhookTriggerNode",
            "workflowBuilderToolsNode",
        }

        # Return True if node is NOT in the no-DB list (i.e., it needs DB)
        return node_type not in no_db_nodes

    def __init__(self, workflow_config: Dict[str, Any]):
        """
        Initialize the workflow engine with a workflow configuration.

        Args:
            workflow_config: Workflow configuration dictionary with 'nodes' and optional 'edges'

        Raises:
            ValueError: If workflow_config is missing required fields
        """
        # Initialize the class-level node registry if not already done
        self.__class__._initialize_node_registry()

        # Validate workflow structure
        if not workflow_config:
            raise ValueError("workflow_config is required")
        if "nodes" not in workflow_config:
            raise ValueError("Workflow must contain nodes")

        # Store workflow ID
        self.workflow_id = workflow_config.get("id", str(uuid.uuid4()))

        # Build and store workflow configuration
        self.workflow = {
            "config": workflow_config,
            "nodes": executable_nodes(workflow_config["nodes"]),
            "edges": workflow_config.get("edges", []),
            "metadata": {
                "name": workflow_config.get("name", "Unnamed Workflow"),
                "description": workflow_config.get("description", ""),
                "version": workflow_config.get("version", "1.0"),
                "created_at": workflow_config.get("created_at"),
                "updated_at": workflow_config.get("updated_at"),
            },
        }

        # Build edge mappings for efficient lookup
        self._build_edge_mappings()

        logger.info(
            f"Initialized workflow engine for workflow: {self.workflow_id} ({self.workflow['metadata']['name']})"
        )

    def _build_edge_mappings(self) -> None:
        """Build efficient edge mappings for the workflow."""
        edges = self.workflow["edges"]

        # Source edges: node_id -> list of outgoing edges
        source_edges = defaultdict(list)
        # Target edges: node_id -> list of incoming edges
        target_edges = defaultdict(list)

        for edge in edges:
            source_id = edge["source"]
            target_id = edge["target"]

            source_edges[source_id].append(edge)
            target_edges[target_id].append(edge)

        self.workflow["source_edges"] = dict(source_edges)
        self.workflow["target_edges"] = dict(target_edges)

    def get_workflow(self) -> Dict[str, Any]:
        """Get the workflow configuration."""
        return self.workflow

    async def execute_from_node(
        self,
        start_node_id: Optional[str] = None,
        input_data: Optional[Dict[str, Any]] = None,
        # None, not str(uuid.uuid4()): a default is made once at import, so
        # every execution without a thread id would share one (and its files).
        thread_id: Optional[str] = None,
        persist: Optional[bool] = True,
        registry_managed: bool = False,
        await_persist: bool = False,
        usage_context: Optional[WorkflowUsageContext] = None,
        usage_sink: Optional[list] = None,
        state_sink: Optional[list] = None,
        pipeline_run_id: Optional[Any] = None,
    ) -> WorkflowState:
        """
        Execute workflow starting from a specific node.

        Args:
            start_node_id: Optional ID of the starting node
            input_data: Input data for the workflow
            thread_id: Thread ID for this execution
            persist: Whether to persist conversation to memory
            registry_managed: True only on the interactive registry path; gates
                persistent (task/chat) sub-agent delegations
            await_persist: Wait for the memory write instead of scheduling it in
                the background. Required when replaying ordered turns so a turn is
                stored before the next one reads it
            usage_context: Top-level runs pass this to record LLM usage to the ledger.
            usage_sink: Nested runs pass a parent list to append their usage into, so
                a child's usage survives even when the child raises. Mutually exclusive
                with usage_context; when neither is set, behavior is unchanged.
            state_sink: Receives the execution state as soon as it exists, so a caller
                can still read a run that raised or was cancelled.
            pipeline_run_id: The pipeline run this execution is, which alone may use
                the thread id pipeline_run_<run id> (its files are listed from the
                folders named after it - see ml_pipeline_run_files.check_thread_id).

        Returns:
            WorkflowState with execution results
        """
        from app.services.ml_pipeline_run_files import check_thread_id

        check_thread_id(thread_id, pipeline_run_id)
        # Made here so the trace and the state carry the same id.
        thread_id = thread_id or str(uuid.uuid4())
        if not input_data:
            input_data = {}
            logger.warning("Input data is empty, using empty input data")

        if not start_node_id:
            start_node_ids = self._find_starting_nodes()
            if len(start_node_ids) == 1:
                start_node_id = start_node_ids[0]
            else:
                raise ValueError(
                    f"Multiple starting nodes found: {start_node_ids}")

        # Verify start node exists
        if start_node_id not in [node["id"] for node in self.workflow["nodes"]]:
            raise ValueError(f"Start node not found: {start_node_id}")

        initial_values = process_path_based_input_data(input_data)

        span_cm = (
            trace.get_tracer(__name__).start_as_current_span(
                "workflow.run",
                attributes={
                    "genassist.workflow.id": str(self.workflow_id),
                    "genassist.workflow.thread_id": thread_id,
                    "genassist.workflow.start_node_id": start_node_id or "",
                },
            )
            if is_otel_runtime_enabled()
            else nullcontext()
        )

        if usage_sink is not None and usage_context is not None:
            logger.warning("Both usage_sink and usage_context passed; the sink wins")

        with span_cm:
            # Create execution state
            raised = False
            state = WorkflowState(
                workflow=self.workflow,
                thread_id=thread_id or str(uuid.uuid4()),
                initial_values=initial_values,
                registry_managed=registry_managed,
            )
            if state_sink is not None:
                state_sink.append(state)
            # A run that starts at an entry node (Chat Input / Webhook Trigger)
            # must not wait on, or read from, the workflow's *other* entry nodes.
            _, start_node_type = self.get_node_config(start_node_id)
            state.entry_node_id = start_node_id if is_entry_node_type(start_node_type) else None

            try:
                try:
                    state.start_execution()
                    state.total_steps = len(self.workflow["nodes"])

                    # Execute from the specified node
                    try:
                        await self._execute_from_node_recursive(
                            start_node_id, state, set(),
                            skip_requirement_check=True,
                        )

                        state.complete_execution()

                    except WorkflowPausedException as e:
                        # Workflow paused (e.g. HumanInTheLoop needs user input)
                        state.output = e.pause_data
                        state.status = "completed"
                        state.is_executing = False

                    except ValueError as e:
                        state.fail_execution(str(e))

                except WorkflowPausedException:
                    pass  # Already handled above
                except Exception as e:
                    state.fail_execution(str(e))
                    raise

                if registry_managed and state.status == "completed":
                    await guard_state_reply(state)

                try:
                    if should_persist_to_memory(initial_values, bool(persist), state.status):
                        persistence = state.get_memory().add_input_output(
                            initial_values.get("message", ""),
                            _sanitize_output_for_memory(state.output)
                        )
                        if await_persist:
                            await persistence
                        else:
                            asyncio.create_task(persistence)
                except Exception as e:
                    logger.error(f"Error adding message to memory: {e}")
                    # Callers replaying ordered turns depend on this write; the next
                    # turn would otherwise run with incomplete context
                    if await_persist:
                        raise MemoryPersistenceError(str(e)) from e
                return state
            except BaseException:
                raised = True
                raise
            finally:
                if usage_sink is not None:
                    usage_sink.extend(state.llm_usage)
                elif usage_context is not None:
                    outcome = "raised" if raised else "returned"
                    if getattr(usage_context, "defer_capture", False):
                        await self._schedule_llm_usage(state, usage_context, outcome)
                    else:
                        await self._record_llm_usage_safe(state, usage_context, execution_outcome=outcome)

    async def _schedule_llm_usage(
        self,
        state: WorkflowState,
        usage_context: WorkflowUsageContext,
        outcome: str,
    ) -> None:
        """Take capture off the response path. Falls back to recording inline when
        the task cannot be scheduled, so the guarantee never drops below today's"""
        # A HITL resume clears state.llm_usage, so the task reads from a snapshot
        snapshot = SimpleNamespace(
            execution_id=state.execution_id,
            llm_usage=list(state.llm_usage),
            thread_id=getattr(state, "thread_id", None),
            status=getattr(state, "status", None),
        )
        capture = self._record_llm_usage_safe(
            snapshot,
            usage_context,
            execution_outcome=outcome,
            occurred_at=utc_now(),
        )
        try:
            spawn(capture, name=f"llm-usage-capture:{state.execution_id}")
        except Exception:
            logger.warning("Scheduling LLM usage capture failed; recording inline", exc_info=True)
            await self._record_llm_usage_safe(state, usage_context, execution_outcome=outcome)

    async def _record_llm_usage_safe(
        self,
        state: Any,
        usage_context: WorkflowUsageContext,
        execution_outcome: str,
        occurred_at: Optional[datetime] = None,
    ) -> None:
        """Pass usage to the recorder"""
        try:
            from app.services.llm_usage_recorder import LlmUsageRecorder

            await LlmUsageRecorder().record_workflow_state(
                state, usage_context, execution_outcome, occurred_at=occurred_at
            )
        except Exception:  # pragma: no cover - defensive
            logger.warning("LLM usage recording failed", exc_info=True)

    def _find_starting_nodes(self) -> List[str]:
        """Find nodes with no incoming edges (starting nodes)."""
        target_edges = self.workflow["target_edges"]

        input_node = None
        for node in self.workflow["nodes"]:
            if "input" in node["type"].lower():
                input_node = node
                break

        if input_node:
            return [input_node["id"]]

        # No Chat Input: a lone trigger node (e.g. Webhook Trigger) is the entry
        # point even when tool nodes also have no incoming edges.
        entry_nodes = [n["id"] for n in self.workflow["nodes"] if n.get("type") in ENTRY_NODE_TYPES]
        if len(entry_nodes) == 1:
            return entry_nodes

        starting_nodes = []
        for node in self.workflow["nodes"]:
            node_id = node["id"]
            # subAgentNode only runs as a child engine's explicit start node, never
            # as an inferred entry point of the main flow
            if node.get("type") == "subAgentNode":
                continue
            if node_id not in target_edges or not target_edges[node_id]:
                starting_nodes.append(node_id)

        return starting_nodes

    async def _execute_from_node_recursive(
        self, node_id: str, state: WorkflowState, visited: Set[str],
        skip_requirement_check: bool = False,
    ) -> None:
        """Recursively execute nodes starting from a specific node."""
        if node_id in visited:
            return  # Avoid cycles

        node_output: Optional[dict] = None

        # Check if aggregator requirements are satisfied
        # (skip for the starting node — its upstream nodes may not have run)
        node = self.executable_node(node_id, state)

        if node.is_deactivated():
            # The user has deactivated (bypassed) this node in the editor. We do
            # NOT run its logic. Instead we forward its resolved input straight
            # through as its output, so downstream nodes — which pull their input
            # from state.node_outputs — receive the upstream data unchanged, as
            # if this node were not present. Chains of deactivated nodes compose
            # because each one's forwarded output feeds the next.
            if not skip_requirement_check and not node.check_if_requirement_satisfied():
                # Wait for upstream inputs (e.g. an unfinished parallel branch)
                # before passing through, mirroring normal-node behavior.
                logger.debug(
                    f"Deactivated node {node_id} requirements not satisfied, "
                    "skipping for now"
                )
                return
            visited.add(node_id)
            logger.info(
                f"Node {node_id} is deactivated — forwarding input to next nodes"
            )
            node.start_execution()
            node.set_node_output(node.get_input_from_source())
            node.complete_execution()
        elif skip_requirement_check or node.check_if_requirement_satisfied():
            visited.add(node_id)
            node_output = await self._execute_single_node(node_id, state)
        else:
            # Requirements not satisfied, skip execution and continue flow
            logger.debug(
                f"Node {node_id} requirements not satisfied, skipping execution"
            )
            return

        # Handle next nodes based on execution result
        if isinstance(node_output, dict) and "next_nodes" in node_output:
            next_nodes = node_output.get("next_nodes", [])
        else:
            bypass_next = node.get_bypass_next_nodes() if node.is_deactivated() else None
            next_nodes = bypass_next if bypass_next is not None else self._find_next_nodes(node_id)

        await self._execute_next_nodes(next_nodes, state, visited)

    async def run_subgraph(self, start_node_ids: List[str], state: WorkflowState, blocked: Set[str]) -> None:
        """Run part of the graph within the current run, e.g. one pass of a loop body.

        Execution starts at ``start_node_ids`` with a fresh visited set, so nodes
        that already ran can run again; it never enters a ``blocked`` node, which
        is where the sub-graph ends (the Loop node its body wires back into).
        """
        await self._execute_next_nodes(start_node_ids, state, set(blocked))

    async def _execute_next_nodes(self, next_nodes: List[str], state: WorkflowState, visited: Set[str]) -> None:
        """Execute the given nodes (in parallel when there are several) and everything after them."""
        # Find and execute next nodes in parallel
        if next_nodes:
            # Capture tenant context from the main request scope
            tenant_id = get_tenant_context()

            async def execute_node_isolated(
                next_node_id: str,
                visited_set: Set[str],
                tenant: str,
                run_in_new_scope: bool,
            ):
                """
                Execute a node, optionally inside a fresh request scope.

                Important:
                - When executing multiple next-nodes in parallel, we MUST isolate request-scoped
                  dependencies (especially AsyncSession). Sharing a single AsyncSession across
                  concurrent tasks will raise:
                  "This session is provisioning a new connection; concurrent operations are not permitted".
                """
                if not run_in_new_scope:
                    return await self._execute_from_node_recursive(
                        next_node_id, state, visited_set
                    )

                from app.core.utils.db_connection_utils import (
                    commit_scope_session,
                    rollback_scope_session,
                )

                request_scope_factory = injector.get(RequestScopeFactory)
                async with request_scope_factory.create_scope():
                    # Preserve tenant context in the new scope
                    set_tenant_context(tenant)
                    try:
                        result = await self._execute_from_node_recursive(
                            next_node_id, state, visited_set
                        )
                    except Exception:
                        # Repos only flush; roll back this isolated scope's writes on error.
                        await rollback_scope_session(context="workflow_node")
                        raise
                    else:
                        # Commit this isolated scope's unit of work (no-op if nothing written).
                        await commit_scope_session(context="workflow_node")
                        return result
                    finally:
                        # Ensure any DI-created session is closed for this scope.
                        # (AsyncSession usually doesn't open a connection until first use, so this
                        # is cheap even for "no DB" nodes.)
                        try:
                            session = injector.get(AsyncSession)
                            await session.close()
                        except Exception:  # pylint: disable=broad-except
                            pass

            # Create tasks for all next nodes
            next_tasks = []
            for next_node_id in next_nodes:
                task = asyncio.create_task(
                    execute_node_isolated(
                        next_node_id=next_node_id,
                        visited_set=visited,
                        tenant=tenant_id,
                        # Only isolate when we are actually running parallel branches.
                        run_in_new_scope=(len(next_nodes) > 1),
                    )
                )
                next_tasks.append(task)

            # Execute all next nodes in parallel
            # Use return_exceptions=True to handle any individual task failures gracefully
            results = await asyncio.gather(*next_tasks, return_exceptions=True)

            # Re-raise WorkflowPausedException before logging other errors
            for result in results:
                if isinstance(result, WorkflowPausedException):
                    raise result

            # Log any other exceptions that occurred during parallel execution.
            # _execute_single_node already recorded a failing node (fail_execution);
            # record the branch only if it stopped before reaching that point.
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    logger.error(
                        f"Error in parallel execution of node {next_nodes[i]}: {result}"
                    )
                    if not state.execution_failures():
                        state.add_error(f"Node {next_nodes[i]} failed", "execution_failure")

    def _find_next_nodes(self, node_id: str) -> List[str]:
        """Find next nodes connected to the current node."""
        source_edges = self.workflow["source_edges"]

        next_nodes = []
        for edge in source_edges.get(node_id, []):
            if edge.get("sourceHandle") == "output_sub_agent":
                continue
            next_nodes.append(edge["target"])

        return next_nodes

    def get_node_config(self, node_id: str):
        """Get the node config and type."""
        node_config = next(
            node for node in self.workflow["nodes"] if node["id"] == node_id)
        node_type = node_config.get("type", "")
        return node_config, node_type

    def executable_node(
        self, node_id: str, state: WorkflowState
    ) -> BaseNode:
        """Create an executable node instance."""
        node_config, node_type = self.get_node_config(node_id)
        node_class = self.__class__._node_registry.get(node_type)
        if not node_class:
            raise ValueError(
                f"Unknown node type: {node_type}, skipping node {node_id}")
        node = node_class(node_id, node_config, state)
        node.engine = self
        return node

    async def _execute_single_node(
        self, node_id: str, state: WorkflowState
    ) -> Any:
        """
        Execute a single node.

        Note: Request scope creation is handled at the parallel execution level
        to optimize connection pool usage. This method executes within the
        existing scope (either from the main request or from parallel execution).
        """
        try:
            node = self.executable_node(node_id, state)
            # Execute the node
            output = await node.execute()

            state.current_step += 1
            return output

        except WorkflowPausedException:
            raise  # Propagate pause signal to top-level execute_from_node
        except Exception as e:
            message = describe_exception(e)
            logger.error(f"Error executing node {node_id}: {message}")
            state.fail_execution(f"Node {node_id} failed: {message}")
            raise

    def get_workflow_status(self) -> Dict[str, Any]:
        """Get the current status of the workflow."""
        return {
            "workflow_id": self.workflow_id,
            "metadata": self.workflow["metadata"],
            "node_count": len(self.workflow["nodes"]),
            "edge_count": len(self.workflow["edges"]),
            "registered": True,
        }

