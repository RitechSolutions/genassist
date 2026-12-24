const WAIT_MS = 2000;

const CONTROLS = 'input, textarea, [role="combobox"], [role="checkbox"], [role="slider"]';

/** Once the block's dialog is open, focuses its first field in `keys`, so its outline shows where to start. */
export const focusDialogField = (nodeId: string, keys: string[]) => {
  if (keys.length === 0) return;

  // A click or a key press means the user has moved on
  const stop = new AbortController();
  const listener = { capture: true, signal: stop.signal };
  document.addEventListener("pointerdown", () => stop.abort(), listener);
  document.addEventListener("keydown", () => stop.abort(), listener);

  const focusControl = (field: HTMLElement, until: number) => {
    if (stop.signal.aborted) return;
    const control =
      field.querySelector<HTMLElement>(CONTROLS) ?? field.querySelector<HTMLElement>("button, a[href]");
    // A picker is disabled while its list loads, and a list of checkboxes is still empty
    const isLoading = field.ariaBusy === "true" || control?.matches(":disabled");
    if (isLoading && performance.now() < until) {
      requestAnimationFrame(() => focusControl(field, until));
      return;
    }
    stop.abort();
    control?.focus({ preventScroll: true });
  };

  const until = performance.now() + WAIT_MS;
  const look = () => {
    if (stop.signal.aborted) return;
    const panel = document.querySelector(`[data-config-panel="${CSS.escape(nodeId)}"]`);
    const field = [...(panel?.querySelectorAll<HTMLElement>("[data-field]") ?? [])].find((element) =>
      keys.includes(element.dataset.field ?? "")
    );
    if (panel && field) {
      // The panel slides in first
      const settled = panel.getAnimations().map((animation) => animation.finished);
      void Promise.allSettled(settled).then(() => {
        if (stop.signal.aborted) return;
        field.scrollIntoView({ behavior: "smooth", block: "center" });
        focusControl(field, performance.now() + WAIT_MS);
      });
    } else if (performance.now() < until) requestAnimationFrame(look);
    else stop.abort();
  };
  look();
};
