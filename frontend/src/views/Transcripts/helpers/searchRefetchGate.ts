export const SEARCH_REFETCH_INTERVAL_MS = 30_000;

type Refetch = () => Promise<unknown>;

export interface SearchRefetchGate {
  /** Starts `refetch` now if allowed, otherwise once the wait is over. Returns whether it started now. */
  tryStart: (refetch: Refetch) => boolean;
  /** Records a search the page started itself, so live updates wait the full interval. */
  markStarted: () => void;
  /** Drops the refetch waiting for the interval, if any. */
  cancelPending: () => void;
}

interface SearchRefetchGateOptions {
  intervalMs?: number;
  clock?: () => number;
}

export function createSearchRefetchGate({
  intervalMs = SEARCH_REFETCH_INTERVAL_MS,
  clock = Date.now,
}: SearchRefetchGateOptions = {}): SearchRefetchGate {
  let isRunning = false;
  let lastActivityAt = Number.NEGATIVE_INFINITY;
  let pendingRefetch: Refetch | null = null;
  let pendingTimer: ReturnType<typeof setTimeout> | null = null;

  const markStarted = () => {
    lastActivityAt = clock();
  };

  const cancelPending = () => {
    if (pendingTimer !== null) clearTimeout(pendingTimer);
    pendingTimer = null;
    pendingRefetch = null;
  };

  const runPending = () => {
    pendingTimer = null;
    const refetch = pendingRefetch;
    pendingRefetch = null;
    if (refetch) tryStart(refetch);
  };

  const schedulePending = () => {
    const waitingForTimer = pendingTimer !== null;
    if (isRunning || waitingForTimer || !pendingRefetch) return;
    const remainingMs = Math.max(0, lastActivityAt + intervalMs - clock());
    pendingTimer = setTimeout(runPending, remainingMs);
  };

  const start = (refetch: Refetch) => {
    isRunning = true;
    markStarted();
    void Promise.resolve()
      .then(refetch)
      .catch((error: unknown) => console.error("Search refetch failed", error))
      .finally(() => {
        isRunning = false;
        markStarted();
        schedulePending();
      });
  };

  const tryStart = (refetch: Refetch): boolean => {
    const activeRecently = clock() - lastActivityAt < intervalMs;
    if (isRunning || activeRecently) {
      pendingRefetch = refetch;
      schedulePending();
      return false;
    }
    cancelPending();
    start(refetch);
    return true;
  };

  return { tryStart, markStarted, cancelPending };
}
