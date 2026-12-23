import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  SEARCH_REFETCH_INTERVAL_MS,
  createSearchRefetchGate,
} from "@/views/Transcripts/helpers/searchRefetchGate";

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function fakeClock(start = 0) {
  let time = start;
  return { now: () => time, set: (value: number) => (time = value) };
}

const flush = () => new Promise((done) => setTimeout(done, 0));

describe("createSearchRefetchGate", () => {
  it("starts the first refetch", async () => {
    const gate = createSearchRefetchGate({ clock: fakeClock().now });
    const refetch = vi.fn(() => Promise.resolve());

    expect(gate.tryStart(refetch)).toBe(true);
    await flush();
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("skips while a refetch is still running, even after the interval", async () => {
    const clock = fakeClock();
    const gate = createSearchRefetchGate({ clock: clock.now });
    const running = deferred();
    const refetch = vi.fn(() => running.promise);

    gate.tryStart(refetch);
    clock.set(SEARCH_REFETCH_INTERVAL_MS + 1);

    expect(gate.tryStart(refetch)).toBe(false);
    await flush();
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("waits the interval from when the last refetch finished", async () => {
    const clock = fakeClock();
    const gate = createSearchRefetchGate({ clock: clock.now });
    const running = deferred();
    const refetch = vi.fn(() => running.promise);

    gate.tryStart(refetch);
    clock.set(40_000);
    running.resolve();
    await flush();

    clock.set(40_000 + SEARCH_REFETCH_INTERVAL_MS - 1);
    expect(gate.tryStart(refetch)).toBe(false);
    clock.set(40_000 + SEARCH_REFETCH_INTERVAL_MS);
    expect(gate.tryStart(refetch)).toBe(true);
  });

  it("waits the interval after a search the page started itself", () => {
    const clock = fakeClock(5_000);
    const gate = createSearchRefetchGate({ clock: clock.now });
    const refetch = vi.fn(() => Promise.resolve());

    gate.markStarted();

    expect(gate.tryStart(refetch)).toBe(false);
    clock.set(5_000 + SEARCH_REFETCH_INTERVAL_MS);
    expect(gate.tryStart(refetch)).toBe(true);
  });

  it("opens again after a refetch that throws", async () => {
    const clock = fakeClock();
    const gate = createSearchRefetchGate({ clock: clock.now });
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const throwing = vi.fn((): Promise<unknown> => {
      throw new Error("boom");
    });

    gate.tryStart(throwing);
    await flush();
    clock.set(SEARCH_REFETCH_INTERVAL_MS);

    expect(gate.tryStart(vi.fn(() => Promise.resolve()))).toBe(true);
    expect(consoleError).toHaveBeenCalled();
    consoleError.mockRestore();
  });
});

describe("createSearchRefetchGate pending refetch", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("runs a skipped refetch once the interval is over", async () => {
    const gate = createSearchRefetchGate();
    const refetch = vi.fn(() => Promise.resolve());
    gate.markStarted();

    expect(gate.tryStart(refetch)).toBe(false);
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS - 1);
    expect(refetch).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("keeps a single pending refetch for several skips", async () => {
    const gate = createSearchRefetchGate();
    const earlier = vi.fn(() => Promise.resolve());
    const latest = vi.fn(() => Promise.resolve());
    gate.markStarted();

    gate.tryStart(earlier);
    gate.tryStart(earlier);
    gate.tryStart(latest);
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS * 3);

    expect(earlier).not.toHaveBeenCalled();
    expect(latest).toHaveBeenCalledTimes(1);
  });

  it("waits for a running refetch to finish, then the interval", async () => {
    const gate = createSearchRefetchGate();
    const running = deferred();
    const pending = vi.fn(() => Promise.resolve());

    gate.tryStart(() => running.promise);
    expect(gate.tryStart(pending)).toBe(false);
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS * 2);
    expect(pending).not.toHaveBeenCalled();

    running.resolve();
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS - 1);
    expect(pending).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(pending).toHaveBeenCalledTimes(1);
  });

  it("drops the pending timer when a refetch starts after the wait on its own", async () => {
    const gate = createSearchRefetchGate();
    const pending = vi.fn(() => Promise.resolve());
    const later = vi.fn(() => Promise.resolve());
    gate.markStarted();

    gate.tryStart(pending);
    vi.setSystemTime(Date.now() + SEARCH_REFETCH_INTERVAL_MS);
    expect(gate.tryStart(later)).toBe(true);
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS * 2);

    expect(later).toHaveBeenCalledTimes(1);
    expect(pending).not.toHaveBeenCalled();
  });

  it("sets the timer again when it fires before the wait is over", async () => {
    let clockLagMs = 0;
    const gate = createSearchRefetchGate({ clock: () => Date.now() - clockLagMs });
    const refetch = vi.fn(() => Promise.resolve());
    gate.markStarted();

    gate.tryStart(refetch);
    clockLagMs = 1;
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS);
    expect(refetch).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("drops the pending refetch when cancelled", async () => {
    const gate = createSearchRefetchGate();
    const refetch = vi.fn(() => Promise.resolve());
    gate.markStarted();

    gate.tryStart(refetch);
    gate.cancelPending();
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS * 2);

    expect(refetch).not.toHaveBeenCalled();
  });

  it("drops the pending refetch when cancelled while one is running", async () => {
    const gate = createSearchRefetchGate();
    const running = deferred();
    const pending = vi.fn(() => Promise.resolve());

    gate.tryStart(() => running.promise);
    gate.tryStart(pending);
    gate.cancelPending();
    running.resolve();
    await vi.advanceTimersByTimeAsync(SEARCH_REFETCH_INTERVAL_MS * 2);

    expect(pending).not.toHaveBeenCalled();
  });
});
