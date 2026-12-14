import { Fragment, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  MessagesSquare,
  Search,
  Wrench,
} from "lucide-react";
import { Badge } from "@/components/badge";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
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
  activeReplyFilterCount,
  toolBadge,
  type ReplyFilters,
} from "@/views/Transcripts/helpers/replyFilters";

interface RepliesFilterChipProps {
  filters: ReplyFilters;
  onChange: (next: ReplyFilters) => void;
  toolScope: ToolOptionsScope;
}

// Radix roving focus ignores arrows pressed inside the field, so the field moves focus itself
const stepFocus = (input: HTMLElement, step: 1 | -1) => {
  const menu = input.closest("[role=menu]");
  const row = input.closest("[role=menuitem]");
  if (!menu || !row) return;
  const items = [
    ...menu.querySelectorAll<HTMLElement>(
      "[role^=menuitem]:not([data-disabled])",
    ),
  ];
  items[items.indexOf(row as HTMLElement) + step]?.focus();
};
const keepMenuOpen = (event: Event) => event.preventDefault();
const checkOnRight =
  "pl-2 pr-8 [&>span:first-child]:left-auto [&>span:first-child]:right-2";
const breakable = (name: string) =>
  name.split(/(?<=[_-])/).map((part, i) => (
    <Fragment key={i}>
      {i > 0 && <wbr />}
      {part}
    </Fragment>
  ));

function ReplyMenuItems({
  filters,
  onChange,
  toolScope,
  enabled,
}: RepliesFilterChipProps & { enabled: boolean }) {
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const tools = useToolOptions(toolScope, enabled);
  const badge = toolBadge(filters);
  const needle = query.trim().toLowerCase();
  const shown = tools.isSuccess
    ? tools.data.filter((tool) => tool.toLowerCase().includes(needle))
    : [];

  return (
    <>
      <DropdownMenuCheckboxItem
        checked={filters.failed}
        onSelect={keepMenuOpen}
        onCheckedChange={(checked) =>
          onChange({ ...filters, failed: checked === true })
        }
        className={`gap-2 ${checkOnRight}`}
      >
        <AlertTriangle className="h-3.5 w-3.5 text-red-600 dark:text-red-400" />
        Failed replies
      </DropdownMenuCheckboxItem>

      <DropdownMenuSub>
        <DropdownMenuSubTrigger className="flex items-center gap-2">
          <Wrench className="h-3.5 w-3.5 text-muted-foreground" />
          <span className="shrink-0">Tool used</span>
          {badge && (
            <Badge
              variant="outline"
              className="ml-auto max-w-[9rem] truncate px-1 py-0 text-[10px]"
            >
              {badge}
            </Badge>
          )}
        </DropdownMenuSubTrigger>
        <DropdownMenuSubContent className="w-[8.5rem] sm:w-64">
          <DropdownMenuCheckboxItem
            checked={filters.toolFailed}
            onSelect={keepMenuOpen}
            onCheckedChange={(checked) =>
              onChange({ ...filters, toolFailed: checked === true })
            }
            className={checkOnRight}
          >
            Failed calls only
          </DropdownMenuCheckboxItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            className="p-1 focus:bg-transparent"
            onFocus={(e) => {
              if (e.target === e.currentTarget) searchRef.current?.focus();
            }}
            onSelect={(e) => {
              e.preventDefault();
              searchRef.current?.focus();
            }}
          >
            <div className="relative w-full">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                ref={searchRef}
                type="text"
                value={query}
                aria-label="Search tools"
                placeholder="Search tools"
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                    e.preventDefault();
                    stepFocus(e.currentTarget, e.key === "ArrowDown" ? 1 : -1);
                  } else if (e.key !== "Escape") {
                    e.stopPropagation();
                  }
                }}
                className="h-8 w-full rounded-full border border-input bg-background pl-8 pr-3 text-xs focus:outline-none focus:ring-1 focus:ring-ring"
              />
            </div>
          </DropdownMenuItem>
          <div className="max-h-64 overflow-y-auto">
            <DropdownMenuItem onClick={() => onChange({ ...filters, tool: null })}>
              All tools
              {!filters.tool && <span className="ml-auto pl-2">✓</span>}
            </DropdownMenuItem>
            {tools.isPending && (
              <DropdownMenuItem disabled>Loading tools</DropdownMenuItem>
            )}
            {tools.isError && (
              <DropdownMenuItem disabled>Couldn't load tools</DropdownMenuItem>
            )}
            {tools.isSuccess && tools.data.length === 0 && (
              <DropdownMenuItem disabled>
                No tools used in this range
              </DropdownMenuItem>
            )}
            {tools.isSuccess && tools.data.length > 0 && shown.length === 0 && (
              <DropdownMenuItem disabled>No tools match</DropdownMenuItem>
            )}
            {shown.map((tool) => (
              <DropdownMenuItem
                key={tool}
                onClick={() => onChange({ ...filters, tool })}
                className="items-start"
              >
                <span
                  className="min-w-0 flex-1 [overflow-wrap:anywhere]"
                  title={tool}
                >
                  {breakable(tool)}
                </span>
                {filters.tool === tool && <span className="pl-2">✓</span>}
              </DropdownMenuItem>
            ))}
          </div>
        </DropdownMenuSubContent>
      </DropdownMenuSub>
    </>
  );
}

export function RepliesFilterChip({
  filters,
  onChange,
  toolScope,
}: RepliesFilterChipProps) {
  const [open, setOpen] = useState(false);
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
      <DropdownMenuContent align="end" className="min-w-[13rem] sm:min-w-[15rem]">
        <ReplyMenuItems
          filters={filters}
          onChange={onChange}
          toolScope={toolScope}
          enabled={open}
        />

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
