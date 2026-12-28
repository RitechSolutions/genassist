import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type ServerStatusModule = typeof import("@/config/serverStatus");
let server: ServerStatusModule;

beforeEach(async () => {
  vi.useFakeTimers();
  vi.resetModules();
  server = await import("@/config/serverStatus");
});

afterEach(() => vi.useRealTimers());

describe("retry waits", () => {
  it("grow from 5 to 10, 20 and then 30 seconds while the server stays down", () => {
    server.setServerDown();
    const waits = Array.from({ length: 5 }, () => {
      const wait = server.getRetryWaitSeconds();
      server.countRetryCheck();
      server.setServerDown(); // the check failed
      return wait;
    });
    expect(waits).toEqual([5, 10, 20, 30, 30]);
  });

  it("keep growing when the server drops again right after a successful check", () => {
    const waits: number[] = [];
    for (let i = 0; i < 4; i += 1) {
      server.setServerDown();
      waits.push(server.getRetryWaitSeconds());
      server.countRetryCheck();
      server.setServerUp();
      vi.advanceTimersByTime(3000);
    }
    expect(waits).toEqual([5, 10, 20, 30]);
  });

  it("start over once the connection has held", () => {
    server.setServerDown();
    server.countRetryCheck();
    server.setServerUp();
    vi.advanceTimersByTime(server.STABLE_CONNECTION_MS);
    server.setServerUp(); // ordinary successful requests don't restart the clock
    server.setServerDown();
    expect(server.getRetryWaitSeconds()).toBe(5);
    expect(server.isRelapse()).toBe(false);
  });
});

describe("isRelapse", () => {
  it("is true only for an outage that follows a recent recovery", () => {
    server.setServerDown();
    server.setServerUp();
    expect(server.isRelapse()).toBe(false);

    vi.advanceTimersByTime(3000);
    server.setServerDown();
    server.setServerUp();
    expect(server.isRelapse()).toBe(true);
  });
});
