/**
 * Who created a model or version is never shown as a blank.
 */
import { describe, it, expect } from "vitest";
import { modelUserLabel, versionCreatorLabel } from "@/views/MLModels/helpers/createdBy";

const USER = "00000000-0000-4000-8000-000000000001";

const version = (over: Partial<Parameters<typeof versionCreatorLabel>[0]> = {}) => ({
  created_by: null,
  created_by_name: null,
  source: "training" as const,
  pipeline_run_id: null,
  created_at: "2026-12-17T10:00:00Z",
  ...over,
});

describe("versionCreatorLabel", () => {
  it("shows the creator's name", () => {
    expect(versionCreatorLabel(version({ created_by: USER, created_by_name: "ana" }))).toBe("ana");
  });

  it("says Unknown for a creator that can't be found", () => {
    expect(versionCreatorLabel(version({ created_by: USER }))).toBe("Unknown");
  });

  it("marks versions from before creators were recorded", () => {
    expect(versionCreatorLabel(version({ source: "migration" }))).toBe("Unknown (before Dec 2026)");
    expect(versionCreatorLabel(version({ created_at: "2026-12-01T10:00:00Z" }))).toBe("Unknown (before Dec 2026)");
  });

  it("says Scheduled run for a pipeline version with no creator", () => {
    expect(versionCreatorLabel(version({ pipeline_run_id: "00000000-0000-4000-8000-0000000000f1" }))).toBe(
      "Scheduled run",
    );
  });

  it("says Unknown for any other version with no creator", () => {
    expect(versionCreatorLabel(version())).toBe("Unknown");
  });
});

describe("modelUserLabel", () => {
  const model = { created_at: "2026-11-20T10:00:00Z", updated_at: "2026-12-17T10:00:00Z" };

  it("shows the user's name", () => {
    expect(modelUserLabel(model, USER, "ben", "updated")).toBe("ben");
  });

  it("marks a blank creator on a model made before recording", () => {
    expect(modelUserLabel(model, null, null, "created")).toBe("Unknown (before Dec 2026)");
  });

  it("says Unknown for a blank editor after recording started", () => {
    expect(modelUserLabel(model, null, null, "updated")).toBe("Unknown");
  });
});
