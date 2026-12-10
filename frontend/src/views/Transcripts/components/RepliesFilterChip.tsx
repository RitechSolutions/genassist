import { useId, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  CircleDollarSign,
  MessagesSquare,
  Timer,
  Wrench,
} from "lucide-react";
import { Badge } from "@/components/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/dropdown-menu";
import { useToolOptions } from "@/hooks/useToolOptions";
import type { ToolOptionsScope } from "@/services/toolOptions";
import {
  NO_REPLY_FILTERS,
  SLOW_OVER_SECONDS,
  activeReplyFilterCount,
  cleanCostOver,
  type ReplyFilters,
} from "../helpers/replyFilters";

interface RepliesFilterChipProps {
  filters: ReplyFilters;
  onChange: (next: ReplyFilters) => void;
  toolScope: ToolOptionsScope;
}

const MENU_KEYS = ["Escape", "ArrowUp", "ArrowDown", "Tab"];

function CostOverField({
  value,
  onApply,
}: {
  value: string | null;
  onApply: (costOver: string | null) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [invalid, setInvalid] = useState(false);
  const inputId = useId();
  const hintId = useId();

  return (
    <>
      <DropdownMenuItem
        className="gap-2 text-xs"
        onFocus={(e) => {
          if (e.target === e.currentTarget) inputRef.current?.focus();
        }}
        onSelect={(e) => {
          e.preventDefault();
          inputRef.current?.focus();
        }}
      >
        <label htmlFor={inputId} className="shrink-0">
          Over $
        </label>
        <input
          id={inputId}
          ref={inputRef}
          type="text"
          inputMode="decimal"
          placeholder="0.05"
          defaultValue={value ?? ""}
          aria-invalid={invalid}
          aria-describedby={hintId}
          className="w-full rounded border border-input bg-background px-2 py-1 text-xs tabular-nums focus:outline-none focus:ring-1 focus:ring-ring aria-[invalid=true]:border-destructive"
          onKeyDown={(e) => {
            if (MENU_KEYS.includes(e.key)) return;
            e.stopPropagation();
            if (e.key !== "Enter") return;
            const cleaned = cleanCostOver(e.currentTarget.value);
            if (cleaned === null) {
              setInvalid(true);
              return;
            }
            setInvalid(false);
            e.currentTarget.value = cleaned;
            onApply(cleaned || null);
          }}
        />
      </DropdownMenuItem>
      <p
        id={hintId}
        aria-live="polite"
        className={`px-2 pb-2 text-[11px] ${invalid ? "text-destructive" : "text-muted-foreground"}`}
      >
        {invalid ? "Enter an amount like 0.05" : "Press Enter to apply"}
      </p>
    </>
  );
}

export function RepliesFilterChip({
  filters,
  onChange,
  toolScope,
}: RepliesFilterChipProps) {
  const [open, setOpen] = useState(false);
  const tools = useToolOptions(toolScope, open);
  const activeCount = activeReplyFilterCount(filters);

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className={`flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-xs ring-offset-background focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-1 transition-colors ${
            activeCount > 0
              ? "border-primary/30 bg-primary/5 text-foreground"
              : "border-input bg-card text-muted-foreground hover:bg-muted"
          }`}
        >
          <MessagesSquare className="h-3.5 w-3.5 shrink-0" />
          <span>Replies</span>
          {activeCount > 0 && (
            <span className="flex h-4 min-w-[16px] items-center justify-center rounded-full bg-primary px-1 text-[10px] font-medium text-primary-foreground">
              {activeCount}
            </span>
          )}
          <ChevronDown className="h-3 w-3 shrink-0 opacity-50" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-[13rem] sm:min-w-[16rem]">
        <DropdownMenuSub>
          <DropdownMenuSubTrigger className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 text-red-600 dark:text-red-400" />
            Errors
            {filters.failedStep && (
              <Badge variant="outline" className="ml-auto text-[10px] px-1 py-0">
                failed step
              </Badge>
            )}
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent>
            <DropdownMenuItem onClick={() => onChange({ ...filters, failedStep: false })}>
              All {!filters.failedStep && "✓"}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => onChange({ ...filters, failedStep: true })}>
              With a failed step {filters.failedStep && "✓"}
            </DropdownMenuItem>
          </DropdownMenuSubContent>
        </DropdownMenuSub>

        <DropdownMenuSub>
          <DropdownMenuSubTrigger className="flex items-center gap-2">
            <Timer className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
            Slow replies
            {filters.slowOver !== null && (
              <Badge variant="outline" className="ml-auto text-[10px] px-1 py-0">
                over {filters.slowOver} s
              </Badge>
            )}
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent>
            <DropdownMenuItem onClick={() => onChange({ ...filters, slowOver: null })}>
              All {filters.slowOver === null && "✓"}
            </DropdownMenuItem>
            {SLOW_OVER_SECONDS.map((seconds) => (
              <DropdownMenuItem
                key={seconds}
                onClick={() => onChange({ ...filters, slowOver: seconds })}
              >
                Over {seconds} s {filters.slowOver === seconds && "✓"}
              </DropdownMenuItem>
            ))}
          </DropdownMenuSubContent>
        </DropdownMenuSub>

        <DropdownMenuSub>
          <DropdownMenuSubTrigger className="flex items-center gap-2">
            <CircleDollarSign className="h-3.5 w-3.5 text-muted-foreground" />
            Total cost
            {filters.costOver !== null && (
              <Badge variant="outline" className="ml-auto text-[10px] px-1 py-0">
                over ${filters.costOver}
              </Badge>
            )}
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="w-[8.5rem] sm:w-60">
            <DropdownMenuItem onClick={() => onChange({ ...filters, costOver: null })}>
              All {filters.costOver === null && "✓"}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
              Same as Total Cost in a conversation's Costs tab
            </DropdownMenuLabel>
            <CostOverField
              value={filters.costOver}
              onApply={(costOver) => onChange({ ...filters, costOver })}
            />
          </DropdownMenuSubContent>
        </DropdownMenuSub>

        <DropdownMenuSub>
          <DropdownMenuSubTrigger className="flex items-center gap-2">
            <Wrench className="h-3.5 w-3.5 text-muted-foreground" />
            Tool used
            {filters.tool && (
              <Badge
                variant="outline"
                className="ml-auto max-w-[150px] truncate text-[10px] px-1 py-0"
              >
                {filters.tool.name}
                {filters.tool.failedOnly ? " · failed" : ""}
              </Badge>
            )}
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="max-h-72 w-[8.5rem] overflow-y-auto sm:w-64">
            <DropdownMenuItem onClick={() => onChange({ ...filters, tool: null })}>
              All {!filters.tool && "✓"}
            </DropdownMenuItem>
            {tools.isPending && <DropdownMenuItem disabled>Loading tools</DropdownMenuItem>}
            {tools.isError && <DropdownMenuItem disabled>Couldn't load tools</DropdownMenuItem>}
            {tools.isSuccess && tools.data.length === 0 && (
              <DropdownMenuItem disabled>No tools used in this range</DropdownMenuItem>
            )}
            {tools.isSuccess &&
              tools.data.map((tool) => (
                <DropdownMenuItem
                  key={tool}
                  title={tool}
                  onClick={() =>
                    onChange({
                      ...filters,
                      tool: { name: tool, failedOnly: filters.tool?.failedOnly ?? false },
                    })
                  }
                >
                  <span className="min-w-0 flex-1 truncate">{tool}</span>{" "}
                  {filters.tool?.name === tool && "✓"}
                </DropdownMenuItem>
              ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem
              disabled={!filters.tool}
              onClick={() =>
                filters.tool &&
                onChange({
                  ...filters,
                  tool: { ...filters.tool, failedOnly: !filters.tool.failedOnly },
                })
              }
            >
              Only when it failed {filters.tool?.failedOnly && "✓"}
            </DropdownMenuItem>
          </DropdownMenuSubContent>
        </DropdownMenuSub>

        <DropdownMenuSeparator />
        <DropdownMenuItem
          disabled={activeCount === 0}
          onClick={() => onChange(NO_REPLY_FILTERS)}
          className="text-muted-foreground"
        >
          Clear filters
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
