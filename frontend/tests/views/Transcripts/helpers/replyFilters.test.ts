import { describe, it, expect } from "vitest";
import {
  NO_REPLY_FILTERS,
  activeReplyFilterCount,
  cleanCostOver,
  readReplyFilters,
  replyFilterParams,
} from "@/views/Transcripts/helpers/replyFilters";

const read = (query: string) => readReplyFilters(new URLSearchParams(query));

describe("readReplyFilters and replyFilterParams", () => {
  it("reads all five URL params and writes them back unchanged", () => {
    const filters = read("failed_step=1&slow_over=10&cost_over=0.05&tool=look_up_order&tool_failed=1");

    expect(filters).toEqual({
      failedStep: true,
      slowOver: 10,
      costOver: "0.05",
      tool: { name: "look_up_order", failedOnly: true },
    });
    expect(replyFilterParams(filters)).toEqual({
      failed_step: "1",
      slow_over: "10",
      cost_over: "0.05",
      tool: "look_up_order",
      tool_failed: "1",
    });
  });

  it.each(["slow_over=7", "cost_over=abc", "cost_over=-1", "tool_failed=1", "failed_step=true"])(
    "drops %s, which the menu never writes",
    (query) => {
      expect(read(query)).toEqual(NO_REPLY_FILTERS);
    },
  );

  it("keeps a zero cost and counts it", () => {
    const filters = read("cost_over=0");

    expect(filters.costOver).toBe("0");
    expect(activeReplyFilterCount(filters)).toBe(1);
  });

  it("writes null for every cleared filter, so the URL drops them", () => {
    expect(replyFilterParams(NO_REPLY_FILTERS)).toEqual({
      failed_step: null,
      slow_over: null,
      cost_over: null,
      tool: null,
      tool_failed: null,
    });
  });
});

describe("activeReplyFilterCount", () => {
  it("counts a tool with failed only once", () => {
    expect(activeReplyFilterCount(read("tool=refund_order&tool_failed=1"))).toBe(1);
  });

  it("counts each of the four menus", () => {
    expect(activeReplyFilterCount(read("failed_step=1&slow_over=3&cost_over=1&tool=refund_order"))).toBe(4);
  });

  it("is zero with no filter", () => {
    expect(activeReplyFilterCount(NO_REPLY_FILTERS)).toBe(0);
  });
});

describe("cleanCostOver", () => {
  it.each([
    [" $0.05 ", "0.05"],
    ["1,000.50", "1000.50"],
    ["0,05", "0.05"],
    [".5", ".5"],
    ["", ""],
  ])("cleans %j to %j", (raw, cleaned) => {
    expect(cleanCostOver(raw)).toBe(cleaned);
  });

  it.each(["abc", "-1", "1e3", "0x10", "1.2.3", "9".repeat(400)])("rejects %j", (raw) => {
    expect(cleanCostOver(raw)).toBeNull();
  });
});
