import React, { useCallback, useState, useEffect, useRef, useMemo } from "react";
import ReactFlow, {
  Background,
  useNodesState,
  useEdgesState,
  addEdge,
  Connection,
  Edge,
  Node,
  Panel,
  ReactFlowInstance,
  NodeMouseHandler,
  MarkerType,
  reconnectEdge,
  useStore,
  useReactFlow,
  useStoreApi,
} from "reactflow";
import "reactflow/dist/style.css";
import { isEqual } from "lodash";
import { stripTransientGraphFields } from "./utils/graphNormalization";
import { getNodeTypes } from "./nodeTypes";
import { getEdgeTypes } from "./edgeTypes";
import nodeRegistry from "./registry/nodeRegistry";
import { NodeData } from "./types/nodes";
import { Workflow } from "@/interfaces/workflow.interface";
import WorkflowTestPanel, { TestRunRecord } from "./components/WorkflowTestPanel";
import WorkflowEvaluationsTab from "./components/WorkflowEvaluationsTab";
import NodePanel, { NODE_PANEL_DEFAULT_WIDTH_PX } from "./components/panels/NodePanel";
import { AssistantPanel, ASSISTANT_PANEL_DEFAULT_WIDTH_PX } from "./components/panels/AssistantPanel";
import BottomPanel from "./components/panels/BottomPanel";
import WorkflowsSavedPanel from "./components/panels/WorkflowsSavedPanel";
import { useCanvasAssistant } from "./hooks/useCanvasAssistant";
import { FIX_ISSUES_MESSAGE } from "./utils/assistantDraft";
import { useSchemaValidation } from "./hooks/useSchemaValidation";
import { useUndoRedo } from "./hooks/useUndoRedo";
import { AgentConfig, getAgentConfig, updateAgentConfig } from "@/services/api";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { WorkflowLoadingOverlay } from "./components/WorkflowLoadingOverlay";
import { getWorkflowById, updateWorkflow } from "@/services/workflows";
import { extractErrorMessage } from "@/helpers/apiError";
import { isServerDown } from "@/config/serverStatus";
import { useToast } from "@/hooks/useToast";
import AgentTopPanel from "./components/panels/AgentTopPanel";
import { v4 as uuidv4 } from "uuid";
import { WorkflowProvider } from "./context/WorkflowContext";
import { NodeActionsContext } from "./context/NodeActionsContext";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import { useHiddenNodeTypes } from "./hooks/useHiddenNodeTypes";
import { usePermissions } from "@/context/PermissionContext";
import {
  WorkflowExecutionProvider,
  WorkflowExecutionState,
} from "./context/WorkflowExecutionContext";
import {
  handleDragOver,
  handleDrop,
  handleNodeDoubleClick,
} from "./utils/helpers";
import { Button } from "@/components/button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { useSidebar } from "@/components/sidebar";
import { Tabs, TabsList, TabsTrigger } from "@/components/tabs";
import { History, X, Plus, Workflow as WorkflowIcon, Play, ClipboardCheck } from "lucide-react";
import { GenAssistMark } from "@/components/AssistantEmptyState";
import { NodeMiniIcon } from "./components/panels/NodeChips";
import { NavBadge } from "@/layout/app-sidebar";
import CanvasContextMenu from "./components/CanvasContextMenu";
import CustomControls from "./components/CustomControls";
import { computeAutoArrangeLayout } from "./utils/autoArrangeLayout";
import { validateSubAgentConnection } from "./utils/subAgentGraph";
import { validateLoopConnection } from "./utils/loopGraph";
import { buildDeleteConfirmation } from "./utils/nodeDeletion";
import {
  applyDragReparenting,
  applyGroupDeletion,
  applyLayoutWithGroups,
  DEFAULT_GROUP_NAME,
  findGroupAtNode,
  fitGroupToChildren,
  flattenGroups,
  getAbsolutePosition,
  getParentId,
  getSelectedWithGroupChildren,
  groupNodes,
  GroupDeletionPlan,
  isGroupNode,
  orderGroupsFirst,
  planGroupDeletion,
  prepareNodesForPaste,
  reparentNode,
  sanitizeGroupedNodes,
  toRenderableNodes,
  ungroupNodes,
} from "./utils/nodeGroups";
import { withCopyNames } from "./utils/nodeNaming";
import DeleteGroupDialog from "./components/DeleteGroupDialog";
import RenameNodeDialog from "./components/RenameNodeDialog";
import toast from "react-hot-toast";
import WorkflowCommandPalette from "./components/WorkflowCommandPalette";
import { SetupWizardPanel, SetupWizardReopenButton } from "./components/panels/SetupWizardPanel";
import { getAllAppSettings } from "@/services/appSettings";
import { getAllDataSources } from "@/services/dataSources";
import { getAllNodeSchemas } from "@/services/workflows";
import type { AppSetting } from "@/interfaces/app-setting.interface";
import type { DataSource } from "@/interfaces/dataSource.interface";
import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import WorkflowMiniMap from "./components/WorkflowMiniMap";

const nodeTypes = getNodeTypes();
const edgeTypes = getEdgeTypes();

const PRO_OPTIONS = { hideAttribution: true }; // remove React Flow watermark

// Skip canvas undo/redo when focus is in a field the user is typing in
const isEditableEventTarget = (target: HTMLElement): boolean =>
  target.isContentEditable ||
  !!target.closest("input, textarea, select, [contenteditable='true'], .ace_editor");

// --- Level-of-detail (LOD) ---------------------------------------------------
// When the canvas is zoomed out over a large graph, paint-heavy node/edge effects
// (drop shadows, the spinning AI-agent gradient border, edge dash animations) make
// panning/dragging janky — worst on Safari, but this helps every browser. We drop
// those effects via a `.rf-low-detail` class on the flow root (see index.css) and
// restore full detail automatically once the user zooms back in.
const LOW_DETAIL_ZOOM = 0.7; // simplify below this zoom level
const LOW_DETAIL_MIN_NODES = 15; // ...but only once the graph is big enough to matter

// Reads zoom + node count straight from the React Flow store and reports whether we
// should render in low-detail mode. Because the selector returns a boolean, this only
// triggers a re-render when the mode actually flips — not on every zoom/pan frame.
const LowDetailWatcher: React.FC<{ onChange: (lowDetail: boolean) => void }> = ({
  onChange,
}) => {
  const lowDetail = useStore(
    (s) =>
      s.nodeInternals.size >= LOW_DETAIL_MIN_NODES &&
      s.transform[2] < LOW_DETAIL_ZOOM
  );
  useEffect(() => {
    onChange(lowDetail);
  }, [lowDetail, onChange]);
  return null;
};

// When replacing a node, pick which handle on the NEW node the old node's edges
// should reconnect to. Prefer the standard "output"/"input" ids; otherwise fall
// back to the first source/target handler the node defines (some nodes use
// non-standard handle ids), and finally to the standard id as a last resort.
const pickReplacementHandle = (
  node: Node,
  handleType: "source" | "target"
): string | undefined => {
  const handlers = (node.data?.handlers ?? []) as Array<{
    id: string;
    type: string;
  }>;
  const preferred = handleType === "source" ? "output" : "input";
  if (handlers.some((h) => h.type === handleType && h.id === preferred)) {
    return preferred;
  }
  return handlers.find((h) => h.type === handleType)?.id ?? preferred;
};

const GraphFlowContent: React.FC = () => {
  const [reactFlowInstance, setReactFlowInstance] = useState<ReactFlowInstance | null>(null);

  const showChatInput = useFeatureFlagVisible(FeatureFlags.WORKFLOW.CHAT_INPUT);
  const hiddenNodeTypes = useHiddenNodeTypes();

  // Sidebar state — when collapsed, a floating toggle button sits at the
  // top-left of the viewport; shift the tab switcher right to clear it.
  const { state: sidebarState } = useSidebar();

  const [workflow, setWorkflow] = useState<Workflow>();
  const [agent, setAgent] = useState<AgentConfig>();

  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);

  const [showNodePanel, setShowNodePanel] = useState(false);
  const [showWorkflowPanel, setShowWorkflowPanel] = useState(false);
  // When set, the Available Nodes sidebar is in "replace" mode: picking a node
  // there swaps this node instead of adding a new one.
  const [replaceTargetId, setReplaceTargetId] = useState<string | null>(null);
  const [currentTestConfig, setCurrentTestConfig] = useState<Workflow | null>(
    null
  );
  // Which top-level view is showing: the graph editor, the executions/test page,
  // or the evaluations list for this workflow.
  // Switching is a local toggle (not a route) so the live graph stays mounted.
  const [activeTab, setActiveTab] = useState<
    "workflow" | "executions" | "evaluations"
  >("workflow");
  // The evaluations API needs test:workflow (the builder itself only needs
  // read:llm_analyst), so a workflow editor may still lack eval access.
  const permissions = usePermissions();
  const canEvaluate =
    permissions.includes("*") || permissions.includes("test:workflow");
  // In-memory history of test runs (newest first). Lives here so it survives
  // switching between the Workflow/Executions tabs; cleared on page leave/refresh.
  const [testHistory, setTestHistory] = useState<TestRunRecord[]>([]);
  const [refreshKey, setRefreshKey] = useState(0);

  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const lastSavedWorkflowRef = useRef<Workflow | null>(null);
  const [isSettling, setIsSettling] = useState(true);
  const [executionState, setExecutionState] = useState<WorkflowExecutionState | null>(null);

  // Interactive state for lock/unlock functionality
  const [nodesDraggable, setNodesDraggable] = useState(true);
  const [nodesConnectable, setNodesConnectable] = useState(true);
  const [elementsSelectable, setElementsSelectable] = useState(true);

  // Level-of-detail: true when zoomed out over a large graph (see LowDetailWatcher)
  const [lowDetail, setLowDetail] = useState(false);

  // Minimap auto-reveal — the minimap stays hidden until the user moves around the
  // canvas, then fades back out after a short idle (see revealMinimap below).
  const [minimapVisible, setMinimapVisible] = useState(false);
  const minimapHideTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const [contextMenuPosition, setContextMenuPosition] = useState<{ x: number; y: number } | null>(null);

  // Node search state (spotlight search — opened via ⌘K / Ctrl+K or "/")
  const [nodeSearchOpen, setNodeSearchOpen] = useState(false);
  const [nodeSearchQuery, setNodeSearchQuery] = useState("");
  // When true the overlay is in "agent" mode (an /agent badge + messages go to the AI assistant)
  const [nodeSearchAgentMode, setNodeSearchAgentMode] = useState(false);

  // Setup wizard — show when arriving from onboarding workflow creation
  const [searchParams, setSearchParams] = useSearchParams();
  const isSetupFlow = searchParams.get("setup") === "true";
  const [showSetupWizard, setShowSetupWizard] = useState(isSetupFlow);
  const [wizardWasShown] = useState(isSetupFlow);
  // A saved version to open instead of the live one, such as the one an evaluation run played; read once.
  const askedVersion = useRef(searchParams.get("version"));

  // Clean up the ?setup=true and ?version= params from URL without navigation
  useEffect(() => {
    if (searchParams.get("setup") === "true" || searchParams.has("version")) {
      searchParams.delete("setup");
      searchParams.delete("version");
      setSearchParams(searchParams, { replace: true });
    }
  }, []);

  /** Focus a node on the canvas and open its config dialog (used by setup wizard) */
  const handleNodeFocus = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node || !reactFlowInstance) return;

      // Center the viewport on the node (grouped nodes store a group-relative position)
      const absolute = getAbsolutePosition(node, new Map(nodes.map((n) => [n.id, n])));
      reactFlowInstance.setCenter(
        absolute.x + (node.width ?? 200) / 2,
        absolute.y + (node.height ?? 100) / 2,
        { zoom: 1.2, duration: 400 }
      );

      setNodes((nds) =>
        nds.map((n) => ({
          ...n,
          selected: n.id === nodeId,
        }))
      );

      // After the viewport animation, click the node's settings button to open its config dialog
      setTimeout(() => {
        const nodeEl = document.querySelector(`[data-id="${nodeId}"]`);
        const settingsBtn = nodeEl?.querySelector<HTMLButtonElement>("[data-node-settings]");
        settingsBtn?.click();
      }, 450);
    },
    [nodes, reactFlowInstance, setNodes]
  );

  /** Arrange every node into a clean left-to-right layout (see utils/autoArrangeLayout). */
  // Layout runs on the flat executable graph (groups are visual only); each group is then
  // re-framed around wherever its nodes landed.
  const handleAutoArrange = useCallback(() => {
    const positions = computeAutoArrangeLayout({ nodes: flattenGroups(nodes), edges });
    setNodes((nds) => applyLayoutWithGroups(nds, positions));
    // Fit the view after react-flow commits the new positions.
    requestAnimationFrame(() => reactFlowInstance?.fitView({ padding: 0.2, duration: 400 }));
  }, [nodes, edges, setNodes, reactFlowInstance]);

  // Auto-arrange requested by the assistant after it changed the graph. The layout
  // needs each node's rendered size, and nodes the assistant just added have none
  // until React Flow has measured them, so the arrange waits for that (arranging
  // straight away stacks them on top of each other).
  const [autoArrangePending, setAutoArrangePending] = useState(false);
  const requestAutoArrange = useCallback(() => setAutoArrangePending(true), []);
  const handleAutoArrangeRef = useRef(handleAutoArrange);
  handleAutoArrangeRef.current = handleAutoArrange;
  useEffect(() => {
    if (!autoArrangePending) return;
    const allMeasured = nodes.every((n) => isGroupNode(n) || (n.width && n.height));
    // Once everything is measured, give a node that is resizing (its content just
    // changed) a moment to settle; if a node never reports a size, arrange anyway.
    const timer = setTimeout(
      () => {
        setAutoArrangePending(false);
        handleAutoArrangeRef.current();
      },
      allMeasured ? 150 : 2000
    );
    return () => clearTimeout(timer);
  }, [autoArrangePending, nodes]);

  // Smart defaults — dynamically auto-fill integration nodes using schemas + existing connections
  const smartDefaultsApplied = useRef(false);
  useEffect(() => {
    if (!showSetupWizard || smartDefaultsApplied.current || nodes.length === 0) return;
    smartDefaultsApplied.current = true;

    const applySmartDefaults = async () => {
      try {
        const [appSettings, dataSources, nodeSchemas] = await Promise.all([
          getAllAppSettings(),
          getAllDataSources(),
          getAllNodeSchemas(),
        ]);

        const activeSettings = appSettings.filter((s: AppSetting) => s.is_active === 1);
        const activeSources = dataSources.filter((s: DataSource) => s.is_active === 1);

        // Match a node type name to an AppSetting type (e.g. "slackMessageNode" → "Slack")
        const findMatchingSettingId = (nodeType: string): string | undefined => {
          const lower = nodeType.toLowerCase();
          for (const setting of activeSettings) {
            if (lower.includes(setting.type.toLowerCase())) {
              return setting.id;
            }
          }
          return undefined;
        };

        // Match a node type name to a connected DataSource (e.g. "gmailNode" → gmail source)
        const findMatchingDataSourceId = (nodeType: string): string | undefined => {
          const lower = nodeType.toLowerCase();
          for (const source of activeSources) {
            if (lower.includes(source.source_type.toLowerCase())) {
              return source.id;
            }
          }
          return undefined;
        };

        let updated = false;
        setNodes((nds) =>
          nds.map((node) => {
            const nodeType = node.type ?? "";
            const schema = nodeSchemas[nodeType] as FieldSchema[] | undefined;
            if (!schema) return node;

            const data = node.data as Record<string, unknown>;
            const patch: Record<string, string> = {};

            for (const field of schema) {
              // Only auto-fill empty required select fields
              if (!field.required || field.type !== "select") continue;
              const current = data[field.name];
              if (current && typeof current === "string" && current.trim() !== "") continue;

              if (field.name === "app_settings_id") {
                const id = findMatchingSettingId(nodeType);
                if (id) patch[field.name] = id;
              } else if (field.name === "dataSourceId") {
                const id = findMatchingDataSourceId(nodeType);
                if (id) patch[field.name] = id;
              }
            }

            if (Object.keys(patch).length === 0) return node;

            updated = true;
            return { ...node, data: { ...data, ...patch } };
          })
        );

        if (updated) {
          setHasUnsavedChanges(true);
        }
      } catch {
        // ignore — smart defaults are best-effort
      }
    };

    applySmartDefaults();
  }, [showSetupWizard, nodes.length]);

  // Prevent body scroll on Agent Studio page
  useEffect(() => {
    // Always hide overflow on the body when on Agent Studio page
    document.body.style.overflow = 'hidden';

    // Cleanup on unmount - restore default overflow
    return () => {
      document.body.style.overflow = '';
    };
  }, []);

  const { validateConnection } = useSchemaValidation();

  const { agentId } = useParams<{ agentId: string }>();
  const navigate = useNavigate();
  const { toast: notify } = useToast();
  // True from the moment an agent's workflow is requested until its nodes have
  // been mounted and framed — drives the canvas loading overlay.
  const [isLoadingWorkflow, setIsLoadingWorkflow] = useState(!!agentId);
  // Bumped by every agent load, so a slower earlier load can tell it was replaced.
  const agentLoadRef = useRef(0);
  const edgeReconnectSuccessful = useRef(true);

  // Double-clicking a node focuses the view on it
  const onNodeDoubleClick: NodeMouseHandler = useCallback(
    (event, node) => {
      handleNodeDoubleClick(event, node, reactFlowInstance);
    },
    [reactFlowInstance]
  );

  // Compare workflows ignoring UI state fields
  const compareWorkflows = useCallback(
    (workflow1: Workflow | null, workflow2: Workflow | null): boolean => {
      if (!workflow1 || !workflow2) return false;

      const cleanWorkflow = (workflow: Workflow) => {
        const workflowCopy = JSON.parse(JSON.stringify(workflow));
        const { created_at, updated_at, ...remainingProps } = workflowCopy;
        const { nodes, edges } = stripTransientGraphFields(
          remainingProps.nodes || [],
          remainingProps.edges || []
        );
        return { ...remainingProps, nodes, edges };
      };

      const cleanWorkflow1 = cleanWorkflow(workflow1);
      const cleanWorkflow2 = cleanWorkflow(workflow2);
      return !isEqual(cleanWorkflow1, cleanWorkflow2);
    },
    []
  );

  useEffect(() => {
    if (isSettling) {
      const timer = setTimeout(() => {
        const settledState = { ...workflow, nodes, edges } as Workflow;
        lastSavedWorkflowRef.current = JSON.parse(JSON.stringify(settledState));

        setIsSettling(false);
        setHasUnsavedChanges(false);

        // The <ReactFlow fitView> prop only fits at mount — before async-loaded nodes exist — so
        // a freshly opened workflow (whose nodes can sit at large coordinates) renders off-screen.
        // Frame it now that its nodes have loaded.
        if (nodes.length > 0) reactFlowInstance?.fitView({ padding: 0.2 });
        // `workflow` is only set by the current load's fetch (loadAgent clears it and drops
        // stale results), so the settle pass that runs before any data leaves the overlay up.
        if (workflow) setIsLoadingWorkflow(false);
      }, 100);
      return () => clearTimeout(timer);
    }
  }, [isSettling, nodes, edges, workflow, reactFlowInstance]);

  useEffect(() => {
    if (isSettling || !lastSavedWorkflowRef.current) return;

    const timer = setTimeout(() => {
      const currentWorkflowState = { ...workflow, nodes, edges } as Workflow;
      const hasChanged = compareWorkflows(
        lastSavedWorkflowRef.current,
        currentWorkflowState
      );
      setHasUnsavedChanges(hasChanged);
    }, 300);

    return () => clearTimeout(timer);
  }, [nodes, edges, workflow, isSettling, compareWorkflows]);

  // Clipboard for node copy/paste (supports multi-node + edges)
  const clipboardRef = useRef<{ nodes: Node[]; edges: typeof edges } | null>(null);
  const [selectedNodes, setSelectedNodes] = useState<Node[]>([]);
  const [pendingDeletion, setPendingDeletion] = useState<{
    nodes: Node[];
    edges: Edge[];
  } | null>(null);

  // Always-current snapshot of nodes, so the per-node action callbacks below can
  // read the latest node without listing `nodes` in their deps (which would
  // change their identity on every drag and re-render every node).
  const nodesRef = useRef(nodes);
  useEffect(() => {
    nodesRef.current = nodes;
  }, [nodes]);
  // Same trick for edges/workflow so canvas-level node actions (e.g. the Start
  // node's inline Test) can read the latest graph without re-subscribing.
  const edgesRef = useRef(edges);
  useEffect(() => {
    edgesRef.current = edges;
  }, [edges]);
  const workflowRef = useRef(workflow);
  useEffect(() => {
    workflowRef.current = workflow;
  }, [workflow]);

  // Update node data (used for saving input values)
  const updateNodeData = useCallback(
    (nodeId: string, newData: Partial<NodeData>) => {
      setNodes((nds) =>
        nds.map((node) => {
          if (node.id === nodeId) {
            return {
              ...node,
              data: {
                ...node.data,
                ...newData,
              },
            };
          }
          return node;
        })
      );
    },
    [setNodes]
  );

  // Canvas AI assistant
  // The AI assistant has its own panel beside the canvas; the canvas makes room for it.
  const assistantEnabled = useFeatureFlagVisible(FeatureFlags.WORKFLOW.CONVERSATIONAL_TAB);
  const [showAssistant, setShowAssistant] = useState(false);
  const [assistantWidth, setAssistantWidth] = useState(ASSISTANT_PANEL_DEFAULT_WIDTH_PX);
  const [isResizingAssistant, setIsResizingAssistant] = useState(false);
  const assistantOffset = showAssistant && assistantEnabled ? assistantWidth : 0;
  // Opening, closing or resizing the panel changes the canvas column's width. The
  // canvas itself is pushed aside by moving the viewport by exactly the width the
  // column lost or gained, measured on the element as it changes, so nodes follow
  // the panel frame by frame whatever animates it. Culling is paused meanwhile:
  // React Flow measures a frame late, and culled nodes would blink out.
  const canvasRef = useRef<HTMLDivElement>(null);
  const [assistantTransitioning, setAssistantTransitioning] = useState(false);
  const assistantTransitioningRef = useRef(false);
  const transitionTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    assistantTransitioningRef.current = true;
    setAssistantTransitioning(true);
    if (transitionTimerRef.current) clearTimeout(transitionTimerRef.current);
    if (isResizingAssistant) return;
    transitionTimerRef.current = setTimeout(() => {
      assistantTransitioningRef.current = false;
      setAssistantTransitioning(false);
    }, 400);
  }, [assistantOffset, isResizingAssistant]);
  useEffect(() => {
    const element = canvasRef.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    let lastWidth: number | null = null;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width;
      if (typeof width !== "number") return;
      const previous = lastWidth;
      lastWidth = width;
      if (previous === null || width === previous || !assistantTransitioningRef.current || !reactFlowInstance) return;
      const viewport = reactFlowInstance.getViewport();
      reactFlowInstance.setViewport({ ...viewport, x: viewport.x + (width - previous) }, { duration: 0 });
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [reactFlowInstance]);
  // Restore functions to nodes after loading
  const restoreNodeFunctions = useCallback(
    (loadedNodes: Node[]): Node[] => {
      return loadedNodes.map((node) => {
        const hydrated = nodeRegistry.hydrateNode(node);
        return {
          ...hydrated,
          data: {
            ...hydrated.data,
            updateNodeData,
          },
        };
      });
    },
    [updateNodeData]
  );

  // The assistant reads the person's most recent test run itself, so a failing
  // run never has to be copied out of the debug view and pasted into the chat.
  const testHistoryRef = useRef(testHistory);
  testHistoryRef.current = testHistory;
  // "Fix with AI" on an older run pins that run as what the assistant reads.
  const pinnedRunIdRef = useRef<string | null>(null);
  const getLastTestRun = useCallback(() => {
    const pinned = pinnedRunIdRef.current
      ? testHistoryRef.current.find((run) => run.id === pinnedRunIdRef.current)
      : undefined;
    const latest = pinned ?? testHistoryRef.current[0];
    if (!latest) return null;
    return { inputs: latest.inputs, response: latest.response, error: latest.error };
  }, []);

  const assistant = useCanvasAssistant({
    nodes,
    edges,
    setNodes,
    setEdges,
    hydrateNodes: restoreNodeFunctions,
    onStructureChanged: requestAutoArrange,
    getLastTestRun,
    selectedNodeId: selectedNodes.length === 1 ? selectedNodes[0].id : null,
    workflowScopeId: agentId,
  });

  const openAssistantPanel = useCallback(() => {
    setShowAssistant(true);
  }, []);

  // Centre the canvas on a node and, when asked, open its settings dialog (the
  // node's own settings button, so the right dialog opens for every node type).
  const focusNodeOnCanvas = useCallback(
    (nodeId: string, openSettings: boolean) => {
      reactFlowInstance?.fitView({ nodes: [{ id: nodeId }], duration: 400, padding: 0.5, maxZoom: 1.4 });
      if (!openSettings) return;
      setTimeout(() => {
        const nodeEl = document.querySelector(`[data-id="${nodeId}"]`);
        nodeEl?.querySelector<HTMLButtonElement>("[data-node-settings]")?.click();
      }, 450);
    },
    [reactFlowInstance]
  );

  const nodeName = useCallback(
    (id: string) => (nodes.find((n) => n.id === id)?.data?.name as string | undefined) ?? "this step",
    [nodes]
  );

  const assistNode = useCallback(
    (id: string, action: "explain_node" | "improve_prompt" | "generate_code" | "suggest_tests" | "explain_step") => {
      openAssistantPanel();
      if (action === "generate_code") {
        const instruction = window.prompt(`What should "${nodeName(id)}" do?`);
        if (!instruction?.trim()) return;
        assistant.runAssist(action, [id], instruction.trim(), `Generate "${nodeName(id)}": ${instruction.trim()}`);
        return;
      }
      assistant.runAssist(action, [id]);
    },
    [assistant, nodeName, openAssistantPanel]
  );

  const fixNodeWithAi = useCallback(
    (id: string, problem: string) => {
      openAssistantPanel();
      assistant.sendMessage(`Fix the step "${nodeName(id)}": ${problem}. Fill it in sensibly, test, and finish.`, [id]);
    },
    [assistant, nodeName, openAssistantPanel]
  );

  // "Add a step with AI" on an output handle: one sentence, one connected step.
  const addStepWithAi = useCallback(
    (nodeId: string, handleId: string, handleLabel: string, instruction: string) => {
      openAssistantPanel();
      void assistant.addStepWithAi(nodeId, handleId, handleLabel, instruction);
    },
    [assistant, openAssistantPanel]
  );

  const assistGroup = useCallback(
    (groupId: string, action: "explain_group" | "optimize") => {
      const members = nodes.filter((n) => (n.parentId ?? n.parentNode) === groupId).map((n) => n.id);
      if (members.length === 0) return;
      openAssistantPanel();
      assistant.runAssist(action, members);
    },
    [assistant, nodes, openAssistantPanel]
  );

  const selectedExecutableIds = useMemo(
    () => selectedNodes.filter((n) => !isGroupNode(n)).map((n) => n.id),
    [selectedNodes]
  );

  const assistSelection = useCallback(
    (action: "explain_group" | "optimize") => {
      if (selectedExecutableIds.length === 0) return;
      openAssistantPanel();
      assistant.runAssist(action, selectedExecutableIds);
    },
    [assistant, openAssistantPanel, selectedExecutableIds]
  );

  // "Fix with AI" on a test run: that run is what the assistant reads for this message.
  // sendMessage reads the run only after starting the conversation (an await), so the
  // pin must stay until it has finished; clearing it at once sent the newest run instead.
  const fixTestRun = useCallback(
    async (run: TestRunRecord) => {
      pinnedRunIdRef.current = run.id;
      setActiveTab("workflow");
      openAssistantPanel();
      try {
        await assistant.sendMessage(
          `The test run "${run.label}" did not go well. Look at what happened, find the cause, fix it, and test again.`
        );
      } finally {
        // A later "Fix with AI" click may have pinned another run meanwhile; leave that one.
        if (pinnedRunIdRef.current === run.id) pinnedRunIdRef.current = null;
      }
    },
    [assistant, openAssistantPanel]
  );

  // A suggested test message runs in the Executions tab. The panel tests
  // `currentTestConfig`, so snapshot the canvas into it (as testWorkflowFromCanvas
  // does) and hand the panel a one-shot run request; the id makes each click a new run.
  const [suggestedRun, setSuggestedRun] = useState<{ id: string; message: string } | null>(null);
  const runSuggestedTest = useCallback((message: string) => {
    const current = workflowRef.current;
    setCurrentTestConfig({
      ...(current || {}),
      nodes: nodesRef.current,
      edges: edgesRef.current,
      testInput: { ...(current?.testInput ?? {}), message },
    } as Workflow);
    setSuggestedRun({ id: uuidv4(), message });
    setShowNodePanel(false);
    setShowWorkflowPanel(false);
    setActiveTab("executions");
  }, []);
  // Cleared once the panel takes it, so coming back to the tab doesn't run it again.
  const clearSuggestedRun = useCallback(() => setSuggestedRun(null), []);

  // "/explain", "/review", ... from the composer.
  const handleAssistantCommand = useCallback(
    (command: string, rest: string, taggedIds?: string[]) => {
      // Steps tagged in the message win over the canvas selection; the words after
      // the command are the instruction ("/optimize by merging the two routers").
      const focus = taggedIds?.length ? taggedIds : selectedExecutableIds;
      const instruction = rest.trim() || undefined;
      switch (command) {
        case "explain":
          if (focus.length === 1) assistant.runAssist("explain_node", focus, instruction);
          else if (focus.length > 1) assistant.runAssist("explain_group", focus, instruction);
          else assistant.runAssist("describe_workflow", [], instruction);
          return;
        case "describe":
          assistant.runAssist("describe_workflow", [], instruction);
          return;
        case "optimize":
          assistant.runAssist("optimize", focus, instruction);
          return;
        case "review":
          assistant.runAssist("review", [], instruction);
          return;
        case "tests":
          assistant.runAssist("suggest_tests", focus.slice(0, 1), instruction);
          return;
        case "fix":
          assistant.sendMessage(rest || FIX_ISSUES_MESSAGE, focus);
          return;
        case "undo":
          if (!assistant.undoChanges()) toast("Nothing to undo.");
          return;
        default:
          assistant.sendMessage(`${command} ${rest}`.trim(), focus);
      }
    },
    [assistant, selectedExecutableIds]
  );

  const mentionables = useMemo(
    () =>
      nodes
        .filter((n) => !isGroupNode(n) && typeof n.data?.name === "string")
        .map((n) => ({
          id: n.id,
          name: n.data.name as string,
          hint: n.type,
          icon: <NodeMiniIcon type={n.type} className="h-5 w-5" />,
        })),
    [nodes]
  );

  // Undo/Redo functionality
  const { undo, redo, canUndo, canRedo, takeSnapshot, resetHistory } =
    useUndoRedo(nodes, edges, setNodes, setEdges, {
      hydrateNodes: restoreNodeFunctions,
    });

  // Handle graph data loaded from file
  const handleWorkflowLoaded = useCallback(
    (loadedWorkflow: Workflow, isUploaded = false) => {
      const loadedNodes = loadedWorkflow.nodes || [];
      const loadedEdges = loadedWorkflow.edges || [];
      // Repair any stale group references (e.g. a group removed outside the editor) so React
      // Flow never sees a missing parent.
      const nodesWithFunctions = sanitizeGroupedNodes(restoreNodeFunctions(loadedNodes));

      // Add arrow markers to existing edges
      const edgesWithMarkers = loadedEdges.map((edge) => ({
        ...edge,
        type: "default",
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 16,
          height: 16,
          color: "hsl(var(--brand-600))",
        },
        style: {
          strokeWidth: 2,
          stroke: "hsl(var(--brand-600))",
          strokeDasharray: "7,7",
        },
      }));

      // Reset undo baseline to the loaded graph and discard any existing history
      resetHistory({ nodes: nodesWithFunctions, edges: edgesWithMarkers });
      setNodes(nodesWithFunctions);
      setEdges(edgesWithMarkers);
      setWorkflow(loadedWorkflow);

      if (!isUploaded) {
        setIsSettling(true);
        setHasUnsavedChanges(false);
      }
    },
    [resetHistory, restoreNodeFunctions, setNodes, setEdges, setWorkflow]
  );

  const loadAgent = useCallback(
    async (agentId: string) => {
      const load = ++agentLoadRef.current;
      const replaced = () => load !== agentLoadRef.current;
      setIsLoadingWorkflow(true);
      // Start from a blank editor. Only this load's fetch sets `workflow` again, and the
      // previous agent's graph can't show, be saved or count as unsaved meanwhile, or if this fails.
      setWorkflow(undefined);
      lastSavedWorkflowRef.current = null;
      setNodes([]);
      setEdges([]);
      resetHistory({ nodes: [], edges: [] });
      try {
        const agent = await getAgentConfig(agentId);
        if (replaced()) return;
        // apiRequest answers a 403 with null instead of throwing.
        if (!agent) throw new Error(`Agent ${agentId} could not be loaded`);
        setAgent(agent);
        const asked = askedVersion.current;
        askedVersion.current = null;
        // Only a version of this agent; anything else opens the live one.
        const version = asked && asked !== agent.workflow_id ? await getWorkflowById(asked).catch(() => null) : null;
        if (replaced()) return;
        const workflow = version?.agent_id === agentId ? version : await getWorkflowById(agent.workflow_id);
        if (replaced()) return;
        if (!workflow) throw new Error(`Workflow ${agent.workflow_id} could not be loaded`);
        handleWorkflowLoaded(workflow);
      } catch (error) {
        // A newer load owns the overlay now; only the current one may clear it.
        if (replaced()) return;
        // Nothing to mount — don't leave the overlay up forever.
        setIsLoadingWorkflow(false);
        throw error;
      }
    },
    [handleWorkflowLoaded, resetHistory, setNodes, setEdges]
  );

  const handleAgentUpdated = useCallback(async () => {
    const agent = await getAgentConfig(agentId);
    if (!agent) return;
    setAgent(agent);
  }, [agentId]);

  const handleActiveWorkflowChange = useCallback(
    async (workflow: Workflow) => {
      if (agentId) {
        try {
          await updateAgentConfig(agentId, { workflow_id: workflow.id });
          await handleAgentUpdated();
        } catch (error) {
          // ignore
        }
      }
    },
    [agentId, handleAgentUpdated]
  );

  const onDragOver = useCallback((event: React.DragEvent) => {
    handleDragOver(event);
  }, []);

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      const dropped = handleDrop(event, reactFlowInstance, restoreNodeFunctions, setNodes);
      // A node dropped from the sidebar onto a group joins that group.
      if (dropped) setNodes((nds) => applyDragReparenting(nds, [dropped.id]));
    },
    [reactFlowInstance, restoreNodeFunctions, setNodes]
  );

  useEffect(() => {
    if (!agentId) return;

    let cancelled = false;
    loadAgent(agentId).catch(() => {
      if (cancelled || isServerDown()) return;
      notify({
        title: "Could not open agent",
        description: "This agent may not exist or you may not have access.",
        variant: "destructive",
      });
      navigate("/ai-agents", { replace: true });
    });

    return () => {
      cancelled = true;
    };
  }, [agentId, loadAgent, navigate, notify]);

  // One gate for connect, reconnect, and assistant edges
  const checkConnection = useCallback(
    (params: Connection, ignoreEdgeId?: string): { ok: boolean; reason?: string } => {
      if (!validateConnection(params)) {
        return { ok: false };
      }
      const scopedEdges = ignoreEdgeId ? edges.filter((e) => e.id !== ignoreEdgeId) : edges;
      const subAgentCheck = validateSubAgentConnection(params, nodes, scopedEdges);
      if (!subAgentCheck.ok) return subAgentCheck;
      return validateLoopConnection(params, nodes, scopedEdges);
    },
    [validateConnection, nodes, edges]
  );

  // Connection handler
  const onConnect = useCallback(
    (params: Connection) => {
      const check = checkConnection(params);
      if (!check.ok) {
        if (check.reason) toast.error(check.reason);
        return;
      }

      // Add arrow marker to the edge
      const edgeWithMarker = {
        ...params,
        type: "default",
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 16,
          height: 16,
          color: "hsl(var(--brand-600))",
        },
        style: {
          strokeWidth: 2,
          stroke: "hsl(var(--brand-600))",
          strokeDasharray: "7,7",
        },
      };

      setEdges((eds) => addEdge(edgeWithMarker, eds));
    },
    [setEdges, checkConnection]
  );

  const onReconnectStart = useCallback(() => {
    edgeReconnectSuccessful.current = false;
  }, []);

  const onReconnect = useCallback(
    (oldEdge: Edge, newConnection: Connection) => {
      const check = checkConnection(newConnection, oldEdge.id);
      if (!check.ok) {
        if (check.reason) toast.error(check.reason);
        edgeReconnectSuccessful.current = true;
        return;
      }
      edgeReconnectSuccessful.current = true;
      setEdges((els) => reconnectEdge(oldEdge, newConnection, els));
    },
    [setEdges, checkConnection]
  );

  const onReconnectEnd = useCallback((_, edge) => {
    if (!edgeReconnectSuccessful.current) {
      setEdges((eds) => eds.filter((e) => e.id !== edge.id));
    }

    edgeReconnectSuccessful.current = true;
  }, []);

  // --- Minimap auto-reveal ---------------------------------------------------
  // Show the minimap the moment the user moves around the canvas, then fade it
  // back out ~1.5s after they stop. Keeps the corner clear while idle but gives
  // an overview the instant you start navigating.
  const revealMinimap = useCallback(() => {
    setMinimapVisible(true);
    if (minimapHideTimer.current) clearTimeout(minimapHideTimer.current);
    minimapHideTimer.current = setTimeout(() => setMinimapVisible(false), 1500);
  }, []);

  // onMove also fires for programmatic viewport changes (initial fitView, auto-arrange,
  // search focus, zoom buttons), which pass a null sourceEvent — ignore those so the
  // minimap only reacts to real user pans/zooms and never flashes on load.
  const handleCanvasMove = useCallback(
    (event: MouseEvent | TouchEvent | null) => {
      if (event) revealMinimap();
    },
    [revealMinimap]
  );

  // Clear any pending hide timer on unmount.
  useEffect(
    () => () => {
      if (minimapHideTimer.current) clearTimeout(minimapHideTimer.current);
    },
    []
  );

  const toggleNodePanel = () => {
    setShowNodePanel(!showNodePanel);
    if (showWorkflowPanel) setShowWorkflowPanel(false);
    // Leaving/reopening the panel manually exits replace mode.
    if (replaceTargetId) setReplaceTargetId(null);
  };

  const toggleWorkflowPanel = () => {
    setShowWorkflowPanel(!showWorkflowPanel);
    if (showNodePanel) setShowNodePanel(false);
  };

  // Add updateNodeData callback to all nodes that need it
  useEffect(() => {
    setNodes((nds) => restoreNodeFunctions(nds));
  }, [restoreNodeFunctions, setNodes]);

  const addNewNode = (
    nodeType: string,
    nodePosition?: { x: number; y: number }
  ) => {
    const id = uuidv4();
    const position = nodePosition ?? {
      x: Math.random() * 400 + 100,
      y: Math.random() * 300 + 100,
    };

    const newNode = nodeRegistry.createNode(nodeType, id, position);
    if (newNode) {
      // Add updateNodeData function to the node data if it's a node type that needs it

      const addedNodes = restoreNodeFunctions([newNode]);

      setNodes((nds) => [...nds, ...addedNodes]);
    }
  };

  useEffect(() => {
    if (!executionState) return;
    // BottomPanel reports its run state on mount, before the workflow has loaded.
    // Spreading the missing workflow would make a stand-in object that looks loaded.
    setWorkflow((current) => (current ? { ...current, executionState } : current));
  }, [executionState]);

  const handleSaveWorkflow = async () => {
    if (!workflow) return;

    try {
      const updatedWorkflowData = {
        ...workflow,
        nodes: nodes,
        edges: edges,
      };

      await updateWorkflow(workflow.id, updatedWorkflowData);
      setWorkflow(updatedWorkflowData);
      lastSavedWorkflowRef.current = updatedWorkflowData;
      setHasUnsavedChanges(false);
      setRefreshKey((prevKey) => prevKey + 1);
    } catch (error) {
      toast.error(extractErrorMessage(error, "Could not save the workflow."));
      throw error;
    }
  };
  const handleUpdateWorkflowTestInputs = (inputs: Record<string, string>) => {
    setWorkflow((current) => (current ? { ...current, testInput: inputs } : current));
  };

  // Cap the in-memory history so a long session doesn't grow unbounded.
  const handleAddTestRun = useCallback((record: TestRunRecord) => {
    setTestHistory((prev) => [record, ...prev].slice(0, 50));
  }, []);
  const handleClearTestHistory = useCallback(() => setTestHistory([]), []);

  // Snapshot the current graph into the test config so the Executions page tests
  // exactly what's on the canvas, then switch to the Executions tab.
  const openExecutions = (graphData: Workflow) => {
    setCurrentTestConfig(graphData);
    setShowNodePanel(false);
    setShowWorkflowPanel(false);
    setActiveTab("executions");
  };

  // "Test" buttons (bottom panel, setup wizard) now open the Executions page.
  const handleTestGraph = (graphData: Workflow) => {
    openExecutions(graphData);
  };

  // Tab switch between the graph editor, executions/test page, and evaluations.
  const handleTabChange = (tab: string) => {
    if (tab === "executions") {
      // Re-snapshot the live graph on entry so the test always reflects the
      // current canvas, and close editor-only drawers.
      openExecutions({ ...workflow, nodes, edges } as Workflow);
    } else if (tab === "evaluations") {
      setShowNodePanel(false);
      setShowWorkflowPanel(false);
      setActiveTab("evaluations");
    } else {
      setActiveTab("workflow");
    }
  };

  // Handle selection change — highlight edges connected to any selected node.
  // Only edges whose className actually toggles get a new object reference; the
  // rest keep their identity so they don't re-render, and if nothing changed we
  // return the same array so React bails out of the state update entirely.
  const onSelectionChange = useCallback(({ nodes: selNodes }) => {
    setSelectedNodes(selNodes || []);

    const selectedIds = new Set((selNodes || []).map((n: Node) => n.id));
    setEdges((eds) => {
      let changed = false;
      const next = eds.map((edge) => {
        const isConnected =
          selectedIds.size >= 1 &&
          (selectedIds.has(edge.source) || selectedIds.has(edge.target));
        const nextClassName = isConnected ? 'animated-edge' : '';
        // Treat undefined/'' as equivalent so untouched edges keep their reference.
        if ((edge.className || '') === nextClassName) return edge;
        changed = true;
        return { ...edge, className: nextClassName };
      });
      return changed ? next : eds;
    });
  }, [setEdges]);

  // Take snapshot when nodes or edges change (for undo/redo)
  useEffect(() => {
    if (!isSettling) {
      takeSnapshot();
    }
  }, [nodes, edges, isSettling, takeSnapshot]);

  const handleAddNodeFromContextMenu = useCallback(
    (nodeType: string, position: { x: number; y: number }) => {
      addNewNode(nodeType, position);
      setContextMenuPosition(null);
    },
    [addNewNode]
  );

  // Handler for right-click on canvas (capture position without preventing default)
  const handleCanvasContextMenu = useCallback(
    (event: React.MouseEvent) => {
      if (reactFlowInstance) {
        const flowPosition = reactFlowInstance.screenToFlowPosition({
          x: event.clientX,
          y: event.clientY,
        });
        setContextMenuPosition(flowPosition);
      }
    },
    [reactFlowInstance]
  );

  // Clipboard handlers for copy/paste
  // Copy selected nodes and their internal edges to clipboard
  const copySelectedNodes = useCallback(() => {
    const copied = getSelectedWithGroupChildren(nodesRef.current);
    if (copied.length === 0) return;

    const copiedIds = new Set(copied.map((n) => n.id));
    const connectedEdges = edgesRef.current.filter(
      (edge) => copiedIds.has(edge.source) && copiedIds.has(edge.target)
    );

    const byId = new Map(nodesRef.current.map((n) => [n.id, n]));
    clipboardRef.current = {
      nodes: copied.map((n) => ({
        ...n,
        positionAbsolute: getAbsolutePosition(n, byId),
      })),
      edges: connectedEdges.map((e) => ({ ...e })),
    };
  }, []);

  // Paste nodes and edges from clipboard with new IDs
  const pasteFromClipboard = useCallback(() => {
    if (!clipboardRef.current || clipboardRef.current.nodes.length === 0) return;

    const { nodes: copiedNodes, edges: copiedEdges } = clipboardRef.current;
    const offset = 40;

    const idMap = new Map<string, string>();
    copiedNodes.forEach((node) => idMap.set(node.id, uuidv4()));

    // Remaps ids and group membership, and offsets root-level nodes (see prepareNodesForPaste).
    // Pasted copies get "(n)" names so they stay distinguishable from their originals.
    const newNodes: Node[] = withCopyNames(
      prepareNodesForPaste(copiedNodes, nodesRef.current, idMap, offset).map(
        (node) => ({ ...node, data: { ...node.data } })
      ),
      nodesRef.current
    );

    const newEdges = copiedEdges.map((edge) => ({
      ...edge,
      id: uuidv4(),
      source: idMap.get(edge.source)!,
      target: idMap.get(edge.target)!,
      selected: false,
      className: '',
    }));

    setNodes((nds) => orderGroupsFirst([...nds, ...newNodes]));
    setEdges((eds) => [...eds, ...newEdges]);
    clipboardRef.current = null;
  }, [setNodes, setEdges]);

  // --- Per-node actions (exposed to nodes via NodeActionsContext) ------------

  // Copy a single node to the clipboard; paste it with Cmd/Ctrl+V.
  const copyNode = useCallback((id: string) => {
    const node = nodesRef.current.find((n) => n.id === id);
    if (!node) return;
    clipboardRef.current = { nodes: [{ ...node }], edges: [] };
  }, []);

  // Duplicate a single node in place (offset, without its edges) and select it.
  const duplicateNode = useCallback(
    (id: string) => {
      setNodes((nds) => {
        const original = nds.find((n) => n.id === id);
        if (!original) return nds;
        const offset = 40;
        const { position } = original;
        const [clone] = withCopyNames(
          [
            {
              ...original,
              id: uuidv4(),
              position: {
                x: (position?.x || 0) + offset,
                y: (position?.y || 0) + offset,
              },
              data: { ...original.data, updateNodeData },
              selected: true,
            },
          ],
          nds
        );
        return [
          ...nds.map((n) => (n.selected ? { ...n, selected: false } : n)),
          clone,
        ];
      });
    },
    [setNodes, updateNodeData]
  );

  // Replace an existing node with a fresh node of `newType`, in place: keep the
  // same position and reconnect the replaced node's incoming/outgoing edges to
  // the new node's input/output handles. Config is not carried across types.
  const replaceNode = useCallback(
    (targetId: string, newType: string) => {
      const target = nodesRef.current.find((n) => n.id === targetId);
      if (!target) return;
      const newId = uuidv4();
      const created = nodeRegistry.createNode(newType, newId, target.position);
      if (!created) return;
      const [restored] = restoreNodeFunctions([created]);

      const newSourceHandle = pickReplacementHandle(restored, "source");
      const newTargetHandle = pickReplacementHandle(restored, "target");

      // Keep the replacement in the same group (its position is already group-relative).
      const parentId = getParentId(target);
      const replacement = parentId ? { ...restored, parentId } : restored;
      setNodes((nds) => nds.map((n) => (n.id === targetId ? replacement : n)));
      setEdges((eds) =>
        eds.map((edge) => {
          if (edge.source === targetId) {
            return { ...edge, source: newId, sourceHandle: newSourceHandle };
          }
          if (edge.target === targetId) {
            return { ...edge, target: newId, targetHandle: newTargetHandle };
          }
          return edge;
        })
      );
    },
    [setNodes, setEdges, restoreNodeFunctions]
  );

  // Open the Available Nodes sidebar in "replace" mode for a node.
  const requestReplaceNode = useCallback((id: string) => {
    setReplaceTargetId(id);
    setShowWorkflowPanel(false);
    setShowNodePanel(true);
  }, []);

  // The sidebar's add handler: in replace mode swap the target node; otherwise
  // add a new node as usual.
  const handlePanelAddNode = useCallback(
    (nodeType: string) => {
      if (replaceTargetId) {
        replaceNode(replaceTargetId, nodeType);
        setReplaceTargetId(null);
        setShowNodePanel(false);
      } else {
        addNewNode(nodeType);
      }
    },
    [replaceTargetId, replaceNode]
  );

  // Run the full workflow from the Executions panel. Stable (reads the latest
  // graph through refs) so the NodeActionsContext value doesn't churn on every
  // drag/edit. Mirrors openExecutions(); inlined so the deps can stay empty.
  const testWorkflowFromCanvas = useCallback(() => {
    setCurrentTestConfig({
      ...(workflowRef.current || {}),
      nodes: nodesRef.current,
      edges: edgesRef.current,
    } as Workflow);
    setShowNodePanel(false);
    setShowWorkflowPanel(false);
    setActiveTab("executions");
  }, []);

  const { deleteElements } = useReactFlow();
  const storeApi = useStoreApi();

  // --- Visual node groups (editor-only; see utils/nodeGroups) -----------------
  // The group whose name dialog is open; `isNew` right after "Group nodes".
  const [groupRenameTarget, setGroupRenameTarget] = useState<{
    id: string;
    isNew: boolean;
  } | null>(null);
  const [pendingGroupDeletion, setPendingGroupDeletion] =
    useState<GroupDeletionPlan | null>(null);
  // Group highlighted as the drop target while a node is dragged over it.
  const [dropTargetGroupId, setDropTargetGroupId] = useState<string | null>(null);

  const groupSelection = useCallback(() => {
    const memberIds = storeApi
      .getState()
      .getNodes()
      .filter((n) => n.selected && !isGroupNode(n))
      .map((n) => n.id);
    if (memberIds.length === 0) return;
    const groupId = uuidv4();
    setNodes((nds) =>
      groupNodes(nds, memberIds, groupId).map((n) =>
        n.id === groupId
          ? { ...n, selected: true }
          : n.selected
            ? { ...n, selected: false }
            : n
      )
    );
    setEdges((eds) =>
      eds.some((e) => e.selected)
        ? eds.map((e) => (e.selected ? { ...e, selected: false } : e))
        : eds
    );
    storeApi.setState({ nodesSelectionActive: false });
    setGroupRenameTarget({ id: groupId, isNew: true });
  }, [setNodes, setEdges, storeApi]);

  const ungroupGroup = useCallback(
    (groupId: string) => setNodes((nds) => ungroupNodes(nds, groupId)),
    [setNodes]
  );

  // Selected groups are dissolved; selected nodes inside an unselected group leave it.
  const ungroupSelection = useCallback(() => {
    const selected = storeApi.getState().getNodes().filter((n) => n.selected);
    const groupIds = new Set(selected.filter(isGroupNode).map((n) => n.id));
    const looseChildIds = selected
      .filter((n) => !isGroupNode(n) && getParentId(n) && !groupIds.has(getParentId(n)!))
      .map((n) => n.id);
    if (groupIds.size === 0 && looseChildIds.length === 0) return;
    setNodes((nds) => {
      let next = nds;
      for (const id of groupIds) next = ungroupNodes(next, id);
      for (const id of looseChildIds) next = reparentNode(next, id, null);
      return next;
    });
    storeApi.setState({ nodesSelectionActive: false });
  }, [setNodes, storeApi]);

  const fitGroup = useCallback(
    (groupId: string) => setNodes((nds) => fitGroupToChildren(nds, groupId, "fit")),
    [setNodes]
  );

  const renameGroup = useCallback(
    (groupId: string) => setGroupRenameTarget({ id: groupId, isNew: false }),
    []
  );

  const applyGroupName = useCallback(
    (groupId: string, name: string) =>
      setNodes((nds) =>
        nds.map((n) => (n.id === groupId ? { ...n, data: { ...n.data, name } } : n))
      ),
    [setNodes]
  );

  const setGroupColor = useCallback(
    (groupId: string, color: string) =>
      setNodes((nds) =>
        nds.map((n) =>
          n.id === groupId ? { ...n, data: { ...n.data, color } } : n
        )
      ),
    [setNodes]
  );

  const requestDeleteGroup = useCallback((groupId: string) => {
    setPendingGroupDeletion(planGroupDeletion(nodesRef.current, [groupId]));
  }, []);

  const confirmGroupDeletion = useCallback(
    (mode: "group-only" | "with-contents") => {
      if (!pendingGroupDeletion) return;
      const next = applyGroupDeletion(
        nodesRef.current,
        edgesRef.current,
        pendingGroupDeletion,
        mode
      );
      setNodes(next.nodes);
      setEdges(next.edges);
      storeApi.setState({ nodesSelectionActive: false });
      setPendingGroupDeletion(null);
    },
    [pendingGroupDeletion, setNodes, setEdges, storeApi]
  );

  // Highlight the group a dragged node would join if dropped now.
  const handleNodeDrag = useCallback(
    (_event: React.MouseEvent, node: Node, dragged: Node[]) => {
      revealMinimap();
      if (isGroupNode(node)) return;
      const draggedIds = new Set((dragged?.length ? dragged : [node]).map((n) => n.id));
      const target = findGroupAtNode(nodesRef.current, node, draggedIds);
      const next = target && target !== getParentId(node) ? target : null;
      setDropTargetGroupId((prev) => (prev === next ? prev : next));
    },
    [revealMinimap]
  );

  // On drop, dragged nodes join/leave groups based on where they landed.
  const reparentDraggedNodes = useCallback(
    (dragged: Node[]) => {
      setDropTargetGroupId(null);
      const ids = dragged.map((n) => n.id);
      if (ids.length) setNodes((nds) => applyDragReparenting(nds, ids));
    },
    [setNodes]
  );
  const handleNodeDragStop = useCallback(
    (_event: React.MouseEvent, node: Node, dragged: Node[]) =>
      reparentDraggedNodes(dragged?.length ? dragged : [node]),
    [reparentDraggedNodes]
  );
  const handleSelectionDragStop = useCallback(
    (_event: React.MouseEvent, dragged: Node[]) => reparentDraggedNodes(dragged),
    [reparentDraggedNodes]
  );

  const nodeActionsValue = useMemo(
    () => ({
      duplicateNode,
      copyNode,
      requestReplaceNode,
      testWorkflow: testWorkflowFromCanvas,
      renameGroup,
      ungroup: ungroupGroup,
      setGroupColor,
      fitGroup,
      requestDeleteGroup,
      assistNode,
      fixNodeWithAi,
      assistGroup,
      addStepWithAi,
    }),
    [
      duplicateNode,
      copyNode,
      requestReplaceNode,
      testWorkflowFromCanvas,
      renameGroup,
      ungroupGroup,
      setGroupColor,
      fitGroup,
      requestDeleteGroup,
      assistNode,
      fixNodeWithAi,
      assistGroup,
      addStepWithAi,
    ]
  );

  const requestDeleteSelection = useCallback(() => {
    if (activeTab !== "workflow") return false;
    if (pendingDeletion || pendingGroupDeletion) return false;
    const { getNodes, edges: storeEdges } = storeApi.getState();
    const selNodes = getNodes().filter((n) => n.selected);
    const selEdges = storeEdges.filter((e) => e.selected);
    if (selNodes.length === 0 && selEdges.length === 0) return false;
    // A selection containing a group asks whether to keep the group's nodes
    // (React Flow would otherwise delete a parent's children along with it).
    const selectedGroupIds = selNodes.filter(isGroupNode).map((n) => n.id);
    if (selectedGroupIds.length > 0) {
      setPendingGroupDeletion(
        planGroupDeletion(
          getNodes(),
          selectedGroupIds,
          selNodes.map((n) => n.id),
          selEdges
        )
      );
      return true;
    }
    if (selNodes.length === 0) {
      deleteElements({ nodes: [], edges: selEdges });
      storeApi.setState({ nodesSelectionActive: false });
      return true;
    }
    setPendingDeletion({ nodes: selNodes, edges: selEdges });
    return true;
  }, [activeTab, deleteElements, pendingDeletion, pendingGroupDeletion, storeApi]);

  const confirmPendingDeletion = useCallback(async () => {
    if (!pendingDeletion) return;
    deleteElements(pendingDeletion);
    storeApi.setState({ nodesSelectionActive: false });
    setPendingDeletion(null);
  }, [deleteElements, pendingDeletion, storeApi]);

  // Keyboard shortcuts for canvas interactions
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;

      // Compare lowercase keys
      const isUndo =
        (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey;
      const isRedo =
        (e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "z";

      // Skip undo/redo if typing or inside an open dialog
      if (isUndo || isRedo) {
        if (isEditableEventTarget(target) || target.closest('[role="dialog"]')) return;
        e.preventDefault();
        if (isUndo) undo();
        else redo();
        return;
      }

      // Never hijack delete/copy/paste while typing in a field or inside a dialog.
      if (isEditableEventTarget(target) || target.closest('[role="dialog"]'))
        return;

      if (e.key === "Backspace") {
        if (target.closest('[role="alertdialog"]')) return;
        if (requestDeleteSelection()) e.preventDefault();
        return;
      }

      // ⌘G groups the selected nodes, ⇧⌘G ungroups.
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "g") {
        if (activeTab !== "workflow") return;
        e.preventDefault();
        if (e.shiftKey) ungroupSelection();
        else groupSelection();
        return;
      }

      const isReactFlowCanvas =
        target.closest(".react-flow__viewport") ||
        target.closest(".react-flow__pane") ||
        target.closest(".react-flow__renderer");

      if ((e.ctrlKey || e.metaKey) && e.key === "c") {
        // ⌘C copies the current selection — keep it scoped to the canvas so it
        // doesn't swallow a normal text copy elsewhere on the page.
        if (!isReactFlowCanvas) return;
        e.preventDefault();
        copySelectedNodes();
      } else if ((e.ctrlKey || e.metaKey) && e.key === "v") {
        // ⌘V pastes clipboard nodes. Allow it from anywhere on the builder (not
        // only when the canvas has focus) so a node copied via its 3-dots menu
        // pastes even though the menu moved focus off the canvas. Only act when
        // there is actually something to paste.
        if (!clipboardRef.current) return;
        e.preventDefault();
        pasteFromClipboard();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    copySelectedNodes,
    pasteFromClipboard,
    requestDeleteSelection,
    undo,
    redo,
    activeTab,
    groupSelection,
    ungroupSelection,
  ]);

  // ---- Node search / command palette --------------------------------------
  const closeNodeSearch = useCallback(() => {
    setNodeSearchOpen(false);
    setNodeSearchQuery("");
    setNodeSearchAgentMode(false);
  }, []);

  // Overlay mode derived from state + input text:
  //  - "agent":   /agent was picked — typed text is sent to the AI assistant
  //  - "command": input starts with "/" — show the /agent command + node list
  //  - "search":  default — spotlight matching nodes on the canvas
  const nodeSearchModeType: "agent" | "command" | "search" = nodeSearchAgentMode
    ? "agent"
    : nodeSearchQuery.startsWith("/")
    ? "command"
    : "search";

  // Text after the leading "/" in command mode (filters both the node list and /agent)
  const nodeSearchCommandFilter =
    nodeSearchModeType === "command"
      ? nodeSearchQuery.slice(1).trim().toLowerCase()
      : "";

  // IDs of nodes matching the current query (null unless in search mode with text)
  const nodeSearchMatchIds = useMemo(() => {
    const query = nodeSearchQuery.trim().toLowerCase();
    if (!nodeSearchOpen || nodeSearchModeType !== "search" || !query) return null;

    const terms = query.split(/\s+/).filter(Boolean);
    const ids = new Set<string>();
    for (const node of nodes) {
      // Visual groups are searchable by their name (and by the word "group").
      const label = isGroupNode(node)
        ? "group"
        : nodeRegistry.getNodeType(node.type ?? "")?.label ?? "";
      const name = typeof node.data?.name === "string" ? node.data.name : "";
      const haystack = `${name} ${label} ${node.type ?? ""}`.toLowerCase();
      if (terms.every((term) => haystack.includes(term))) {
        ids.add(node.id);
      }
    }
    return ids;
  }, [nodes, nodeSearchOpen, nodeSearchModeType, nodeSearchQuery]);

  // Everything kept lit by the search: the matches plus the nodes inside a matched group
  // (so a found section is shown with its contents rather than as an empty frame).
  const nodeSearchLitIds = useMemo(() => {
    if (!nodeSearchMatchIds) return null;
    const lit = new Set(nodeSearchMatchIds);
    for (const node of nodes) {
      const parentId = getParentId(node);
      if (parentId && nodeSearchMatchIds.has(parentId)) lit.add(node.id);
    }
    return lit;
  }, [nodes, nodeSearchMatchIds]);

  // Nodes/edges with presentational search classNames layered on top of state.
  // Kept separate from `nodes`/`edges` so search never dirties or persists onto the workflow.
  // A matched group gets its own highlight class: "node-search-match" raises z-index, which
  // would lift the group above its nodes.
  const displayNodes = useMemo(() => {
    const renderable = toRenderableNodes(nodes);
    if (!nodeSearchMatchIds && !dropTargetGroupId) return renderable;
    const withClass = (node: Node, className: string) => ({
      ...node,
      className: [node.className, className].filter(Boolean).join(" "),
    });
    return renderable.map((node) => {
      if (isGroupNode(node)) {
        if (node.id === dropTargetGroupId) return withClass(node, "group-drop-target");
        if (!nodeSearchMatchIds) return node;
        return withClass(
          node,
          nodeSearchMatchIds.has(node.id) ? "group-search-match" : "node-search-dim"
        );
      }
      if (!nodeSearchMatchIds) return node;
      if (nodeSearchMatchIds.has(node.id)) return withClass(node, "node-search-match");
      return nodeSearchLitIds?.has(node.id) ? node : withClass(node, "node-search-dim");
    });
  }, [nodes, nodeSearchMatchIds, nodeSearchLitIds, dropTargetGroupId]);

  const displayEdges = useMemo(() => {
    if (!nodeSearchLitIds) return edges;
    return edges.map((edge) => {
      // Keep an edge lit only when both endpoints are lit; otherwise dim it.
      const connectsMatches =
        nodeSearchLitIds.has(edge.source) && nodeSearchLitIds.has(edge.target);
      if (connectsMatches) return edge;
      return {
        ...edge,
        className: [edge.className, "edge-search-dim"].filter(Boolean).join(" "),
      };
    });
  }, [edges, nodeSearchLitIds]);

  const nodeSearchMatchCount = nodeSearchMatchIds?.size ?? 0;

  // Enter → fit the viewport to the matched node(s)
  const focusSearchMatches = useCallback(() => {
    if (!reactFlowInstance || !nodeSearchMatchIds || nodeSearchMatchIds.size === 0) return;
    const matched = nodes
      .filter((n) => nodeSearchMatchIds.has(n.id))
      .map((n) => ({ id: n.id }));
    reactFlowInstance.fitView({
      nodes: matched,
      duration: 500,
      padding: 0.4,
      maxZoom: 1.4,
    });
  }, [reactFlowInstance, nodeSearchMatchIds, nodes]);

  // Results shown in the overlay: existing canvas nodes that matched the query.
  const nodeSearchExistingResults = useMemo(() => {
    if (!nodeSearchMatchIds) return [];
    return nodes
      .filter((n) => nodeSearchMatchIds.has(n.id))
      .map((n) => {
        if (isGroupNode(n)) {
          const count = nodes.filter((c) => getParentId(c) === n.id).length;
          return {
            id: n.id,
            name: (typeof n.data?.name === "string" && n.data.name.trim()) || DEFAULT_GROUP_NAME,
            typeLabel: `Group · ${count} ${count === 1 ? "node" : "nodes"}`,
            icon: "Group",
            category: "group",
          };
        }
        const def = nodeRegistry.getNodeType(n.type ?? "");
        const name =
          typeof n.data?.name === "string" && n.data.name.trim()
            ? n.data.name
            : def?.label ?? n.type ?? "Node";
        return {
          id: n.id,
          name,
          typeLabel: def?.label ?? n.type ?? "",
          icon: def?.icon ?? "Box",
          category: def?.category ?? "utils",
        };
      });
  }, [nodes, nodeSearchMatchIds]);

  // Registry node types offered in the results list (as "add new").
  //  - search mode:  fuzzy match to the query, capped
  //  - command mode: match the text after "/", full list
  //  - agent mode:   none
  const nodeSearchAddResults = useMemo(() => {
    if (!nodeSearchOpen) return [];

    let terms: string[];
    let cap: number;
    if (nodeSearchModeType === "command") {
      terms = nodeSearchCommandFilter.split(/\s+/).filter(Boolean);
      cap = Infinity;
    } else if (nodeSearchModeType === "search") {
      const query = nodeSearchQuery.trim().toLowerCase();
      if (!query) return [];
      terms = query.split(/\s+/).filter(Boolean);
      cap = 8;
    } else {
      return [];
    }

    const matches = nodeRegistry.getAllNodeTypes().filter((def) => {
      if (hiddenNodeTypes.has(def.type)) return false;
      const haystack = `${def.label} ${def.description} ${def.type}`.toLowerCase();
      return terms.every((term) => haystack.includes(term));
    });

    return (Number.isFinite(cap) ? matches.slice(0, cap) : matches).map((def) => ({
      type: def.type,
      label: def.label,
      description: def.description,
      icon: def.icon,
      category: def.category,
    }));
  }, [nodeSearchOpen, nodeSearchModeType, nodeSearchQuery, nodeSearchCommandFilter, hiddenNodeTypes]);

  // Whether the /agent command is offered (respects the chat-input feature flag)
  const showAgentCommand =
    showChatInput &&
    nodeSearchModeType === "command" &&
    (nodeSearchCommandFilter === "" || "agent".includes(nodeSearchCommandFilter));

  // Focus/center the viewport on a single node picked from the results list.
  const focusNodeFromSearch = useCallback(
    (nodeId: string) => {
      if (!reactFlowInstance) return;
      reactFlowInstance.fitView({
        nodes: [{ id: nodeId }],
        duration: 500,
        padding: 0.5,
        maxZoom: 1.4,
      });
    },
    [reactFlowInstance]
  );

  // Add a new node (from the "add new" results) at the center of the viewport, then close search.
  const addNodeFromSearch = useCallback(
    (nodeType: string) => {
      const position = reactFlowInstance
        ? reactFlowInstance.screenToFlowPosition({
            x: window.innerWidth / 2,
            y: window.innerHeight / 2,
          })
        : undefined;
      addNewNode(nodeType, position);
      closeNodeSearch();
    },
    [reactFlowInstance, addNewNode, closeNodeSearch]
  );

  // Enter agent mode (picked the /agent command) — swaps the "/…" text for an /agent badge
  const enterNodeSearchAgentMode = useCallback(() => {
    setNodeSearchAgentMode(true);
    setNodeSearchQuery("");
  }, []);

  // Leave agent mode (badge removed) — back to a blank search
  const exitNodeSearchAgentMode = useCallback(() => {
    setNodeSearchAgentMode(false);
    setNodeSearchQuery("");
  }, []);

  // Send the typed message to the AI assistant, then hand off to the conversational panel.
  const sendAgentMessageFromSearch = useCallback(
    (message: string) => {
      const text = message.trim();
      if (!text) return;
      assistant.sendMessage(text);
      setShowAssistant(true);
      closeNodeSearch();
    },
    [assistant, closeNodeSearch]
  );

  // Update the overlay query. Typing "/agent " (the command followed by a space)
  // auto-activates agent mode, turning it into a badge and keeping any trailing text.
  const handleNodeSearchQueryChange = useCallback(
    (value: string) => {
      if (!nodeSearchAgentMode && showChatInput && /^\/agent\s/i.test(value)) {
        setNodeSearchAgentMode(true);
        setNodeSearchQuery(value.replace(/^\/agent\s+/i, ""));
        return;
      }
      setNodeSearchQuery(value);
    },
    [nodeSearchAgentMode, showChatInput]
  );

  // Shortcuts: ⌘K/Ctrl+K (or "/") opens the command palette; ⌘I/Ctrl+I toggles the
  // Available Nodes panel; Esc closes the palette.
  useEffect(() => {
    const handleSearchKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      const isTyping = isEditableEventTarget(target);

      if ((e.metaKey || e.ctrlKey) && (e.key === "k" || e.key === "K")) {
        e.preventDefault();
        setNodeSearchAgentMode(false);
        setNodeSearchQuery("");
        setNodeSearchOpen(true);
      } else if ((e.metaKey || e.ctrlKey) && (e.key === "i" || e.key === "I")) {
        e.preventDefault();
        const willOpen = !showNodePanel;
        setShowNodePanel(willOpen);
        // Opening the Available Nodes panel closes the workflows panel.
        if (willOpen) setShowWorkflowPanel(false);
      } else if (e.key === "/" && !isTyping && !nodeSearchOpen) {
        e.preventDefault();
        setNodeSearchAgentMode(false);
        setNodeSearchQuery("/"); // open straight into the command palette
        setNodeSearchOpen(true);
      } else if (e.key === "Escape" && nodeSearchOpen) {
        e.preventDefault();
        closeNodeSearch();
      }
    };
    window.addEventListener("keydown", handleSearchKey);
    return () => window.removeEventListener("keydown", handleSearchKey);
  }, [nodeSearchOpen, closeNodeSearch, showNodePanel]);

  // Shortcut: ⌘M/Ctrl+M auto-arranges (cleans up) the node layout on the canvas.
  useEffect(() => {
    const handleArrangeKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && (e.key === "m" || e.key === "M")) {
        if (isEditableEventTarget(e.target as HTMLElement)) return;
        e.preventDefault();
        handleAutoArrange();
      }
    };
    window.addEventListener("keydown", handleArrangeKey);
    return () => window.removeEventListener("keydown", handleArrangeKey);
  }, [handleAutoArrange]);

  // Close search on any canvas click (pane or node)
  const handleCanvasClickClose = useCallback(() => {
    if (nodeSearchOpen) closeNodeSearch();
  }, [nodeSearchOpen, closeNodeSearch]);

  // Single memoized "current workflow" (metadata + live nodes/edges) shared by the
  // panels, instead of building a fresh object inline for each of them every render.
  const currentWorkflow = useMemo(
    () => ({ ...workflow, nodes, edges }),
    [workflow, nodes, edges]
  );

  // Evaluations tab is available only with eval access and once the workflow is
  // saved (so there's a workflow_id to scope its evaluations to).
  const evaluationsDisabledReason = !canEvaluate
    ? "Requires evaluation access"
    : !agent?.workflow_id
      ? "Save the workflow to add evaluations"
      : null;

  const deletionCopy = buildDeleteConfirmation(pendingDeletion?.nodes ?? []);

  return (
    <WorkflowProvider workflow={workflow} setWorkflow={setWorkflow}>
      <WorkflowExecutionProvider>
        <NodeActionsContext.Provider value={nodeActionsValue}>
        <div className="flex h-full w-full">
        <div className="flex h-full min-w-0 flex-1 flex-col">
          <div className="flex-1 relative">
            <CanvasContextMenu
              onAddNode={handleAddNodeFromContextMenu}
              onUndo={undo}
              onRedo={redo}
              canUndo={canUndo}
              canRedo={canRedo}
              clickPosition={contextMenuPosition}
              onGroupSelection={groupSelection}
              canGroupSelection={selectedNodes.some((n) => !isGroupNode(n))}
              onExplainSelection={() => assistSelection("explain_group")}
              onOptimizeSelection={() => assistSelection("optimize")}
              onUngroupSelection={ungroupSelection}
              canUngroupSelection={selectedNodes.some(
                (n) => isGroupNode(n) || !!getParentId(n)
              )}
            >
              <div
                ref={canvasRef}
                onContextMenu={handleCanvasContextMenu}
                className="h-full w-full"
              >
                <ReactFlow
                  className={lowDetail ? "rf-low-detail" : undefined}
                  nodes={displayNodes}
                  edges={displayEdges}
                  onNodesChange={onNodesChange}
                  onEdgesChange={onEdgesChange}
                  deleteKeyCode={null}
                  onConnect={onConnect}
                  minZoom={0.1}
                  nodeTypes={nodeTypes}
                  edgeTypes={edgeTypes}
                  onInit={setReactFlowInstance}
                  fitView
                  onSelectionChange={onSelectionChange}
                  onDragOver={onDragOver}
                  onDrop={onDrop}
                  onPaneClick={handleCanvasClickClose}
                  onNodeClick={handleCanvasClickClose}
                  onNodeDoubleClick={onNodeDoubleClick}
                  onReconnect={onReconnect}
                  onReconnectStart={onReconnectStart}
                  onReconnectEnd={onReconnectEnd}
                  onMove={handleCanvasMove}
                  onNodeDrag={handleNodeDrag}
                  onNodeDragStop={handleNodeDragStop}
                  onSelectionDrag={revealMinimap}
                  onSelectionDragStop={handleSelectionDragStop}
                  nodesDraggable={nodesDraggable}
                  nodesConnectable={nodesConnectable}
                  elementsSelectable={elementsSelectable}
                  proOptions={PRO_OPTIONS}
                  onlyRenderVisibleElements={!assistantTransitioning}
                >
                  <LowDetailWatcher onChange={setLowDetail} />
                  <Background />
                  <WorkflowMiniMap visible={minimapVisible} />
                  <CustomControls
                    nodesDraggable={nodesDraggable}
                    nodesConnectable={nodesConnectable}
                    elementsSelectable={elementsSelectable}
                    onNodesDraggableChange={setNodesDraggable}
                    onNodesConnectableChange={setNodesConnectable}
                    onElementsSelectableChange={setElementsSelectable}
                    onAutoArrange={handleAutoArrange}
                  />
                  <Panel position="top-center" className="mt-4">
                    <AgentTopPanel data={agent} onUpdated={handleAgentUpdated} />
                  </Panel>
                </ReactFlow>
              </div>
            </CanvasContextMenu>

            <WorkflowLoadingOverlay visible={isLoadingWorkflow} />

            {/* Top-left view switcher: graph editor vs. executions/test page.
                The sidebar's floating toggle button sits at the top-left corner
                when collapsed (far left, ~44px) and at the sidebar's right edge
                when expanded (overlapping the canvas edge), so keep a consistent
                gap after it in both states. */}
            <div
              className={`absolute top-2 z-30 transition-[left] duration-200 ${
                sidebarState === "collapsed" ? "left-16" : "left-8"
              }`}
            >
              <Tabs value={activeTab} onValueChange={handleTabChange}>
                {/* h-11 (44px) + glassy background matches the Save/Test pill and the
                    workflow-details card so all three top controls read as one family. */}
                <TabsList className="h-11 rounded-full bg-background/80 shadow-sm backdrop-blur-sm">
                  <TabsTrigger value="workflow" className="gap-1.5 px-3 text-xs">
                    <WorkflowIcon className="h-3.5 w-3.5" />
                    Workflow
                  </TabsTrigger>
                  <TabsTrigger value="executions" className="gap-1.5 px-3 text-xs">
                    <Play className="h-3.5 w-3.5" />
                    Executions
                  </TabsTrigger>
                  {/* Evaluations tab. Disabled (with a reason tooltip) until the
                      user has eval access and the workflow is saved; a disabled
                      trigger has pointer-events-none, so hover falls through to the
                      group wrapper and the CSS tooltip shows. */}
                  {evaluationsDisabledReason ? (
                    <span className="group relative inline-flex cursor-not-allowed">
                      <TabsTrigger
                        value="evaluations"
                        disabled
                        className="gap-1.5 px-3 text-xs"
                      >
                        <ClipboardCheck className="h-3.5 w-3.5" />
                        Evaluations
                        <span className="ml-0.5 rounded bg-emerald-50 px-1 py-0.5 text-[9px] font-semibold uppercase leading-none text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-400">
                          New
                        </span>
                      </TabsTrigger>
                      <span
                        role="tooltip"
                        className="pointer-events-none absolute left-1/2 top-full z-40 mt-2 -translate-x-1/2 whitespace-nowrap rounded bg-gray-800 px-2 py-1 text-xs text-white opacity-0 shadow-lg transition-opacity group-hover:opacity-100"
                      >
                        {evaluationsDisabledReason}
                      </span>
                    </span>
                  ) : (
                    <TabsTrigger value="evaluations" className="gap-1.5 px-3 text-xs">
                      <ClipboardCheck className="h-3.5 w-3.5" />
                      Evaluations
                      <span className="ml-0.5 rounded bg-emerald-50 px-1 py-0.5 text-[9px] font-semibold uppercase leading-none text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-400">
                        New
                      </span>
                    </TabsTrigger>
                  )}
                </TabsList>
              </Tabs>
            </div>

            {/* Unified top-right controls (prevents overlap between ReactFlow Panel + NodePanel buttons).
                Kept mounted (hidden on the Executions tab) so BottomPanel's unsaved-changes
                navigation guard and live execution mirroring stay active. */}
            <div
              className={`fixed top-2 z-20 flex flex-row flex-wrap items-start justify-end gap-2 max-w-[calc(100vw-1rem)] ${
                isResizingAssistant ? "" : "transition-[right] duration-300"
              } ${activeTab !== "workflow" ? "hidden" : ""}`}
              style={{
                right: (() => {
                  const base = `${assistantOffset}px`;
                  if (showNodePanel && showWorkflowPanel) {
                    return `calc(${base} + ${NODE_PANEL_DEFAULT_WIDTH_PX}px + 20rem + 1rem)`;
                  } else if (showNodePanel) {
                    return `calc(${base} + ${NODE_PANEL_DEFAULT_WIDTH_PX}px + 1rem)`;
                  } else if (showWorkflowPanel) {
                    return `calc(${base} + 20rem + 1rem)`;
                  } else {
                    return `calc(${base} + 0.5rem)`;
                  }
                })(),
              }}
            >
              {assistantEnabled && (
                <Button
                  onClick={() => setShowAssistant((open) => !open)}
                  variant="ghost"
                  title={showAssistant ? "Close GenAgent" : "Open GenAgent"}
                  aria-pressed={showAssistant}
                  // Same glassy pill as Save / Test beside it, with a hairline border; while the
                  // panel is open the pill takes a quiet brand tint instead of a ring.
                  className={`h-11 gap-2 rounded-full border px-3.5 shadow-sm backdrop-blur-sm transition-colors ${
                    showAssistant
                      ? "border-[hsl(var(--brand-600))]/30 bg-[hsl(var(--brand-600))]/10 hover:bg-[hsl(var(--brand-600))]/15"
                      : "border-border/70 bg-background/80 hover:bg-background"
                  }`}
                >
                  <GenAssistMark className="h-5 w-5 text-zinc-700 dark:text-white" />
                  <span className="text-sm font-semibold tracking-tight text-foreground">GenAgent</span>
                  <NavBadge label="BETA" tone="beta" />
                </Button>
              )}

              <BottomPanel
                workflow={currentWorkflow}
                hasUnsavedChanges={hasUnsavedChanges}
                onWorkflowLoaded={(workflow) => {
                  handleWorkflowLoaded(workflow, true);
                  handleClearTestHistory();
                }}
                onTestWorkflow={handleTestGraph}
                onSaveWorkflow={handleSaveWorkflow}
                onExecutionStateChange={setExecutionState}
              />

              <div className="flex flex-col gap-2">
                <Button
                  onClick={toggleNodePanel}
                  size="icon"
                  variant="ghost"
                  className="rounded-full h-10 w-10 shadow-md bg-card hover:bg-muted border border-border"
                >
                  {showNodePanel ? <X className="h-4 w-4" /> : <Plus className="h-4 w-4" />}
                  <span className="sr-only">
                    {showNodePanel ? "Close Node Panel" : "Open Node Panel"}
                  </span>
                </Button>

                <Button
                  onClick={toggleWorkflowPanel}
                  size="icon"
                  variant="ghost"
                  className="rounded-full h-10 w-10 shadow-md bg-card hover:bg-muted border border-border"
                >
                  {showWorkflowPanel ? (
                    <X className="h-4 w-4" />
                  ) : (
                    <History className="h-4 w-4" />
                  )}
                  <span className="sr-only">
                    {showWorkflowPanel
                      ? "Close Saved Versions"
                      : "Open Saved Versions"}
                  </span>
                </Button>

              </div>
            </div>

            <NodePanel
              isOpen={showNodePanel}
              onClose={toggleNodePanel}
              onAddNode={handlePanelAddNode}
              replaceMode={!!replaceTargetId}
              replaceNodeName={
                replaceTargetId
                  ? (nodes.find((n) => n.id === replaceTargetId)?.data?.name as
                      | string
                      | undefined)
                  : undefined
              }
              onCancelReplace={() => setReplaceTargetId(null)}
              rightOffset={assistantOffset}
            />

            <WorkflowsSavedPanel
              isOpen={showWorkflowPanel}
              onClose={toggleWorkflowPanel}
              rightOffset={assistantOffset}
              agentId={agentId}
              activeWorkflowId={agent?.workflow_id}
              currentWorkflow={currentWorkflow}
              onWorkflowSelect={handleWorkflowLoaded}
              onActiveWorkflowChange={handleActiveWorkflowChange}
              refreshKey={refreshKey}
              hasUnsavedChanges={hasUnsavedChanges}
              onSaveWorkflow={handleSaveWorkflow}
            />

            {/* Executions page — overlays the canvas (which stays mounted
                underneath so the graph/viewport is preserved). */}
            {activeTab === "executions" && (
              <div className="absolute inset-0 z-20 flex flex-col bg-background">
                {/* Title on the same row as the floating tabs (which sit at the
                    left); the columns start immediately below with no extra gap. */}
                <div className="flex h-14 shrink-0 items-center justify-center px-3">
                  <h2 className="text-base font-semibold leading-none tracking-tight">
                    Test Workflow: Current Graph
                  </h2>
                </div>
                <div className="min-h-0 flex-1 px-3 pb-3">
                  <WorkflowTestPanel
                    active
                    workflow={currentTestConfig}
                    history={testHistory}
                    onAddTestRun={handleAddTestRun}
                    onClearHistory={handleClearTestHistory}
                    onUpdateWorkflowTestInputs={handleUpdateWorkflowTestInputs}
                    onFixRun={fixTestRun}
                    runRequest={suggestedRun}
                    onRunRequestHandled={clearSuggestedRun}
                  />
                </div>
              </div>
            )}

            {/* Evaluations page — overlays the canvas (kept mounted underneath).
                The tab handles its own list/detail navigation in-place. */}
            {activeTab === "evaluations" && (
              <div className="absolute inset-0 z-20 bg-background">
                <WorkflowEvaluationsTab
                  workflowId={agent?.workflow_id}
                  // Only a saved version of this agent can be run, not an uploaded file.
                  openWorkflowId={workflow?.id && workflow.agent_id === agent?.id ? workflow.id : undefined}
                />
              </div>
            )}

            {activeTab === "workflow" &&
              (showSetupWizard ? (
                <SetupWizardPanel
                  nodes={nodes}
                  onNodeFocus={handleNodeFocus}
                  onClose={() => setShowSetupWizard(false)}
                  onTest={() => handleTestGraph({ ...workflow, nodes, edges } as Workflow)}
                />
              ) : wizardWasShown ? (
                <SetupWizardReopenButton onClick={() => setShowSetupWizard(true)} />
              ) : null)}

            {nodeSearchOpen && (
              <WorkflowCommandPalette
                mode={nodeSearchModeType}
                query={nodeSearchQuery}
                onQueryChange={handleNodeSearchQueryChange}
                onClose={closeNodeSearch}
                onSubmit={focusSearchMatches}
                matchCount={nodeSearchMatchCount}
                existingResults={nodeSearchExistingResults}
                addResults={nodeSearchAddResults}
                onFocusNode={focusNodeFromSearch}
                onAddNode={addNodeFromSearch}
                showAgentCommand={showAgentCommand}
                onSelectAgent={enterNodeSearchAgentMode}
                onExitAgent={exitNodeSearchAgentMode}
                onSendAgentMessage={sendAgentMessageFromSearch}
              />
            )}

            <RenameNodeDialog
              isOpen={groupRenameTarget !== null}
              onClose={() => setGroupRenameTarget(null)}
              currentName={
                (nodes.find((n) => n.id === groupRenameTarget?.id)?.data?.name as
                  | string
                  | undefined) ?? DEFAULT_GROUP_NAME
              }
              onRename={(name) => {
                if (groupRenameTarget) applyGroupName(groupRenameTarget.id, name);
              }}
              title={groupRenameTarget?.isNew ? "Name group" : "Rename group"}
              label="Group Name"
              placeholder="e.g. Payment Processing"
            />

            <DeleteGroupDialog
              isOpen={pendingGroupDeletion !== null}
              onOpenChange={(open) => {
                if (!open) setPendingGroupDeletion(null);
              }}
              groupCount={pendingGroupDeletion?.groupIds.length ?? 0}
              memberCount={pendingGroupDeletion?.memberIds.length ?? 0}
              otherCount={pendingGroupDeletion?.otherNodeIds.length ?? 0}
              edgeCount={pendingGroupDeletion?.edgeIds.length ?? 0}
              onDeleteGroupOnly={() => confirmGroupDeletion("group-only")}
              onDeleteWithContents={() => confirmGroupDeletion("with-contents")}
            />

            <ConfirmDialog
              isOpen={pendingDeletion !== null}
              onOpenChange={(open) => {
                if (!open) setPendingDeletion(null);
              }}
              onConfirm={confirmPendingDeletion}
              isInProgress={false}
              itemName={deletionCopy.itemName}
              description={deletionCopy.description}
            />
          </div>
        </div>
        {assistantEnabled && (
          <AssistantPanel
            isOpen={showAssistant}
            width={assistantWidth}
            onWidthChange={setAssistantWidth}
            onResizingChange={setIsResizingAssistant}
            onClose={() => setShowAssistant(false)}
            messages={assistant.messages}
            isThinking={assistant.isThinking}
            liveTurn={assistant.liveTurn}
            onSendMessage={assistant.sendMessage}
            onCommand={handleAssistantCommand}
            mentionables={mentionables}
            pendingChange={assistant.pendingChange}
            onKeepChanges={assistant.keepChanges}
            onUndoChanges={assistant.undoChanges}
            onApplyProposal={assistant.applyProposal}
            onRunSuggestedTest={runSuggestedTest}
            onFocusNode={focusNodeOnCanvas}
            onAnswerQuestion={assistant.answerQuestion}
            onReactToMessage={assistant.reactToMessage}
            simulateActions={assistant.simulateActions}
            onSimulateActionsChange={assistant.setSimulateActions}
            selectedNodeId={selectedNodes.length === 1 ? selectedNodes[0].id : null}
            onUndoTurn={assistant.undoTurn}
            onNewChat={assistant.clearHistory}
            getConversationId={assistant.getConversationId}
          />
        )}
        </div>
        </NodeActionsContext.Provider>
      </WorkflowExecutionProvider>
    </WorkflowProvider>
  );
};

export default GraphFlowContent;

// GraphFlowContent already wraps its subtree in a WorkflowExecutionProvider,
// and all consumers (nodes, panels, dialogs) live inside that subtree — so this
// wrapper does not add a second provider (which would be a redundant, unused instance).
const GraphFlow: React.FC = () => {
  return <GraphFlowContent />;
};

export { GraphFlow };
