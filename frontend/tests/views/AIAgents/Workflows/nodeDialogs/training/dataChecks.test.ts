import { describe, expect, it } from "vitest";
import {
  changedChecks,
  checkAction,
  checksSummary,
  hasLimitErrors,
  limitError,
} from "@/views/AIAgents/Workflows/nodeDialogs/training/dataChecks";

describe("data check settings", () => {
  it("shows the defaults for a node that has none", () => {
    expect(checksSummary({})).toBe("4 stop the run · 3 warn");
    expect(checkAction({}, "rows")).toBe("stop");
    expect(checkAction({ rows: { action: "never" as never } }, "rows")).toBe("stop");
  });

  it("saves only what differs from the defaults, so opening a node changes nothing", () => {
    expect(changedChecks({})).toBeUndefined();
    expect(changedChecks({ rows: { action: "stop", limit: 50 }, shift: { action: "warn" } })).toBeUndefined();
    expect(changedChecks({ rows: { action: "warn", limit: 50 }, missing: { limit: 25 }, dateColumn: "day" })).toEqual({
      rows: { action: "warn" },
      missing: { limit: 25 },
      dateColumn: "day",
    });
  });

  it("drops the date column with its check", () => {
    expect(changedChecks({ newDates: { action: "off" }, dateColumn: "day" })).toEqual({ newDates: { action: "off" } });
  });

  it("names a limit that can't be used, unless its check is off", () => {
    expect(limitError({ rows: { limit: 0 } }, "rows")).toBe("Enter a number above 0.");
    expect(limitError({ rows: { limit: 140 } }, "rows")).toBe("Enter 100 or less.");
    expect(limitError({ shift: { limit: 140 } }, "shift")).toBeNull();
    expect(hasLimitErrors({ rows: { limit: -1 } })).toBe(true);
    expect(hasLimitErrors({ rows: { limit: -1, action: "off" } })).toBe(false);
  });
});
