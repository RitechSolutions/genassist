export type ServerStatus = { down: boolean };

let status: ServerStatus = { down: false };

const emit = () => {
  try {
    window.dispatchEvent(new CustomEvent<ServerStatus>('server:status', { detail: { ...status } }));
  } catch {}
};

export const getServerStatus = (): ServerStatus => ({ ...status });
export const isServerDown = (): boolean => status.down;

/** Wait between automatic checks: 5s, 10s, 20s, then every 30s. */
const RETRY_WAIT_SECONDS = [5, 10, 20, 30];
/** A connection that drops again sooner than this never really recovered. */
export const STABLE_CONNECTION_MS = 2 * 60 * 1000;

// Kept here, not in a component: the error screen unmounts on every recovery, and
// waits that restart from 5s would reload a page with one failing endpoint in a loop.
let recoveredAt: number | null = null;
let relapsed = false;
let retryChecks = 0;

export const setServerDown = () => {
  if (!status.down) {
    relapsed = recoveredAt !== null && Date.now() - recoveredAt < STABLE_CONNECTION_MS;
    if (!relapsed) retryChecks = 0;
  }
  status = { down: true };
  emit();
};
export const setServerUp = () => {
  if (status.down) recoveredAt = Date.now();
  status = { down: false };
  emit();
};

/** Seconds to wait before the next automatic check. */
export const getRetryWaitSeconds = (): number =>
  RETRY_WAIT_SECONDS[Math.min(retryChecks, RETRY_WAIT_SECONDS.length - 1)];
/** Count a check, so the next wait is longer, also when the outage returns right after it. */
export const countRetryCheck = () => { retryChecks += 1; };
/** True when the latest outage began shortly after the previous one ended. */
export const isRelapse = (): boolean => relapsed;

export const subscribeServerStatus = (cb: (s: ServerStatus) => void) => {
  const handler = (e: Event) => cb((e as CustomEvent<ServerStatus>).detail);
  window.addEventListener('server:status', handler as EventListener);
  return () => window.removeEventListener('server:status', handler as EventListener);
};

