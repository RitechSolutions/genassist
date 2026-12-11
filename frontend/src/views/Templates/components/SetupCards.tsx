import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/button";
import { cn } from "@/helpers/utils";
import nodeRegistry from "@/views/AIAgents/Workflows/registry/nodeRegistry";
import { renderIcon } from "@/views/AIAgents/Workflows/utils/iconUtils";
import { getNodeIconColor } from "@/views/AIAgents/Workflows/utils/nodeColors";
import { byMostFields, cardFields, ConnectionNeed, moreLabel } from "../templateDetail";

interface SetupCardsProps {
  needs: ConnectionNeed[];
  selectedId: string | null;
  onShow: (nodeId: string) => void;
}

interface RowEdges {
  overflows: boolean;
  atStart: boolean;
  atEnd: boolean;
}

// One card per block left to set up, each as tall as its fields, in a single row with arrows when it doesn't fit.
// A card shows its block on the canvas.
export function SetupCards({ needs, selectedId, onShow }: SetupCardsProps) {
  const rowRef = useRef<HTMLUListElement>(null);
  const [edges, setEdges] = useState<RowEdges>({ overflows: false, atStart: true, atEnd: true });

  const measure = useCallback(() => {
    const row = rowRef.current;
    if (!row) return;
    const max = row.scrollWidth - row.clientWidth;
    const next = { overflows: max > 1, atStart: row.scrollLeft <= 1, atEnd: row.scrollLeft >= max - 1 };
    setEdges((old) =>
      old.overflows === next.overflows && old.atStart === next.atStart && old.atEnd === next.atEnd ? old : next
    );
  }, []);

  // Before paint, so the arrows don't shift the cards after they show.
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row) return;
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(row);
    row.addEventListener("scroll", measure, { passive: true });
    return () => {
      observer.disconnect();
      row.removeEventListener("scroll", measure);
    };
  }, [measure, needs]);

  // Pages by whole cards: the first card cut off on that side comes fully into view.
  const page = (direction: "left" | "right") => {
    const row = rowRef.current;
    if (!row) return;
    const cards = Array.from(row.children) as HTMLElement[];
    const left = row.scrollLeft;
    const right = left + row.clientWidth;
    if (direction === "right") {
      const next = cards.find((card) => card.offsetLeft + card.offsetWidth > right + 1);
      if (next) row.scrollTo({ left: next.offsetLeft, behavior: "smooth" });
    } else {
      const previous = [...cards].reverse().find((card) => card.offsetLeft < left - 1);
      if (previous) {
        row.scrollTo({ left: previous.offsetLeft + previous.offsetWidth - row.clientWidth, behavior: "smooth" });
      }
    }
  };

  // A block picked on the canvas scrolls its card into the row's view, never the page.
  useEffect(() => {
    const row = rowRef.current;
    const card = Array.from(row?.children ?? []).find(
      (item) => (item as HTMLElement).dataset.nodeId === selectedId
    );
    if (!row || !card) return;
    const rowBox = row.getBoundingClientRect();
    const cardBox = card.getBoundingClientRect();
    if (cardBox.left < rowBox.left) row.scrollBy({ left: cardBox.left - rowBox.left, behavior: "smooth" });
    else if (cardBox.right > rowBox.right) row.scrollBy({ left: cardBox.right - rowBox.right, behavior: "smooth" });
  }, [selectedId]);

  return (
    <div className="flex items-center gap-2">
      {edges.overflows && (
        <Button
          type="button"
          variant="outline"
          size="icon"
          className="h-8 w-8 shrink-0 rounded-full"
          disabled={edges.atStart}
          onClick={() => page("left")}
          aria-label="Scroll left"
        >
          <ChevronLeft className="h-4 w-4" />
        </Button>
      )}
      {/* Scrolls by the arrows, a trackpad or the keyboard, with no scrollbar. */}
      <ul
        ref={rowRef}
        className="relative flex min-w-0 flex-1 items-start gap-3 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {byMostFields(needs).map((need) => {
          const definition = nodeRegistry.getNodeType(need.type);
          const selected = selectedId === need.nodeId;
          const { shown, more } = cardFields(need.fields);
          return (
            <li key={need.nodeId} data-node-id={need.nodeId} className="w-60 shrink-0">
              <button
                type="button"
                aria-current={selected ? "true" : undefined}
                onClick={() => onShow(need.nodeId)}
                className={cn(
                  "flex w-full flex-col rounded-lg border bg-card text-left transition-colors hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                  selected && "border-brand-600"
                )}
              >
                <span className="flex w-full items-start gap-2.5 px-3 pb-2 pt-2.5">
                  {renderIcon(
                    definition?.icon ?? "",
                    cn("mt-0.5 h-4 w-4 shrink-0", getNodeIconColor(definition?.category ?? ""))
                  )}
                  {/* Two lines tall either way, so the fields start level across the row. */}
                  <span className="min-h-[2.25rem] min-w-0">
                    <span className="block truncate text-sm font-medium text-foreground">{need.block}</span>
                    {need.block !== need.typeLabel && (
                      <span className="block truncate text-xs text-muted-foreground">{need.typeLabel}</span>
                    )}
                  </span>
                </span>
                <span className="block w-full space-y-1 border-t px-3 py-2">
                  {shown.map((field) => (
                    <span key={field} className="flex items-center gap-2 text-sm text-foreground">
                      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true" />
                      <span className="truncate">{field}</span>
                    </span>
                  ))}
                  {more > 0 && (
                    <span className="block pl-3.5 text-xs text-muted-foreground">{moreLabel(more)}</span>
                  )}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {edges.overflows && (
        <Button
          type="button"
          variant="outline"
          size="icon"
          className="h-8 w-8 shrink-0 rounded-full"
          disabled={edges.atEnd}
          onClick={() => page("right")}
          aria-label="Scroll right"
        >
          <ChevronRight className="h-4 w-4" />
        </Button>
      )}
    </div>
  );
}
