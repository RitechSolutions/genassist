import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactFlow, {
  Background,
  Controls,
  Edge,
  Dimensions,
  Node,
  NodeChange,
  NodeDimensionChange,
  NodeMouseHandler,
  ReactFlowInstance,
  ReactFlowProvider,
} from "reactflow";
import "reactflow/dist/style.css";
import { Workflow, WorkflowNodeStyle } from "@/interfaces/workflow.interface";
import { getEdgeTypes } from "@/views/AIAgents/Workflows/edgeTypes";
import { getNodeTypes, registerAllNodeTypes } from "@/views/AIAgents/Workflows/nodeTypes";
import { ReadOnlyCanvasContext } from "@/views/AIAgents/Workflows/context/ReadOnlyCanvasContext";
import { WorkflowProvider } from "@/views/AIAgents/Workflows/context/WorkflowContext";
import { WorkflowExecutionProvider } from "@/views/AIAgents/Workflows/context/WorkflowExecutionContext";
import { canvasPositions } from "../templateDetail";
import { withBlockFallback } from "./BlockFallback";

// The page can open before the builder, which registers the blocks too.
registerAllNodeTypes();

const NODE_TYPES = withBlockFallback(getNodeTypes());
const EDGE_TYPES = getEdgeTypes();
const PRO_OPTIONS = { hideAttribution: true };
const FIT_VIEW_OPTIONS = { padding: 0.15, maxZoom: 1 };
// Below the builder's 0.1, so a large workflow still fits whole.
const MIN_ZOOM = 0.02;
const keepWorkflow = () => undefined;

export interface FocusRequest {
  nodeId: string;
  // Changes on every request, so asking for the same block again still moves the view.
  at: number;
}

interface TemplateCanvasProps {
  nodes: Node[];
  edges: Edge[];
  nodeStyle: WorkflowNodeStyle;
  selectedId: string | null;
  focus: FocusRequest | null;
  onSelect: (nodeId: string | null) => void;
}

// The builder's own blocks where the builder left them, with nothing that edits or runs them.
export function TemplateCanvas({ nodes, edges, nodeStyle, selectedId, focus, onSelect }: TemplateCanvasProps) {
  const instance = useRef<ReactFlowInstance | null>(null);

  const positions = useMemo(() => canvasPositions(nodes, edges), [nodes, edges]);

  // Sizes as drawn here, not as saved: without their editing controls, blocks can be shorter than in the builder.
  const [sizes, setSizes] = useState<Record<string, Dimensions>>({});

  // Blocks take their style from the workflow. Block settings dialogs read it too, though none can open here.
  const workflow = useMemo<Workflow>(
    () => ({ name: "", version: "", nodes, edges, settings: { nodeStyle } }),
    [nodes, edges, nodeStyle]
  );

  const displayNodes = useMemo<Node[]>(
    () =>
      nodes.map((node) => ({
        ...node,
        ...sizes[node.id],
        position: positions[node.id] ?? { x: 0, y: 0 },
        selected: node.id === selectedId,
        draggable: false,
        connectable: false,
        selectable: true,
      })),
    [nodes, positions, selectedId, sizes]
  );

  const displayEdges = useMemo<Edge[]>(
    () => edges.map((edge) => ({ ...edge, animated: false, selectable: false, focusable: false })),
    [edges]
  );

  const handleNodeClick = useCallback<NodeMouseHandler>((_event, node) => onSelect(node.id), [onSelect]);

  // Keeps measured sizes so centering on a block is exact. A block picked with the keyboard arrives as a selection change.
  const handleNodesChange = useCallback(
    (changes: NodeChange[]) => {
      const measured = changes.filter(
        (change): change is NodeDimensionChange & { dimensions: Dimensions } =>
          change.type === "dimensions" && !!change.dimensions
      );
      if (measured.length > 0) {
        setSizes((old) => ({
          ...old,
          ...Object.fromEntries(measured.map((change) => [change.id, change.dimensions])),
        }));
      }
      const picked = changes.find((change) => change.type === "select" && change.selected);
      if (picked && picked.type === "select") onSelect(picked.id);
    },
    [onSelect]
  );

  useEffect(() => {
    const flow = instance.current;
    const node = focus && flow ? flow.getNode(focus.nodeId) : undefined;
    if (!flow || !node) return;
    const { x, y } = node.positionAbsolute ?? node.position;
    flow.setCenter(x + (node.width ?? 0) / 2, y + (node.height ?? 0) / 2, {
      zoom: Math.max(flow.getZoom(), 0.8),
      duration: 400,
    });
  }, [focus]);

  if (nodes.length === 0) {
    return (
      <div className="flex h-full items-center justify-center p-4 text-center text-sm text-muted-foreground">
        This template has no blocks.
      </div>
    );
  }

  return (
    <WorkflowProvider workflow={workflow} setWorkflow={keepWorkflow}>
      <WorkflowExecutionProvider>
        <ReadOnlyCanvasContext.Provider value={true}>
          <ReactFlowProvider>
            <ReactFlow
              nodes={displayNodes}
              edges={displayEdges}
              nodeTypes={NODE_TYPES}
              edgeTypes={EDGE_TYPES}
              onInit={(flow) => {
                instance.current = flow;
              }}
              onNodeClick={handleNodeClick}
              onNodesChange={handleNodesChange}
              onPaneClick={() => onSelect(null)}
              nodesDraggable={false}
              nodesConnectable={false}
              edgesUpdatable={false}
              edgesFocusable={false}
              elementsSelectable
              deleteKeyCode={null}
              selectionKeyCode={null}
              multiSelectionKeyCode={null}
              minZoom={MIN_ZOOM}
              fitView
              fitViewOptions={FIT_VIEW_OPTIONS}
              proOptions={PRO_OPTIONS}
            >
              <Background />
              <Controls showInteractive={false} />
            </ReactFlow>
          </ReactFlowProvider>
        </ReadOnlyCanvasContext.Provider>
      </WorkflowExecutionProvider>
    </WorkflowProvider>
  );
}
