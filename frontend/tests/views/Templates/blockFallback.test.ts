import { describe, expect, it } from "vitest";
import { Position } from "reactflow";
import { BlockBoundary, fallbackHandles } from "@/views/Templates/components/BlockFallback";

describe("fallbackHandles", () => {
  it("keeps the block's own connection points, so its edges still show", () => {
    const data = {
      handlers: [
        { id: "input", type: "target", position: "left" },
        { id: "output_tool", type: "source", position: "top" },
        { id: "next", type: "source" },
      ],
    };
    expect(fallbackHandles(data)).toEqual([
      { id: "input", type: "target", position: Position.Left },
      { id: "output_tool", type: "source", position: Position.Top },
      { id: "next", type: "source", position: Position.Right },
    ]);
  });

  it("uses the block type's connection points when the block has none of its own", () => {
    const typeHandlers = [{ id: "output_tool", type: "source", position: "top" }];
    expect(fallbackHandles({}, typeHandlers)).toEqual([{ id: "output_tool", type: "source", position: Position.Top }]);
    expect(fallbackHandles({ handlers: [{ id: "input", type: "target" }] }, typeHandlers)).toEqual([
      { id: "input", type: "target", position: Position.Left },
    ]);
  });

  it("keeps each connection point once", () => {
    const data = {
      handlers: [
        { id: "input", type: "target" },
        { id: "input", type: "target", position: "top" },
        { id: "input", type: "source" },
      ],
    };
    expect(fallbackHandles(data)).toEqual([
      { id: "input", type: "target", position: Position.Left },
      { id: "input", type: "source", position: Position.Right },
    ]);
  });

  it("falls back to a plain pair when the block has no usable connection points", () => {
    const pair = [
      { type: "target", position: Position.Left },
      { type: "source", position: Position.Right },
    ];
    expect(fallbackHandles(undefined)).toEqual(pair);
    expect(fallbackHandles({ handlers: "none" })).toEqual(pair);
    expect(fallbackHandles({ handlers: [{ type: "source" }, null] })).toEqual(pair);
    expect(fallbackHandles({}, "none")).toEqual(pair);
  });
});

describe("BlockBoundary", () => {
  const props = (data: unknown) => ({ name: "Calculator MCP", data, children: null });

  it("shows the fallback after a drawing error", () => {
    expect(BlockBoundary.getDerivedStateFromError()).toEqual({ failed: true });
  });

  it("keeps the fallback while the data stays the same, and tries again for other data", () => {
    const data = { name: "a" };
    expect(BlockBoundary.getDerivedStateFromProps(props(data), { failed: true, data })).toBeNull();
    expect(BlockBoundary.getDerivedStateFromProps(props({ name: "b" }), { failed: true, data })).toEqual({
      failed: false,
      data: { name: "b" },
    });
  });
});
