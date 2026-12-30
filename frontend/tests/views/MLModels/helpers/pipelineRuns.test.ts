import { describe, expect, it } from "vitest";
import {
  CRON_PRESETS,
  describeCron,
  formatFileSize,
  formatRunDuration,
  hasActiveRun,
  isRunActive,
  isRunDefaultPipeline,
  isRunFullyPromoted,
  isRunPromoted,
  isRunWaitingForPromote,
  isValidCron,
  runModelFileId,
  runModelFilePath,
  runDataChecks,
  runQualityGate,
  runStatusMeta,
  isForbidden,
  promoteAccess,
} from "@/views/MLModels/helpers/pipelineRuns";
import { PipelineRun } from "@/interfaces/ml-model-pipeline.interface";

const run = (status: PipelineRun["status"]): PipelineRun =>
  ({ id: status, model_id: "m", pipeline_config_id: "c", workflow_id: "w", status }) as PipelineRun;

describe("isRunActive", () => {
  it("is true only for pending and running", () => {
    expect(isRunActive("pending")).toBe(true);
    expect(isRunActive("running")).toBe(true);
    expect(isRunActive("completed")).toBe(false);
    expect(isRunActive("failed")).toBe(false);
    expect(isRunActive("cancelled")).toBe(false);
  });

  it("handles missing values", () => {
    expect(isRunActive(null)).toBe(false);
    expect(isRunActive(undefined)).toBe(false);
  });
});

describe("hasActiveRun", () => {
  it("detects a single in-flight run among finished ones", () => {
    expect(hasActiveRun([run("completed"), run("failed"), run("running")])).toBe(true);
    expect(hasActiveRun([run("completed"), run("failed")])).toBe(false);
    expect(hasActiveRun([])).toBe(false);
  });
});

describe("runStatusMeta", () => {
  it("marks only the in-flight statuses as spinning", () => {
    expect(runStatusMeta("running").spinning).toBe(true);
    expect(runStatusMeta("pending").spinning).toBe(true);
    expect(runStatusMeta("completed").spinning).toBe(false);
  });

  it("falls back to the raw status for unknown values", () => {
    expect(runStatusMeta("weird").label).toBe("weird");
    expect(runStatusMeta("weird").spinning).toBe(false);
  });
});

describe("formatRunDuration", () => {
  const start = "2026-01-01T00:00:00.000Z";
  const plus = (seconds: number) =>
    new Date(new Date(start).getTime() + seconds * 1000).toISOString();

  it("keeps sub-minute runs in seconds instead of rounding to 0 min", () => {
    expect(formatRunDuration(start, plus(8))).toBe("8s");
    expect(formatRunDuration(start, plus(59))).toBe("59s");
  });

  it("formats minutes with a seconds remainder", () => {
    expect(formatRunDuration(start, plus(60))).toBe("1m");
    expect(formatRunDuration(start, plus(192))).toBe("3m 12s");
  });

  it("formats hours", () => {
    expect(formatRunDuration(start, plus(3600 + 240))).toBe("1h 4m");
  });

  it("returns null when a timestamp is missing or the range is inverted", () => {
    expect(formatRunDuration(null, plus(10))).toBeNull();
    expect(formatRunDuration(start, undefined)).toBeNull();
    expect(formatRunDuration(plus(10), start)).toBeNull();
  });
});

describe("formatFileSize", () => {
  it("formats bytes through gigabytes", () => {
    expect(formatFileSize(512)).toBe("512 B");
    expect(formatFileSize(2048)).toBe("2.0 KB");
    expect(formatFileSize(5 * 1024 * 1024)).toBe("5.0 MB");
    expect(formatFileSize(20 * 1024 * 1024)).toBe("20 MB");
  });

  it("returns null for missing sizes", () => {
    expect(formatFileSize(null)).toBeNull();
    expect(formatFileSize(undefined)).toBeNull();
  });
});

describe("isValidCron", () => {
  it("treats an empty expression as valid (manual runs only)", () => {
    expect(isValidCron("")).toBe(true);
    expect(isValidCron("   ")).toBe(true);
  });

  it("accepts standard 5-field expressions", () => {
    expect(isValidCron("* * * * *")).toBe(true);
    expect(isValidCron("0 0 * * *")).toBe(true);
    expect(isValidCron("*/15 0-6 1,15 * 1-5")).toBe(true);
  });

  it("rejects the wrong number of fields or unsupported syntax", () => {
    expect(isValidCron("* * * *")).toBe(false);
    expect(isValidCron("* * * * * *")).toBe(false);
    expect(isValidCron("every minute")).toBe(false);
  });
});

describe("describeCron", () => {
  it("describes every shipped preset", () => {
    expect(describeCron("0 * * * *")).toBe("Every hour at :00");
    expect(describeCron("0 0 * * *")).toBe("Every day at 00:00");
    expect(describeCron("0 0 * * 1")).toBe("Every Monday at 00:00");
    expect(describeCron("0 0 1 * *")).toBe("Monthly on day 1 at 00:00");
  });

  it("keeps every preset (other than manual) describable", () => {
    for (const preset of CRON_PRESETS.filter((p) => p.value)) {
      expect(describeCron(preset.value)).not.toBeNull();
    }
  });

  it("describes step expressions", () => {
    expect(describeCron("*/15 * * * *")).toBe("Every 15 minutes");
    expect(describeCron("30 */6 * * *")).toBe("Every 6 hours at :30");
  });

  it("pads times and wraps day-of-week 7 back to Sunday", () => {
    expect(describeCron("5 9 * * *")).toBe("Every day at 09:05");
    expect(describeCron("0 0 * * 7")).toBe("Every Sunday at 00:00");
  });

  it("returns null for empty, invalid or non-describable expressions", () => {
    expect(describeCron("")).toBeNull();
    expect(describeCron("nonsense")).toBeNull();
    expect(describeCron("0 0 * *")).toBeNull();
    // Valid cron, but a list of weekdays is beyond the phrases we generate.
    expect(describeCron("0 3 * * 1-5")).toBeNull();
  });
});

describe("runModelFilePath", () => {
  const withOutput = (output: unknown): PipelineRun =>
    ({ ...run("completed"), execution_output: { output } }) as PipelineRun;

  it("reads the model file the workflow produced", () => {
    expect(runModelFilePath(withOutput({ model_file_path: "/train/a.pkl" }))).toBe(
      "/train/a.pkl"
    );
  });

  it("returns null when the run produced no usable path", () => {
    expect(runModelFilePath(run("completed"))).toBeNull();
    expect(runModelFilePath(withOutput(null))).toBeNull();
    expect(runModelFilePath(withOutput("done"))).toBeNull();
    expect(runModelFilePath(withOutput({}))).toBeNull();
    expect(runModelFilePath(withOutput({ model_file_path: "" }))).toBeNull();
    expect(runModelFilePath(withOutput({ model_file_path: 7 }))).toBeNull();
  });
});

describe("runModelFileId", () => {
  const withOutput = (output: unknown): PipelineRun =>
    ({ ...run("completed"), execution_output: { output } }) as PipelineRun;

  it("reads the uploaded file id the run recorded", () => {
    expect(runModelFileId(withOutput({ pkl_file_id: "f-a" }))).toBe("f-a");
  });

  it("returns null for runs that recorded no id", () => {
    expect(runModelFileId(withOutput({ model_file_path: "/train/a.pkl" }))).toBeNull();
    expect(runModelFileId(withOutput({ pkl_file_id: null }))).toBeNull();
    expect(runModelFileId(run("completed"))).toBeNull();
  });
});

describe("isRunPromoted", () => {
  const producing = (path: string, fileId?: string | null): PipelineRun =>
    ({
      ...run("completed"),
      execution_output: { output: { model_file_path: path, pkl_file_id: fileId } },
    }) as PipelineRun;

  it("is true when the model serves the file id this run uploaded", () => {
    // Promote clears the model's local path, so only the id can match.
    expect(isRunPromoted(producing("/train/a.pkl", "f-a"), { pkl_file: null, pkl_file_id: "f-a" })).toBe(true);
  });

  it("is false when the model serves another upload, even at the same path", () => {
    expect(
      isRunPromoted(producing("/train/a.pkl", "f-a"), { pkl_file: "/train/a.pkl", pkl_file_id: "f-b" })
    ).toBe(false);
    expect(isRunPromoted(producing("/train/a.pkl", "f-a"), { pkl_file: "/train/a.pkl", pkl_file_id: null })).toBe(false);
  });

  it("matches by path for runs that recorded no file id", () => {
    expect(isRunPromoted(producing("/train/a.pkl"), { pkl_file: "/train/a.pkl" })).toBe(true);
    expect(isRunPromoted(producing("/train/a.pkl", null), { pkl_file: "/train/a.pkl", pkl_file_id: "f-b" })).toBe(true);
  });

  it("is false for a different or missing file on either side", () => {
    expect(isRunPromoted(producing("/train/a.pkl"), { pkl_file: "/train/b.pkl" })).toBe(false);
    expect(isRunPromoted(producing("/train/a.pkl"), { pkl_file: null })).toBe(false);
    expect(isRunPromoted(producing("/train/a.pkl"), null)).toBe(false);
    expect(isRunPromoted(run("completed"), { pkl_file: "/train/a.pkl", pkl_file_id: "f-a" })).toBe(false);
  });
});

describe("promotion state", () => {
  const makeRun = (configId: string, producedFile?: string, fileId?: string): PipelineRun =>
    ({
      ...run("completed"),
      pipeline_config_id: configId,
      execution_output: producedFile
        ? { output: { model_file_path: producedFile, pkl_file_id: fileId } }
        : undefined,
    }) as PipelineRun;

  it("flags runs that used the default pipeline config", () => {
    expect(isRunDefaultPipeline(makeRun("c1"), "c1")).toBe(true);
    expect(isRunDefaultPipeline(makeRun("c1"), "c2")).toBe(false);
    expect(isRunDefaultPipeline(makeRun("c1"), null)).toBe(false);
  });

  it("treats a file-producing run as fully promoted only when both changes landed", () => {
    const withFile = makeRun("c1", "/train/a.pkl");
    expect(isRunFullyPromoted(withFile, { pkl_file: "/train/a.pkl" }, "c1")).toBe(true);
    // Default pipeline, but the model still points at an older file.
    expect(isRunFullyPromoted(withFile, { pkl_file: "/train/old.pkl" }, "c1")).toBe(false);
    // Active file, but the default has since moved to another pipeline.
    expect(isRunFullyPromoted(withFile, { pkl_file: "/train/a.pkl" }, "c2")).toBe(false);
  });

  it("uses the uploaded file id for runs that recorded one", () => {
    const withId = makeRun("c1", "/train/a.pkl", "f-a");
    expect(isRunFullyPromoted(withId, { pkl_file: null, pkl_file_id: "f-a" }, "c1")).toBe(true);
    expect(isRunFullyPromoted(withId, { pkl_file: null, pkl_file_id: "f-b" }, "c1")).toBe(false);
  });

  it("treats a run with no model file as fully promoted once its pipeline is default", () => {
    const noFile = makeRun("c1");
    expect(isRunFullyPromoted(noFile, null, "c1")).toBe(true);
    expect(isRunFullyPromoted(noFile, null, "c2")).toBe(false);
  });
});

describe("promoteAccess (GEN-91)", () => {
  it("keeps Promote on until the server answers, or if it can't", () => {
    expect(promoteAccess(undefined)).toEqual({ allowed: true });
    expect(promoteAccess(null)).toEqual({ allowed: true });
  });

  it("follows the server's answer", () => {
    expect(promoteAccess({ allowed: true, requires: "promote:ml_model" }).allowed).toBe(true);
    const refused = promoteAccess({ allowed: false, requires: "promote:ml_model" });
    expect(refused.allowed).toBe(false);
    expect(refused.reason).toMatch(/Promote permission/);
    expect(promoteAccess({ allowed: false, requires: "update:ml_model" }).reason).toMatch(/edit ML models/);
  });
});

describe("isForbidden (GEN-91)", () => {
  it("is true only for a 403", () => {
    expect(isForbidden({ response: { status: 403 } })).toBe(true);
    expect(isForbidden({ response: { status: 400 } })).toBe(false);
    expect(isForbidden(new Error("network"))).toBe(false);
  });
});

describe("isRunWaitingForPromote", () => {
  const version = (stage: "active" | "candidate" | "retired", pipeline_run_id: string | null = "completed") => ({
    stage,
    pipeline_run_id,
  });

  it("is true while the completed run's candidate is open", () => {
    expect(isRunWaitingForPromote(run("completed"), [version("active", null), version("candidate")])).toBe(true);
  });

  it("is false once the candidate is promoted or retired", () => {
    expect(isRunWaitingForPromote(run("completed"), [version("active")])).toBe(false);
    expect(isRunWaitingForPromote(run("completed"), [version("retired")])).toBe(false);
  });

  it("is false for a run that didn't complete, even if its candidate was left open", () => {
    expect(isRunWaitingForPromote(run("failed"), [version("candidate", "failed")])).toBe(false);
    expect(isRunWaitingForPromote(run("running"), [version("candidate", "running")])).toBe(false);
  });

  it("ignores candidates of other runs and of no run", () => {
    expect(
      isRunWaitingForPromote(run("completed"), [version("candidate", "other"), version("candidate", null)])
    ).toBe(false);
  });

  it("is true when one of the run's two versions is still open", () => {
    expect(isRunWaitingForPromote(run("completed"), [version("active"), version("candidate")])).toBe(true);
  });

  it("is false while the versions aren't loaded", () => {
    expect(isRunWaitingForPromote(run("completed"), undefined)).toBe(false);
  });
});

describe("runQualityGate", () => {
  const withOutput = (output: unknown): PipelineRun =>
    ({ ...run("completed"), execution_output: { output } }) as PipelineRun;

  it("reads the gate's decision and reason from the run's output", () => {
    const gate = { decision: "kept_live", reason: "It did not beat the live version.", metric: "rmse" };
    expect(runQualityGate(withOutput({ quality_gate: gate }))).toEqual({
      decision: "kept_live",
      reason: "It did not beat the live version.",
    });
    expect(runQualityGate(withOutput({ quality_gate: { decision: "promoted" } }))).toEqual({
      decision: "promoted",
      reason: "",
    });
  });

  it("reads Train Model's own output when other nodes follow it", () => {
    const followed = {
      ...run("completed"),
      execution_output: {
        output: "Done",
        state: {
          nodeExecutionStatus: {
            chat: { type: "chatOutputNode", output: "Done" },
            train: { type: "trainModelNode", output: { quality_gate: { decision: "promoted", reason: "Beat both." } } },
          },
        },
      },
    } as PipelineRun;
    expect(runQualityGate(followed)).toEqual({ decision: "promoted", reason: "Beat both." });
  });

  it("is null for a run the gate didn't check or an unknown decision", () => {
    expect(runQualityGate(run("completed"))).toBeNull();
    expect(runQualityGate(withOutput({ metrics: {} }))).toBeNull();
    expect(runQualityGate(withOutput("text"))).toBeNull();
    expect(runQualityGate(withOutput({ quality_gate: { decision: "maybe" } }))).toBeNull();
  });
});

describe("runDataChecks", () => {
  const run = (results: unknown) =>
    ({
      execution_output: { state: { nodeExecutionStatus: { n: { output: null, data_checks: { results } }, other: { output: null } } } },
    }) as unknown as PipelineRun;

  it("gives what was found, what stopped the run first", () => {
    const warn = { check: "missing", action: "warn", message: "More.", expected: "below 10%", found: "30%" };
    const stop = { check: "rows", action: "stop", message: "Fewer.", expected: "at least 5 rows", found: "1 rows" };
    expect(runDataChecks(run([warn, stop]))).toEqual([
      { check: "rows", stopped: true, message: "Fewer.", expected: "at least 5 rows", found: "1 rows" },
      { check: "missing", stopped: false, message: "More.", expected: "below 10%", found: "30%" },
    ]);
  });

  it("gives nothing for a run with no findings or no checks", () => {
    expect(runDataChecks(run([]))).toBeNull();
    expect(runDataChecks(run("x"))).toBeNull();
    expect(runDataChecks({} as PipelineRun)).toBeNull();
  });
});
