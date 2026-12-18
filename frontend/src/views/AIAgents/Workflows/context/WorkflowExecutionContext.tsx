import { isEntryNodeType, WEBHOOK_TRIGGER_NODE_TYPE } from "../utils/entryNodes";
import { sampleTriggerOutput } from "../nodeTypes/triggers/webhookTriggerMapping";
import type { LoopNodeData, WebhookTriggerNodeData } from "../types/nodes";
import React, {
  createContext,
  useContext,
  useState,
  useCallback,
  useMemo,
  ReactNode,
} from "react";
import { Node, Edge } from "reactflow";
import { generateSampleOutput, NodeSchema } from "../types/schemas";
import {
  isLoopBackEdge,
  loopBody,
  loopItemSample,
  LOOP_ITERATION_SAMPLE,
  LOOP_NODE_TYPE,
  LOOP_RESULT_SAMPLE,
} from "../utils/loopGraph";
import { newerOutput } from "../utils/trainingInputFile";

// Types for workflow execution state
export interface NodeExecutionResult {
  status: "success" | "error" | "pending";
  output: Record<string, unknown>;
  timestamp: number;
  nodeType: string;
  nodeName: string;
  /** Settings of the Train Data Sources the output came from - see upstreamSourcesKey. */
  settingsKey?: string;
  /** The values typed in the Test dialog for this output - see testInputToKeep. */
  testInput?: Record<string, string>;
}

export interface WorkflowExecutionState {
  // Session data from chat input nodes
  session: Record<string, unknown>;

  // Source node outputs (predecessors)
  source: Record<string, unknown>;

  // All node outputs by node ID
  nodeOutputs: Record<string, NodeExecutionResult>;

  // Persistent stateful parameters (persists across workflow executions)
  statefulState?: Record<string, unknown>;

  // Execution metadata
  lastExecutionId?: string;
  lastExecutionTime?: number;
}

export const createEmptyExecutionState = (): WorkflowExecutionState => ({
  session: {},
  source: {},
  nodeOutputs: {},
  statefulState: {},
});

export interface WorkflowExecutionContextType {
  state: WorkflowExecutionState;

  // Current workflow structure
  nodes: Node[];
  edges: Edge[];

  // Actions
  updateNodeOutput: (
    nodeId: string,
    output: Record<string, unknown> | string,
    nodeType: string,
    nodeName: string,
    settingsKey?: string,
    testInput?: Record<string, string>
  ) => void;
  /** Record the node outputs of a whole-workflow run, replacing the previous run's. */
  recordRunOutputs: (outputs: Record<string, NodeExecutionResult>) => void;
  clearNodeOutput: (nodeId: string) => void;
  clearAllOutputs: () => void;
  setWorkflowStructure: (nodes: Node[], edges: Edge[]) => void;
  loadExecutionState: (executionState: WorkflowExecutionState) => void;

  // Getters
  getNodeOutput: (nodeId: string) => NodeExecutionResult | undefined;
  /** The newest output of a node, from a Test Node or a whole-workflow run. */
  getLatestNodeOutput: (nodeId: string) => NodeExecutionResult | undefined;
  getAvailableDataForNode: (nodeId: string) => Record<string, unknown>;
  hasNodeBeenExecuted: (nodeId: string) => boolean;
}

const WorkflowExecutionContext = createContext<
  WorkflowExecutionContextType | undefined
>(undefined);

export const useWorkflowExecution = () => {
  const context = useContext(WorkflowExecutionContext);
  if (!context) {
    throw new Error(
      "useWorkflowExecution must be used within a WorkflowExecutionProvider"
    );
  }
  return context;
};

interface WorkflowExecutionProviderProps {
  children: ReactNode;
}

export const WorkflowExecutionProvider: React.FC<
  WorkflowExecutionProviderProps
> = ({ children }) => {
  const [state, setState] = useState<WorkflowExecutionState>(createEmptyExecutionState);

  // Node outputs from the last whole-workflow run. Kept out of `state`: that is
  // saved with the workflow (so a run would mark it unsaved and store every
  // node's output), and its nodeOutputs also mark which nodes ran.
  const [runOutputs, setRunOutputs] = useState<Record<string, NodeExecutionResult>>({});

  const [nodes, setNodes] = useState<Node[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);

  const getNodeById = useCallback(
    (nodeId: string) => {
      return nodes.find((node) => node.id === nodeId);
    },
    [nodes]
  );

  const updateNodeOutput = useCallback(
    (
      nodeId: string,
      output: Record<string, unknown>,
      nodeType: string,
      nodeName: string,
      settingsKey?: string,
      testInput?: Record<string, string>
    ) => {
      setState((prevState) => {
        const newState = { ...prevState };

        newState.nodeOutputs[nodeId] = {
          status: "success",
          output: output,
          timestamp: Date.now(),
          nodeType,
          nodeName,
          ...(settingsKey !== undefined && { settingsKey }),
          ...(testInput !== undefined && { testInput }),
        };

        // Update session data for entry nodes (Chat Input / Webhook Trigger)
        if (isEntryNodeType(nodeType)) {
          newState.session = output;
          // Merge stateful parameters from persistent state
          if (newState.statefulState) {
            newState.session = { ...newState.statefulState, ...output };
          }
        }

        // Handle SetStateNode - update persistent stateful parameters
        if (nodeType === "setStateNode") {
          const node = nodes.find((n) => n.id === nodeId);
          if (node) {
            const nodeData = node.data as any;
            const updatedState: Record<string, unknown> = {
              ...(newState.statefulState || {}),
            };

            // Handle new array format (states)
            if (nodeData.states && Array.isArray(nodeData.states)) {
              nodeData.states.forEach((stateEntry: { key: string; value: string }) => {
                if (stateEntry.key) {
                  // The output should contain the resolved value for each state key
                  const stateValue =
                    output[stateEntry.key] !== undefined
                      ? output[stateEntry.key]
                      : output[`${stateEntry.key}_value`] !== undefined
                        ? output[`${stateEntry.key}_value`]
                        : output.value !== undefined
                          ? output.value
                          : stateEntry.value; // Fallback to the configured value
                  
                  if (stateValue !== undefined) {
                    updatedState[stateEntry.key] = stateValue;
                  }
                }
              });
            }
            // Legacy support for single stateKey/stateValue
            else if (nodeData.stateKey) {
              const stateKey = nodeData.stateKey;
              const stateValue =
                output[stateKey] !== undefined
                  ? output[stateKey]
                  : output.value !== undefined
                    ? output.value
                    : Object.values(output)[0];

              if (stateValue !== undefined) {
                updatedState[stateKey] = stateValue;
              }
            }

            if (Object.keys(updatedState).length > 0) {
              newState.statefulState = updatedState;
            }
          }
        }

        // Update source data for all nodes
        newState.source = output;
        return newState;
      });
    },
    [nodes]
  );

  const recordRunOutputs = useCallback(
    (outputs: Record<string, NodeExecutionResult>) => {
      setRunOutputs(outputs);
    },
    []
  );

  const clearNodeOutput = useCallback((nodeId: string) => {
    setRunOutputs((prev) => {
      if (!prev[nodeId]) return prev;
      const { [nodeId]: _removed, ...rest } = prev;
      return rest;
    });
    setState((prevState) => {
      const newState = { ...prevState };
      delete newState.nodeOutputs[nodeId];

      // Rebuild session and source from remaining outputs
      const remainingOutputs = Object.values(newState.nodeOutputs);

      // Rebuild session (only from chat input nodes)
      newState.session = {};
      // Start with stateful state if available
      if (newState.statefulState) {
        newState.session = { ...newState.statefulState };
      }
      remainingOutputs.forEach((result) => {
        if (isEntryNodeType(result.nodeType)) {
          newState.session = { ...newState.session, ...result.output };
        }
      });

      // Rebuild source (from all remaining outputs)
      newState.source = {};
      remainingOutputs.forEach((result) => {
        newState.source = { ...newState.source, ...result.output };
      });

      return newState;
    });
  }, []);

  const clearAllOutputs = useCallback(() => {
    setRunOutputs({});
    setState((prevState) => ({
      session: {},
      source: {},
      nodeOutputs: {},
      // Preserve stateful state across clears
      statefulState: prevState.statefulState || {},
    }));
  }, []);

  const setWorkflowStructure = useCallback(
    (newNodes: Node[], newEdges: Edge[]) => {
      setNodes(newNodes);
      setEdges(newEdges);
    },
    []
  );

  const loadExecutionState = useCallback(
    // Run outputs are kept: a Test Node's state change comes back through
    // here (GraphFlow -> BottomPanel), and must not drop the last run's outputs.
    (executionState: WorkflowExecutionState) => {
      setState(executionState);
    },
    []
  );

  const getNodeOutput = useCallback(
    (nodeId: string) => {
      return state.nodeOutputs[nodeId];
    },
    [state.nodeOutputs]
  );

  const getLatestNodeOutput = useCallback(
    (nodeId: string) =>
      newerOutput(state.nodeOutputs[nodeId], runOutputs[nodeId]),
    [state.nodeOutputs, runOutputs]
  );

  const hasNodeBeenExecuted = useCallback(
    (nodeId: string) => {
      if (Object.keys(state.nodeOutputs).length === 0) {
        return true;
      }
      return !!state.nodeOutputs[nodeId];
    },
    [state.nodeOutputs]
  );

  // Helper to get output data for a node - either from execution or from schema
  const getNodeOutputData = useCallback(
    (nodeId: string): Record<string, unknown> | null => {
      // First check if we have execution data
      const executionOutput = state.nodeOutputs[nodeId];
      if (executionOutput && executionOutput.output) {
        return executionOutput.output;
      }

      // Fall back to generating sample data from node schema
      const node = getNodeById(nodeId);
      if (!node) return null;

      // For chatInputNode, use its inputSchema
      if (node.type === "chatInputNode" && node.data?.inputSchema) {
        return generateSampleOutput(node.data.inputSchema as NodeSchema);
      }
      // For a Webhook Trigger, map its sample payload the way a test run would
      if (node.type === WEBHOOK_TRIGGER_NODE_TYPE) {
        return sampleTriggerOutput(node.data as WebhookTriggerNodeData);
      }

      // For other nodes, try to use outputSchema if available
      if (node.data?.outputSchema) {
        return generateSampleOutput(node.data.outputSchema as NodeSchema);
      }

      return null;
    },
    [state.nodeOutputs, getNodeById]
  );

  const getAvailableDataForNode = useCallback(
    (nodeId: string) => {
      // Find all predecessor nodes (nodes that come before this node in the workflow)
      const findPredecessors = (targetNodeId: string): string[] => {
        const predecessors = new Set<string>();
        const visited = new Set<string>();

        const dfs = (nodeId: string) => {
          if (visited.has(nodeId)) return;
          visited.add(nodeId);

          // Find edges where this node is the target
          edges.forEach((edge) => {
            if (edge.target === nodeId) {
              predecessors.add(edge.source);
              dfs(edge.source);
            }
          });
        };

        dfs(targetNodeId);
        return Array.from(predecessors);
      };

      const predecessorIds = findPredecessors(nodeId).filter(
        (id) => id !== nodeId
      );
      const node = getNodeById(nodeId);

      // Session values come from execution when present, else from the chat input schema
      const resolveSessionData = () => {
        if (Object.keys(state.session).length > 0) {
          return state.session;
        }
        const chatInputNode = nodes.find((n) => n.type === "chatInputNode");
        if (chatInputNode?.data?.inputSchema) {
          return (
            generateSampleOutput(chatInputNode.data.inputSchema as NodeSchema) ||
            {}
          );
        }
        const triggerNode = nodes.find((n) => n.type === WEBHOOK_TRIGGER_NODE_TYPE);
        if (triggerNode) {
          return sampleTriggerOutput(triggerNode.data as WebhookTriggerNodeData);
        }
        return state.session;
      };

      if (node?.type === "subAgentNode") {
        return {
          session: {
            ...resolveSessionData(),
            message: "The task delegated by the parent agent",
          },
        };
      }

      if (
        predecessorIds.length === 0 &&
        node &&
        isEntryNodeType(node.type)
      ) {
        // Return session data or generate from schema
        if (Object.keys(state.session).length > 0) {
          return state.session;
        }
        if (node.data?.inputSchema) {
          return generateSampleOutput(node.data.inputSchema as NodeSchema);
        }
        if (node.type === WEBHOOK_TRIGGER_NODE_TYPE) {
          return sampleTriggerOutput(node.data as WebhookTriggerNodeData);
        }
        return state.session;
      }

      // Build available data object
      if (predecessorIds.length === 0) {
        return null;
      }

      // Find only direct predecessors (immediate sources)
      const currentNode = getNodeById(nodeId);
      const directPredecessors = edges
        // A loop body's back-edge is not the Loop's input: {{source}} is its upstream node.
        .filter((edge) => edge.target === nodeId && !isLoopBackEdge(edge))
        .map((edge) => edge.source)
        .filter((predecessorId) => {
          if (currentNode?.type === "agentNode") {
            const predecessorNode = getNodeById(predecessorId);
            return (
              predecessorNode?.type !== "toolBuilderNode" &&
              predecessorNode?.type !== "subAgentNode"
            );
          }
          return true;
        });

      // Helper function to filter out keys containing "session.direct_input"
      const filterOutput = (output: unknown): unknown => {
        if (!output || typeof output !== "object" || Array.isArray(output)) return output;
        const filtered: Record<string, unknown> = {};
        Object.entries(output as Record<string, unknown>).forEach(([key, value]) => {
          if (!key.includes("session.direct_input")) {
            filtered[key] = value;
          }
        });
        return filtered;
      };

      // A Loop publishes the current pass to its body and the collected results on Done, so
      // what a node can read from it depends on which side of the loop the node sits.
      const outputFor = (predecessorId: string): unknown => {
        if (getNodeById(predecessorId)?.type !== LOOP_NODE_TYPE) {
          return getNodeOutputData(predecessorId);
        }
        if (loopBody(predecessorId, edges).has(nodeId)) {
          // Show the real shape of an item when the Loop's list is known at design time.
          const loopData = getNodeById(predecessorId)?.data as LoopNodeData | undefined;
          const upstream = edges
            .filter((edge) => edge.target === predecessorId && !isLoopBackEdge(edge))
            .map((edge) => edge.source);
          const item = loopItemSample(
            loopData?.items,
            {
              session: resolveSessionData(),
              source: upstream.length === 1 ? getNodeOutputData(upstream[0]) : undefined,
              node_outputs: Object.fromEntries(
                nodes.map((n) => [n.id, getNodeOutputData(n.id)])
              ),
            },
            loopData?.batchSize
          );
          return item === undefined ? LOOP_ITERATION_SAMPLE : { ...LOOP_ITERATION_SAMPLE, item };
        }
        return getNodeOutputData(predecessorId) ?? LOOP_RESULT_SAMPLE;
      };

      // Build node outputs object with all predecessor outputs
      const nodeOutputs = {};
      predecessorIds.forEach((predecessorId) => {
        const output = outputFor(predecessorId);
        if (output) {
          nodeOutputs[predecessorId] = filterOutput(output);
        }
      });

      // Build source object with only direct predecessors
      let source = {};
      if (directPredecessors.length === 1) {
        const output = outputFor(directPredecessors[0]);
        if (output) {
          source = filterOutput(output);
        }
      } else {
        directPredecessors.forEach((predecessorId) => {
          const output = outputFor(predecessorId);
          if (output) {
            source[predecessorId] = filterOutput(output);
          }
        });
      }

      const availableData: Record<string, unknown> = {
        session: resolveSessionData(),
        source: source,
        node_outputs: nodeOutputs,
      };

      return availableData;
    },
    [state.session, state.nodeOutputs, edges, getNodeById, getNodeOutputData, nodes]
  );

  // Memoized so the provider hands out a stable reference. Without this, every
  // re-render (e.g. dragging a node on the canvas) creates a new value object,
  // which re-renders every context consumer — including all nodes — and defeats
  // the React.memo on node components.
  const value: WorkflowExecutionContextType = useMemo(
    () => ({
      state,
      nodes,
      edges,
      updateNodeOutput,
      recordRunOutputs,
      clearNodeOutput,
      clearAllOutputs,
      setWorkflowStructure,
      loadExecutionState,
      getNodeOutput,
      getLatestNodeOutput,
      hasNodeBeenExecuted,
      getAvailableDataForNode,
    }),
    [
      state,
      nodes,
      edges,
      updateNodeOutput,
      recordRunOutputs,
      clearNodeOutput,
      clearAllOutputs,
      setWorkflowStructure,
      loadExecutionState,
      getNodeOutput,
      getLatestNodeOutput,
      hasNodeBeenExecuted,
      getAvailableDataForNode,
    ]
  );

  return (
    <WorkflowExecutionContext.Provider value={value}>
      {children}
    </WorkflowExecutionContext.Provider>
  );
};
