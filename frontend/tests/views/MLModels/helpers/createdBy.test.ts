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
  const model = (over: Partial<Parameters<typeof modelUserLabel>[0]> = {}) => ({
    created_at: "2026-11-20T10:00:00Z",
    updated_at: "2026-12-17T10:00:00Z",
    created_by: null,
    created_by_name: null,
    updated_by: null,
    updated_by_name: null,
    ...over,
  });

  it("shows the user's name", () => {
    expect(modelUserLabel(model({ updated_by: USER, updated_by_name: "ben" }), "updated")).toBe("ben");
  });

  it("marks a blank creator on a model made before recording", () => {
    expect(modelUserLabel(model(), "created")).toBe("Unknown (before Dec 2026)");
  });

  it("says Unknown for a blank editor after recording started", () => {
    expect(modelUserLabel(model({ created_by: USER, created_by_name: "ann" }), "updated")).toBe("Unknown");
  });

  it("names the creator as last editor of a model nobody has changed since", () => {
    const fresh = model({
      created_at: "2026-12-18T12:27:32.529068Z",
      updated_at: "2026-12-18T12:27:32.529069Z",
      created_by: USER,
      created_by_name: "ann",
    });
    expect(modelUserLabel(fresh, "updated")).toBe("ann");
  });

  it("keeps a recorded last editor on a model nobody has changed since", () => {
    const fresh = model({
      created_at: "2026-12-18T12:27:32Z",
      updated_at: "2026-12-18T12:27:32Z",
      created_by: USER,
      created_by_name: "ann",
      updated_by: USER,
      updated_by_name: "ben",
    });
    expect(modelUserLabel(fresh, "updated")).toBe("ben");
  });
});
