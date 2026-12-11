import { describe, expect, it } from "vitest";
import {
  buildReplyRows,
  isFailedReply,
  isPersonReply,
  isTakeoverMarker,
  replyProblems,
  replyTotals,
  replyTrace,
  type ReplyRow,
} from "@/views/Transcripts/helpers/replies";
import type { TranscriptEntry } from "@/interfaces/transcript.interface";
import type { AgentResponseLogSummary } from "@/services/transcripts";

const message = (message_id: string | undefined, speaker: string, text = "hi"): TranscriptEntry => ({
  message_id,
  speaker,
  text,
  start_time: 1,
  end_time: 2,
  create_time: "2026-12-05T10:00:00Z",
  type: "message",
});
const takeover: TranscriptEntry = { speaker: "Unknown", text: "", start_time: 3, end_time: 3, create_time: "2026-12-05T10:01:00Z", type: "takeover" };
const olderTakeover: TranscriptEntry = { speaker: "Unknown", text: "", start_time: 0, end_time: 0, create_time: "2026-12-05T10:01:00Z", type: "message" };

const summary = (id: string, fields: Partial<AgentResponseLogSummary> = {}): AgentResponseLogSummary => ({
  transcript_message_id: id,
  input_tokens: null,
  output_tokens: null,
  total_tokens: null,
  cost_usd: null,
  status: "success",
  response_time_ms: null,
  step_count: null,
  slowest_step: null,
  failed_steps: [],
  tool_calls: [],
  knowledge_articles: null,
  ...fields,
});

const shape = (rows: ReplyRow[]) =>
  rows.map((row) => (row.kind === "reply" ? `reply ${row.number} ${row.entry.message_id} ${row.summary ? "record" : "none"}` : `person ${row.entry.message_id}`));

describe("buildReplyRows", () => {
  it("numbers every bot reply in chat order, with or without a run record", () => {
    const rows = buildReplyRows(
      [message("c1", "customer"), message("a1", "agent"), message("c2", "customer"), message("a2", "Agent")],
      { a2: summary("a2") }
    );

    expect(shape(rows)).toEqual(["reply 1 a1 none", "reply 2 a2 record"]);
  });

  it("reads an agent message after a takeover as a person's reply", () => {
    const rows = buildReplyRows([message("a1", "agent"), takeover, message("a2", "agent")], { a1: summary("a1") });

    expect(shape(rows)).toEqual(["reply 1 a1 record", "person a2"]);
  });

  it("reads the older takeover marker the same way", () => {
    const rows = buildReplyRows([message("a1", "agent"), olderTakeover, message("a2", "agent")], {});

    expect(shape(rows)).toEqual(["reply 1 a1 none", "person a2"]);
  });

  it("keeps a bot reply saved after the takeover with a run record numbered", () => {
    const rows = buildReplyRows([message("a1", "agent"), takeover, message("a2", "agent")], { a2: summary("a2") });

    expect(shape(rows)).toEqual(["reply 1 a1 none", "reply 2 a2 record"]);
  });

  it("gives no row to customer messages, markers and messages without an id", () => {
    const rows = buildReplyRows([message("c1", "customer"), takeover, message(undefined, "agent"), message("a1", "agent")], {});

    expect(shape(rows)).toEqual(["person a1"]);
  });
});

describe("isPersonReply and isTakeoverMarker", () => {
  it("tells a person's reply only after a takeover and without a record", () => {
    expect(isPersonReply(message("a1", "agent"), true, {})).toBe(true);
    expect(isPersonReply(message("a1", "agent"), false, {})).toBe(false);
    expect(isPersonReply(message("a1", "agent"), true, { a1: summary("a1") })).toBe(false);
    expect(isPersonReply(message("c1", "customer"), true, {})).toBe(false);
  });

  it("knows both takeover markers and nothing else", () => {
    expect(isTakeoverMarker(takeover)).toBe(true);
    expect(isTakeoverMarker(olderTakeover)).toBe(true);
    expect(isTakeoverMarker(message("a1", "agent"))).toBe(false);
  });
});

describe("isFailedReply", () => {
  it("counts a failed status or a failed step, nothing else", () => {
    expect(isFailedReply(summary("a", { status: "failed" }))).toBe(true);
    expect(isFailedReply(summary("a", { status: "partial", failed_steps: ["Order agent"] }))).toBe(true);
    expect(isFailedReply(summary("a", { status: "partial", failed_steps: [] }))).toBe(false);
    expect(isFailedReply(summary("a", { status: "success" }))).toBe(false);
    expect(isFailedReply(summary("a", { status: null, failed_steps: null }))).toBe(false);
  });
});

describe("replyTotals", () => {
  const rowsWithWaits = (...waits: (number | null)[]) =>
    buildReplyRows(
      waits.map((_, i) => message(`a${i}`, "agent")),
      Object.fromEntries(waits.map((wait, i) => [`a${i}`, summary(`a${i}`, { response_time_ms: wait, status: i === 2 ? "failed" : "success" })]))
    );

  it("gives the reply count, failures, median and slowest wait", () => {
    expect(replyTotals(rowsWithWaits(1000, 11400, 2800))).toEqual({ replies: 3, failed: 1, typicalWaitMs: 2800, slowestMs: 11400 });
  });

  it("takes the mean of the middle two waits for an even count", () => {
    expect(replyTotals(rowsWithWaits(1000, 2000, 4000, 9000)).typicalWaitMs).toBe(3000);
  });

  it("has no waits when no reply was timed", () => {
    expect(replyTotals(rowsWithWaits(null, null))).toEqual({ replies: 2, failed: 0, typicalWaitMs: null, slowestMs: null });
  });

  it("counts a person's reply in none of the totals", () => {
    const rows = buildReplyRows([message("a1", "agent"), takeover, message("a2", "agent")], { a1: summary("a1", { response_time_ms: 1500 }) });

    expect(replyTotals(rows)).toEqual({ replies: 1, failed: 0, typicalWaitMs: 1500, slowestMs: 1500 });
  });
});

describe("replyProblems", () => {
  it("names each failed step and failed tool call once", () => {
    const failed = summary("a", {
      status: "failed",
      failed_steps: ["lookup_order_code", "lookup_order"],
      tool_calls: [
        { name: "lookup_order", status: "failed" },
        { name: "lookup_order", status: "failed" },
        { name: "check_stock", status: "succeeded" },
      ],
    });

    expect(replyProblems(failed)).toBe("Failed steps: lookup_order_code, lookup_order. Failed tool calls: lookup_order.");
  });

  it("names a failed tool call in a reply that succeeded", () => {
    const reply = summary("a", { tool_calls: [{ name: "check_stock", status: "failed" }] });

    expect(replyProblems(reply)).toBe("Failed tool calls: check_stock.");
  });

  it("says the reply failed when no step or tool is named", () => {
    expect(replyProblems(summary("a", { status: "failed" }))).toBe("This reply failed.");
  });

  it("says nothing about a clean or unsummarised reply", () => {
    expect(replyProblems(summary("a"))).toBeNull();
    expect(replyProblems(summary("a", { status: null, failed_steps: null, tool_calls: null }))).toBeNull();
  });
});

describe("replyTrace", () => {
  it("hands over the run inside the stored reply and its workflow", () => {
    const run = { state: { workflow_id: "wf-1", nodeExecutionStatus: {} } };

    expect(replyTrace({ status: "success", row_agent_response: run })).toEqual({ response: run, workflowId: "wf-1" });
  });

  it("has no workflow when the run names none", () => {
    const run = { state: { nodeExecutionStatus: {} } };

    expect(replyTrace({ status: "success", row_agent_response: run })).toEqual({ response: run, workflowId: null });
  });

  it("has no run for a reply stored without one", () => {
    expect(replyTrace({ status: "success" })).toEqual({ response: null, workflowId: null });
    expect(replyTrace(null)).toEqual({ response: null, workflowId: null });
    expect(replyTrace("not a trace")).toEqual({ response: null, workflowId: null });
  });
});
