import { Component, ComponentType, ReactNode } from "react";
import { Handle, Position, type NodeProps, type NodeTypes } from "reactflow";
import { AlertTriangle } from "lucide-react";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";

const POSITIONS: Record<string, Position> = {
  left: Position.Left,
  right: Position.Right,
  top: Position.Top,
  bottom: Position.Bottom,
};

export interface FallbackHandle {
  id?: string;
  type: "source" | "target";
  position: Position;
}

type StoredHandler = { id: string; type: "source" | "target"; position?: string };

const usableHandlers = (handlers: unknown): StoredHandler[] => {
  if (!Array.isArray(handlers)) return [];
  const seen = new Set<string>();
  return handlers.filter((h): h is StoredHandler => {
    if (!h || typeof h.id !== "string" || (h.type !== "source" && h.type !== "target")) return false;
    const key = `${h.type}:${h.id}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
};

// The block's own connection points (else its type's defaults), so its edges still show
export const fallbackHandles = (data: unknown, typeHandlers?: unknown): FallbackHandle[] => {
  const own = usableHandlers((data as { handlers?: unknown } | null | undefined)?.handlers);
  const valid = own.length ? own : usableHandlers(typeHandlers);
  if (!valid.length) {
    return [
      { type: "target", position: Position.Left },
      { type: "source", position: Position.Right },
    ];
  }
  return valid.map((h) => ({
    id: h.id,
    type: h.type,
    position: POSITIONS[h.position ?? ""] ?? (h.type === "target" ? Position.Left : Position.Right),
  }));
};

interface BoundaryProps {
  name: string;
  data: unknown;
  typeHandlers?: unknown;
  children: ReactNode;
}

interface BoundaryState {
  failed: boolean;
  data: unknown;
}

export class BlockBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { failed: false, data: this.props.data };

  static getDerivedStateFromError(): Partial<BoundaryState> {
    return { failed: true };
  }

  // Other data (another template's block with the same id) gets a fresh try
  static getDerivedStateFromProps(props: BoundaryProps, state: BoundaryState): Partial<BoundaryState> | null {
    return props.data !== state.data ? { failed: false, data: props.data } : null;
  }

  componentDidCatch(error: unknown) {
    console.error(`A template block failed to draw: ${this.props.name}`, error);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="flex w-56 items-center gap-2 rounded-lg border border-amber-300 bg-card px-3 py-2 text-xs text-muted-foreground shadow-sm dark:border-amber-500/40">
        {fallbackHandles(this.props.data, this.props.typeHandlers).map((handle) => (
          <Handle
            key={`${handle.type}-${handle.id ?? handle.position}`}
            id={handle.id}
            type={handle.type}
            position={handle.position}
            className="!opacity-0"
            isConnectable={false}
          />
        ))}
        <AlertTriangle className="h-4 w-4 shrink-0 text-amber-500" />
        <div className="min-w-0">
          <p className="truncate font-medium text-foreground">{this.props.name}</p>
          <p>This block can't be shown.</p>
        </div>
      </div>
    );
  }
}

const blockName = (props: NodeProps): string => {
  const name = (props.data as { name?: unknown } | undefined)?.name;
  if (typeof name === "string" && name.trim()) return name;
  return nodeRegistry.getNodeType(props.type)?.label ?? props.type;
};

const typeHandlers = (type: string): unknown =>
  (nodeRegistry.getNodeType(type)?.defaultData as { handlers?: unknown } | undefined)?.handlers;

// A block that fails to draw shows a small card instead of taking the whole page down (GEN-146)
export const withBlockFallback = (types: NodeTypes): NodeTypes =>
  Object.fromEntries(
    Object.entries(types).map(([type, Block]) => {
      const Drawn = Block as ComponentType<NodeProps>;
      const Guarded = (props: NodeProps) => (
        <BlockBoundary name={blockName(props)} data={props.data} typeHandlers={typeHandlers(type)}>
          <Drawn {...props} />
        </BlockBoundary>
      );
      Guarded.displayName = `Guarded(${type})`;
      return [type, Guarded];
    })
  );
