export const SLOW_OVER_SECONDS = [3, 10, 30] as const;

export interface ReplyFilters {
  failedStep: boolean;
  slowOver: (typeof SLOW_OVER_SECONDS)[number] | null;
  costOver: string | null;
  tool: { name: string; failedOnly: boolean } | null;
}

export const NO_REPLY_FILTERS: ReplyFilters = {
  failedStep: false,
  slowOver: null,
  costOver: null,
  tool: null,
};

/** "" for a blank field, null when the text is not an amount. */
export function cleanCostOver(raw: string): string | null {
  let text = raw.replace(/[\s$]/g, "");
  text = text.includes(".") ? text.replace(/,/g, "") : text.replace(",", ".");
  if (text === "") return "";
  if (!/^(\d+\.?\d*|\.\d+)$/.test(text) || !Number.isFinite(Number(text))) {
    return null;
  }
  return text;
}

export function readReplyFilters(params: URLSearchParams): ReplyFilters {
  const slowOver = Number(params.get("slow_over"));
  const tool = params.get("tool");
  return {
    failedStep: params.get("failed_step") === "1",
    slowOver: SLOW_OVER_SECONDS.find((seconds) => seconds === slowOver) ?? null,
    costOver: cleanCostOver(params.get("cost_over") ?? "") || null,
    tool: tool
      ? { name: tool, failedOnly: params.get("tool_failed") === "1" }
      : null,
  };
}

export function replyFilterParams(
  filters: ReplyFilters,
): Record<
  "failed_step" | "slow_over" | "cost_over" | "tool" | "tool_failed",
  string | null
> {
  return {
    failed_step: filters.failedStep ? "1" : null,
    slow_over: filters.slowOver === null ? null : String(filters.slowOver),
    cost_over: filters.costOver,
    tool: filters.tool?.name ?? null,
    tool_failed: filters.tool?.failedOnly ? "1" : null,
  };
}

export function activeReplyFilterCount(filters: ReplyFilters): number {
  return [
    filters.failedStep,
    filters.slowOver !== null,
    filters.costOver !== null,
    filters.tool !== null,
  ].filter(Boolean).length;
}
