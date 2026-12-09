import { isRecord } from "@/helpers/llmTextParser";
import type { TranscriptEntry } from "@/interfaces/transcript.interface";
import type { AgentResponseLogSummary } from "@/services/transcripts";

export type ReplySummaries = Record<string, AgentResponseLogSummary>;

export type ReplyRow =
  | { kind: "reply"; number: number; entry: TranscriptEntry; summary?: AgentResponseLogSummary }
  | { kind: "person"; entry: TranscriptEntry };

export const isTakeoverMarker = (entry: TranscriptEntry): boolean =>
  entry.type === "takeover" || (entry.speaker === "Unknown" && entry.text === "" && entry.start_time === 0);

export const isAgentSpeaker = (entry: TranscriptEntry): boolean => ["Agent", "agent"].includes(entry.speaker);

/** A person's reply: an agent message after the takeover with no run record */
export const isPersonReply = (entry: TranscriptEntry, afterTakeover: boolean, summaries: ReplySummaries): boolean =>
  isAgentSpeaker(entry) && afterTakeover && !(entry.message_id && summaries[entry.message_id]);

export function buildReplyRows(messages: TranscriptEntry[], summaries: ReplySummaries): ReplyRow[] {
  const rows: ReplyRow[] = [];
  let afterTakeover = false;
  let number = 0;
  for (const entry of messages) {
    if (isTakeoverMarker(entry)) {
      afterTakeover = true;
      continue;
    }
    if (!isAgentSpeaker(entry) || !entry.message_id) continue;
    if (isPersonReply(entry, afterTakeover, summaries)) {
      rows.push({ kind: "person", entry });
      continue;
    }
    number += 1;
    rows.push({ kind: "reply", number, entry, summary: summaries[entry.message_id] });
  }
  return rows;
}

export const isFailedReply = (summary: Pick<AgentResponseLogSummary, "status" | "failed_steps">): boolean =>
  summary.status === "failed" || (summary.failed_steps ?? []).length > 0;

export function replyProblems(
  summary: Pick<AgentResponseLogSummary, "status" | "failed_steps" | "tool_calls">,
): string | null {
  const failedSteps = [...new Set(summary.failed_steps ?? [])];
  const failedTools = [
    ...new Set((summary.tool_calls ?? []).filter((tool) => tool.status === "failed").map((tool) => tool.name)),
  ];
  const parts = [
    failedSteps.length ? `Failed steps: ${failedSteps.join(", ")}.` : "",
    failedTools.length ? `Failed tool calls: ${failedTools.join(", ")}.` : "",
  ].filter(Boolean);
  if (parts.length) return parts.join(" ");
  return isFailedReply(summary) ? "This reply failed." : null;
}

export function replyTrace(stored: unknown): { response: Record<string, unknown> | null; workflowId: string | null } {
  const response = isRecord(stored) && isRecord(stored.row_agent_response) ? stored.row_agent_response : null;
  const workflowId = response && isRecord(response.state) ? response.state.workflow_id : null;
  return { response, workflowId: typeof workflowId === "string" && workflowId ? workflowId : null };
}

const median = (values: number[]): number | null => {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
};

export function replyTotals(rows: ReplyRow[]) {
  const replies = rows.flatMap((row) => (row.kind === "reply" ? [row] : []));
  const waits = replies.flatMap((row) => (row.summary?.response_time_ms != null ? [row.summary.response_time_ms] : []));
  return {
    replies: replies.length,
    failed: replies.filter((row) => row.summary && isFailedReply(row.summary)).length,
    typicalWaitMs: median(waits),
    slowestMs: waits.length ? Math.max(...waits) : null,
  };
}

export const formatSeconds = (ms: number): string => `${(ms / 1000).toFixed(1)} s`;
