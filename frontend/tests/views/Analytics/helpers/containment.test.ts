import { describe, expect, it } from "vitest";
import { containmentStats } from "@/views/Analytics/helpers/containment";

const row = (node_type: string, unique_conversations: number) => ({
  node_type,
  execution_count: unique_conversations,
  success_count: unique_conversations,
  failure_count: 0,
  unique_conversations,
  thumbs_up_count: 0,
  thumbs_down_count: 0,
  success_rate: 1,
  avg_execution_ms: null,
  total_execution_ms: null,
});

describe("containmentStats", () => {
  it("is null without a saved node or without conversations", () => {
    expect(containmentStats(120, "", [row("humanInTheLoopNode", 30)])).toBeNull();
    expect(containmentStats(0, "humanInTheLoopNode", [row("humanInTheLoopNode", 30)])).toBeNull();
  });

  it("reads 100% containment when the saved node did not run", () => {
    expect(containmentStats(120, "humanInTheLoopNode", [row("llmModelNode", 90)])).toEqual({
      escalated: 0,
      escalationRate: 0,
      containmentRate: 1,
    });
  });

  it("divides the node's conversations by the total", () => {
    expect(containmentStats(120, "humanInTheLoopNode", [row("humanInTheLoopNode", 30)])).toEqual({
      escalated: 30,
      escalationRate: 0.25,
      containmentRate: 0.75,
    });
  });

  it("caps the per-day sum at the total", () => {
    expect(containmentStats(120, "humanInTheLoopNode", [row("humanInTheLoopNode", 150)])).toEqual({
      escalated: 120,
      escalationRate: 1,
      containmentRate: 0,
    });
  });
});
