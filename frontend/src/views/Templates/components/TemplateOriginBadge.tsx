import type { ElementType } from "react";
import { BadgeCheck, Globe, Pencil } from "lucide-react";
import { cn } from "@/helpers/utils";
import { ORIGIN_COPY, TemplateOrigin } from "../templateDetail";

const ORIGIN_STYLE: Record<TemplateOrigin, { className: string; iconClassName: string; Icon: ElementType }> = {
  official: { className: "bg-brand-50 font-bold text-brand-600", iconClassName: "h-3 w-3", Icon: BadgeCheck },
  community: {
    className: "border bg-muted/60 font-semibold text-muted-foreground",
    iconClassName: "h-3 w-3",
    Icon: Globe,
  },
  mine: { className: "border bg-muted font-semibold text-muted-foreground", iconClassName: "h-2.5 w-2.5", Icon: Pencil },
};

export function TemplateOriginBadge({ origin }: { origin: TemplateOrigin }) {
  const { className, iconClassName, Icon } = ORIGIN_STYLE[origin];
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px]", className)}>
      <Icon className={iconClassName} aria-hidden="true" />
      {ORIGIN_COPY[origin].label}
    </span>
  );
}
