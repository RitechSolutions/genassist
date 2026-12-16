import { ChevronDown, ChevronUp } from "lucide-react";

interface CollapsibleSectionProps {
  title: string;
  // One line shown next to the title, e.g. the section's current settings.
  summary?: React.ReactNode;
  open: boolean;
  onOpenChange: () => void;
  children: React.ReactNode;
}

export function CollapsibleSection({
  title,
  summary,
  open,
  onOpenChange,
  children,
}: CollapsibleSectionProps) {
  return (
    <div className="border border-border rounded-lg overflow-hidden">
      <button
        type="button"
        onClick={onOpenChange}
        className="w-full flex items-center justify-between px-4 py-3 bg-muted/30 hover:bg-muted/50 transition-colors"
      >
        <span className="flex min-w-0 items-baseline gap-2 text-left">
          <span className="shrink-0 text-sm font-medium text-foreground">{title}</span>
          {summary && (
            <span className="truncate text-xs text-muted-foreground">{summary}</span>
          )}
        </span>
        {open ? (
          <ChevronUp className="w-4 h-4 text-muted-foreground" />
        ) : (
          <ChevronDown className="w-4 h-4 text-muted-foreground" />
        )}
      </button>
      {open && <div className="px-4 py-3 bg-card">{children}</div>}
    </div>
  );
}
