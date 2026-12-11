import type { Transcript } from "@/interfaces/transcript.interface";
import { formatConversationTotalCost } from "@/views/Transcripts/helpers/formatting";
import { formatSeconds } from "@/views/Transcripts/helpers/replies";

export interface ReplyFilters {
  failed: boolean;
  tool: string | null;
  toolFailed: boolean;
}

export const NO_REPLY_FILTERS: ReplyFilters = {
  failed: false,
  tool: null,
  toolFailed: false,
};

export function readReplyFilters(params: URLSearchParams): ReplyFilters {
  return {
    failed: params.get("failed_step") === "1",
    tool: params.get("tool") || null,
    toolFailed: params.get("tool_failed") === "1",
  };
}

export function replyFilterParams(
  filters: ReplyFilters,
): Record<"failed_step" | "tool" | "tool_failed", string | null> {
  return {
    failed_step: filters.failed ? "1" : null,
    tool: filters.tool,
    tool_failed: filters.toolFailed ? "1" : null,
  };
}

export function activeReplyFilterCount(filters: ReplyFilters): number {
  return [filters.failed, filters.tool !== null || filters.toolFailed].filter(
    Boolean,
  ).length;
}

export function toolBadge(filters: ReplyFilters): string | null {
  if (filters.tool) {
    return filters.toolFailed ? `${filters.tool} · failed` : filters.tool;
  }
  return filters.toolFailed ? "any · failed" : null;
}

const NO_VALUE = "—";

export function replySortValue(
  transcript: Pick<Transcript, "replyStats">,
  orderBy: string | undefined,
): string | null {
  const stats = transcript.replyStats;
  if (!stats) return null;
  if (orderBy === "slowest_reply") {
    const wait = stats.slowestReplyMs;
    return `Slowest reply ${wait === null ? NO_VALUE : formatSeconds(wait)}`;
  }
  if (orderBy === "total_cost") {
    const cost = stats.totalCostUsd;
    return `Total cost ${
      cost === null
        ? NO_VALUE
        : formatConversationTotalCost(cost, 1, stats.costIncomplete)
    }`;
  }
  return null;
}
