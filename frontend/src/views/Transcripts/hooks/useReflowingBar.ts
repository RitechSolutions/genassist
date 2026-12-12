import { useLayoutEffect, useRef } from "react";
import { barLayout } from "@/views/Transcripts/helpers/barLayout";

const TIMING: KeyframeAnimationOptions = {
  duration: 250,
  easing: "cubic-bezier(0.33, 1, 0.68, 1)",
  fill: "backwards",
};

const px = (value: string) => parseFloat(value) || 0;
const padding = (el: Element) => {
  const style = getComputedStyle(el);
  return px(style.paddingLeft) + px(style.paddingRight);
};
const contentRight = (el: Element) => {
  const style = getComputedStyle(el);
  return (
    el.getBoundingClientRect().right -
    px(style.borderRightWidth) -
    px(style.paddingRight)
  );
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

export function useReflowingBar() {
  const bar = useRef<HTMLDivElement>(null);
  const lead = useRef<HTMLDivElement>(null);
  const items = useRef<HTMLDivElement>(null);
  const actions = useRef<HTMLDivElement>(null);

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
      if (next === barEl.dataset.layout) return;
      // A switch under an open menu would slide it from under the pointer
      if (barEl.querySelector('[aria-expanded="true"]')) return;
      const els = [leadEl, ...itemsEl.children, ...actionsEl.children];
      const from = new Map(els.map((el) => [el, el.getBoundingClientRect()]));
      const fromHeight = barEl.getBoundingClientRect().height;
      // One row overflows at the new width, so the filters start from the edge they last sat at
      const spill =
        barEl.dataset.layout === "row"
          ? Math.max(
              0,
              actionsEl.getBoundingClientRect().right - contentRight(barEl),
            )
          : 0;
      [barEl, ...els].forEach((el) =>
        el.getAnimations().forEach((animation) => animation.cancel()),
      );
      barEl.style.overflow = "";
      barEl.dataset.layout = next;
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const height = barEl.getBoundingClientRect().height;
      const moves: Animation[] = [];
      els.forEach((el) => {
        const was = from.get(el);
        const to = el.getBoundingClientRect();
        const dx = was.left - (el === leadEl ? 0 : spill) - to.left;
        const dy = was.top - to.top;
        if (!dx && !dy) return;
        moves.push(
          el.animate(
            [
              { transform: `translate(${dx}px, ${dy}px)` },
              { transform: "translate(0, 0)" },
            ],
            TIMING,
          ),
        );
      });
      if (fromHeight !== height) {
        moves.push(
          barEl.animate(
            [{ height: `${fromHeight}px` }, { height: `${height}px` }],
            TIMING,
          ),
        );
      }
      if (!moves.length) return;
      // Safari would count the frame's work before this point and skip the start
      const start = performance.now();
      moves.forEach((move) => {
        move.startTime = start;
      });
      barEl.style.overflow = "hidden";
      Promise.all(moves.map((move) => move.finished)).then(
        () => {
          barEl.style.overflow = "";
        },
        () => {},
      );
    };
    barEl.dataset.layout = fit();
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

  return { bar, lead, items, actions };
}
