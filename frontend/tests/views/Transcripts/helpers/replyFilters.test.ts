import { describe, it, expect } from "vitest";
import {
  NO_REPLY_FILTERS,
  activeReplyFilterCount,
  readReplyFilters,
  replyFilterParams,
  replySortValue,
  toolBadge,
} from "@/views/Transcripts/helpers/replyFilters";

const read = (query: string) => readReplyFilters(new URLSearchParams(query));

describe("readReplyFilters and replyFilterParams", () => {
  it("reads the three URL params and writes them back unchanged", () => {
    const filters = read("failed_step=1&tool=look_up_order&tool_failed=1");

    expect(filters).toEqual({
      failed: true,
      tool: "look_up_order",
      toolFailed: true,
    });
    expect(replyFilterParams(filters)).toEqual({
      failed_step: "1",
      tool: "look_up_order",
      tool_failed: "1",
    });
  });

  it("keeps failed calls only without a tool", () => {
    const filters = read("tool_failed=1");

    expect(filters).toEqual({ failed: false, tool: null, toolFailed: true });
    expect(activeReplyFilterCount(filters)).toBe(1);
    expect(toolBadge(filters)).toBe("any · failed");
  });

  it.each(["slow_over=10&cost_over=0.05", "tool="])(
    "reads %s as no filter",
    (query) => {
      expect(read(query)).toEqual(NO_REPLY_FILTERS);
    },
  );

  it("writes null for every cleared filter, so the URL drops them", () => {
    expect(replyFilterParams(NO_REPLY_FILTERS)).toEqual({
      failed_step: null,
      tool: null,
      tool_failed: null,
    });
  });
});

describe("activeReplyFilterCount", () => {
  it("counts a tool with failed calls only once", () => {
    expect(
      activeReplyFilterCount(read("tool=refund_order&tool_failed=1")),
    ).toBe(1);
  });

  it("counts failed replies and a tool as two", () => {
    expect(
      activeReplyFilterCount(read("failed_step=1&tool=refund_order")),
    ).toBe(2);
  });
});

describe("toolBadge", () => {
  it.each([
    ["tool=look_up_order", "look_up_order"],
    ["tool=look_up_order&tool_failed=1", "look_up_order · failed"],
    ["tool_failed=1", "any · failed"],
    ["", null],
  ])("badges %j as %j", (query, badge) => {
    expect(toolBadge(read(query))).toBe(badge);
  });
});

describe("replySortValue", () => {
  const stats = (
    slowestReplyMs: number | null,
    totalCostUsd: number | null,
    costIncomplete = false,
  ) => ({ replyStats: { slowestReplyMs, totalCostUsd, costIncomplete } });

  it("shows the slowest wait in seconds", () => {
    expect(replySortValue(stats(31800, null), "slowest_reply")).toBe(
      "Slowest reply 31.8 s",
    );
  });

  it("shows a dash when no wait was recorded", () => {
    expect(replySortValue(stats(null, 0.1), "slowest_reply")).toBe(
      "Slowest reply —",
    );
  });

  it("shows the total cost", () => {
    expect(replySortValue(stats(null, 0.142), "total_cost")).toBe(
      "Total cost $0.142000",
    );
  });

  it("marks a cost with unpriced replies as a lower bound", () => {
    expect(replySortValue(stats(null, 0.064, true), "total_cost")).toBe(
      "Total cost ≥ $0.064000",
    );
  });

  it("shows a dash when no reply was priced", () => {
    expect(replySortValue(stats(null, null, true), "total_cost")).toBe(
      "Total cost —",
    );
  });

  it.each(["slowest_reply", "total_cost"])(
    "shows nothing for %s on a row without stats",
    (orderBy) => {
      expect(replySortValue({}, orderBy)).toBeNull();
    },
  );

  it.each(["customer_satisfaction", undefined])(
    "shows nothing when sorted by %s",
    (orderBy) => {
      expect(replySortValue(stats(31800, 0.142), orderBy)).toBeNull();
    },
  );
});
