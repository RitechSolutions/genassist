export type BarLayout = "row" | "rows" | "stack";

interface BarWidths {
  inner: number;
  lead: number;
  items: number;
  actions: number;
  gap: number;
}

export function barLayout({
  inner,
  lead,
  items,
  actions,
  gap,
}: BarWidths): BarLayout {
  if (lead + gap + items + gap + actions <= inner) return "row";
  return lead + gap * 2 + actions <= inner ? "rows" : "stack";
}
