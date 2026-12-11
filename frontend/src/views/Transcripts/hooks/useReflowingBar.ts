import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { BarLayout, barLayout } from "@/views/Transcripts/helpers/barLayout";

const TIMING = { duration: 420, easing: "cubic-bezier(0.4, 0, 0.2, 1)" };

const px = (value: string) => parseFloat(value) || 0;
const padding = (el: Element) => {
  const style = getComputedStyle(el);
  return px(style.paddingLeft) + px(style.paddingRight);
};
const gap = (el: Element) => px(getComputedStyle(el).columnGap);
const inFlow = (el: Element) =>
  !["absolute", "fixed"].includes(getComputedStyle(el).position);
const naturalWidth = (el: Element) => {
  const widths = [...el.children]
    .filter(inFlow)
    .map((child) => child.getBoundingClientRect().width);
  return (
    widths.reduce((sum, width) => sum + width, 0) +
    gap(el) * Math.max(0, widths.length - 1) +
    padding(el)
  );
};

interface Snapshot {
  rects: Map<Element, DOMRect>;
  height: number;
}

export function useReflowingBar() {
  const bar = useRef<HTMLDivElement>(null);
  const lead = useRef<HTMLDivElement>(null);
  const items = useRef<HTMLDivElement>(null);
  const actions = useRef<HTMLDivElement>(null);
  const [layout, setLayout] = useState<BarLayout>("row");
  const shown = useRef(layout);
  const before = useRef<Snapshot | null>(null);

  const moving = () => [
    lead.current,
    ...items.current.children,
    ...actions.current.children,
  ];

  useLayoutEffect(() => {
    const barEl = bar.current;
    const leadEl = lead.current;
    const itemsEl = items.current;
    const actionsEl = actions.current;
    const fit = () =>
      barLayout({
        inner: barEl.clientWidth - padding(barEl),
        lead: naturalWidth(leadEl),
        items: naturalWidth(itemsEl),
        actions: naturalWidth(actionsEl),
        gap: gap(barEl),
      });
    const reflow = () => {
      const next = fit();
      if (next === shown.current) return;
      // A switch under an open menu would slide it from under the pointer
      if (barEl.querySelector('[aria-expanded="true"]')) return;
      before.current = {
        rects: new Map(moving().map((el) => [el, el.getBoundingClientRect()])),
        height: barEl.getBoundingClientRect().height,
      };
      flushSync(() => setLayout(next));
    };
    setLayout(fit());
    const sizes = new ResizeObserver(reflow);
    const watch = () =>
      [
        barEl,
        leadEl,
        itemsEl,
        actionsEl,
        ...itemsEl.children,
        ...actionsEl.children,
      ].forEach((el) => sizes.observe(el));
    watch();
    const added = new MutationObserver(watch);
    added.observe(itemsEl, { childList: true });
    const menus = new MutationObserver(reflow);
    menus.observe(barEl, {
      subtree: true,
      attributes: true,
      attributeFilter: ["aria-expanded"],
    });
    return () => {
      sizes.disconnect();
      added.disconnect();
      menus.disconnect();
    };
  }, []);

  useLayoutEffect(() => {
    shown.current = layout;
    const was = before.current;
    before.current = null;
    const barEl = bar.current;
    if (!was || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const els = moving();
    [barEl, ...els].forEach((el) =>
      el.getAnimations().forEach((animation) => animation.cancel()),
    );
    barEl.style.overflow = "";
    const height = barEl.getBoundingClientRect().height;
    const growing = height > was.height;
    let moved = 0;
    els.forEach((el) => {
      const from = was.rects.get(el);
      if (!from) return;
      const to = el.getBoundingClientRect();
      const dx = from.left - to.left;
      const dy = from.top - to.top;
      if (!dx && !dy) return;
      if (el === lead.current) {
        // Sliding the lead would cross the items moving the other way
        el.animate(
          [
            { opacity: 0, transform: "translateY(-4px)" },
            { opacity: 1, transform: "translateY(0)" },
          ],
          {
            ...TIMING,
            duration: growing ? 320 : 240,
            delay: growing ? 140 : 320,
            fill: "backwards",
          },
        );
        return;
      }
      el.animate(
        [
          { transform: `translate(${dx}px, ${dy}px)` },
          { transform: "translate(0, 0)" },
        ],
        {
          ...TIMING,
          delay: growing && dy ? Math.min(moved++, 6) * 18 : 0,
          fill: "backwards",
        },
      );
    });
    if (was.height !== height) {
      if (growing) barEl.style.overflow = "hidden";
      barEl.animate(
        [{ height: `${was.height}px` }, { height: `${height}px` }],
        TIMING,
      ).onfinish = () => {
        barEl.style.overflow = "";
      };
    }
  }, [layout]);

  return { bar, lead, items, actions, layout };
}
