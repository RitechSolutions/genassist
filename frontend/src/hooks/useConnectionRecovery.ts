import { useCallback, useEffect, useRef, useState } from "react";
import { probeApiHealth } from "@/config/api";
import { countRetryCheck, getRetryWaitSeconds } from "@/config/serverStatus";
import { useServerStatus } from "@/context/ServerStatusContext";

export type ConnectionProblem = "offline" | "server";

export type ConnectionRecovery = {
  /** True while the browser is offline or the API is unreachable. */
  isDown: boolean;
  /** Why: the device has no network, or the network is fine but the API doesn't answer. */
  problem: ConnectionProblem;
  /** A health check is in flight. */
  checking: boolean;
  /** Seconds until the next automatic check; null while offline or checking. */
  secondsUntilRetry: number | null;
  /** When the last check finished. */
  lastCheckedAt: Date | null;
  /** Check now, and restart the countdown. */
  retryNow: () => Promise<void>;
};

/**
 * Keeps trying to reconnect while the server is unreachable, so the user is not
 * left on an error screen after it comes back. Checks on a backoff, and when the
 * tab becomes visible again. While the browser is offline it waits for the network
 * instead of polling; ServerStatusProvider checks as soon as the network returns.
 */
export function useConnectionRecovery(): ConnectionRecovery {
  const { status, isOffline } = useServerStatus();
  const isDown = isOffline || status.down;

  const [checking, setChecking] = useState(false);
  const [lastCheckedAt, setLastCheckedAt] = useState<Date | null>(null);
  const [secondsUntilRetry, setSecondsUntilRetry] = useState<number | null>(null);
  const inFlight = useRef(false);

  const check = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setChecking(true);
    setSecondsUntilRetry(null);
    try {
      countRetryCheck();
      await probeApiHealth();
    } finally {
      inFlight.current = false;
      setChecking(false);
      setLastCheckedAt(new Date());
    }
  }, []);

  // Clear the countdown once the connection is back.
  useEffect(() => {
    if (!isDown) setSecondsUntilRetry(null);
  }, [isDown]);

  // Countdown to the next automatic check.
  useEffect(() => {
    if (!isDown || isOffline || checking) return;
    const wait = getRetryWaitSeconds();
    setSecondsUntilRetry(wait);
    const startedAt = Date.now();
    const timer = window.setInterval(() => {
      const left = wait - Math.floor((Date.now() - startedAt) / 1000);
      if (left <= 0) {
        window.clearInterval(timer);
        void check();
      } else {
        setSecondsUntilRetry(left);
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [isDown, isOffline, checking, lastCheckedAt, check]);

  // The user returned to the tab: check right away.
  useEffect(() => {
    if (!isDown) return;
    const onVisible = () => {
      if (document.visibilityState === "visible" && navigator.onLine) void check();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [isDown, check]);

  return {
    isDown,
    problem: isOffline ? "offline" : "server",
    checking,
    secondsUntilRetry: isOffline ? null : secondsUntilRetry,
    lastCheckedAt,
    retryNow: check,
  };
}
