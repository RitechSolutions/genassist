import { PipelineRun } from "@/interfaces/ml-model-pipeline.interface";
import type { MLModelVersion } from "@/services/mlModels";

export type PipelineRunStatus = PipelineRun["status"];

export const PROMOTE_REFUSED_MESSAGE =
  "Putting a model live needs the Promote permission for ML models. Ask an admin to add it to your role.";

/** True for a 403: the server refused the user, e.g. without the promote permission. */
export function isForbidden(error: unknown): boolean {
  return (error as { response?: { status?: unknown } } | null)?.response?.status === 403;
}

export interface PromoteAccess {
  allowed: boolean;
  /** Why Promote is off, for its tooltip. */
  reason?: string;
}

/**
 * Whether Promote is offered (GEN-91), from the server's answer: only admins
 * can read the feature switch, so the server decides. Until it answers, or if
 * it can't, Promote stays on and the server still checks the request.
 */
export function promoteAccess(access: { allowed: boolean; requires: string } | null | undefined): PromoteAccess {
  if (!access || access.allowed) return { allowed: true };
  return {
    allowed: false,
    reason:
      access.requires === "promote:ml_model"
        ? PROMOTE_REFUSED_MESSAGE
        : "Putting a model live needs permission to edit ML models.",
  };
}

/** Statuses that are still moving, so the detail page keeps polling for them. */
const ACTIVE_STATUSES = new Set<string>(["pending", "running"]);

export function isRunActive(status: string | null | undefined): boolean {
  return !!status && ACTIVE_STATUSES.has(status);
}

export function hasActiveRun(runs: PipelineRun[]): boolean {
  return runs.some((run) => isRunActive(run.status));
}

export interface RunStatusMeta {
  label: string;
  /** Tailwind classes for the badge, mirroring the status colors used elsewhere. */
  className: string;
  spinning: boolean;
}

const STATUS_META: Record<string, RunStatusMeta> = {
  completed: {
    label: "Completed",
    className:
      "border-transparent bg-green-100 text-green-800 dark:bg-green-500/20 dark:text-green-400",
    spinning: false,
  },
  running: {
    label: "Running",
    className:
      "border-transparent bg-blue-100 text-blue-800 dark:bg-blue-500/20 dark:text-blue-400",
    spinning: true,
  },
  pending: {
    label: "Pending",
    className:
      "border-transparent bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-400",
    spinning: true,
  },
  failed: {
    label: "Failed",
    className:
      "border-transparent bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-400",
    spinning: false,
  },
  cancelled: {
    label: "Cancelled",
    className: "border-border bg-muted text-muted-foreground",
    spinning: false,
  },
};

export function runStatusMeta(status: string): RunStatusMeta {
  return (
    STATUS_META[status] ?? {
      label: status,
      className: "border-border bg-muted text-muted-foreground",
      spinning: false,
    }
  );
}

/**
 * Elapsed time between two timestamps as a compact "1h 4m" / "3m 12s" / "8s"
 * label. The previous implementation rounded to whole minutes, so every run
 * under 30 seconds read as "0 min".
 */
export function formatRunDuration(
  startedAt: string | null | undefined,
  completedAt: string | null | undefined
): string | null {
  if (!startedAt || !completedAt) return null;
  const start = new Date(startedAt).getTime();
  const end = new Date(completedAt).getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return null;

  const totalSeconds = Math.round((end - start) / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;

  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

/** Compact byte size for artifact rows (e.g. "1.4 MB"). */
export function formatFileSize(bytes: number | null | undefined): string | null {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return null;
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[unitIndex]}`;
}

/**
 * A standard 5-field cron expression. Empty is treated as valid — it means
 * "manual runs only".
 */
export function isValidCron(cron: string): boolean {
  if (!cron.trim()) return true;
  const field = String.raw`((\*|\d+)(-\d+)?)(\/\d+)?(,((\*|\d+)(-\d+)?)(\/\d+)?)*`;
  return new RegExp(`^${field}(\\s+${field}){4}$`).test(cron.trim());
}

/** Value used by the "custom cron" option in the schedule picker. */
export const CUSTOM_CRON = "custom";

/**
 * The schedules people actually pick, so configuring a nightly retrain does not
 * require knowing cron syntax. An empty expression means "manual runs only".
 */
export const CRON_PRESETS: ReadonlyArray<{
  value: string;
  label: string;
  hint: string;
}> = [
  { value: "", label: "Manual only", hint: "Run this pipeline on demand" },
  { value: "0 * * * *", label: "Hourly", hint: "At the top of every hour" },
  { value: "0 0 * * *", label: "Daily", hint: "Every day at 00:00" },
  { value: "0 0 * * 1", label: "Weekly", hint: "Every Monday at 00:00" },
  { value: "0 0 1 * *", label: "Monthly", hint: "On the 1st at 00:00" },
];

const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

const pad = (value: number): string => String(value).padStart(2, "0");
const isWildcard = (field: string): boolean => field === "*";
const asNumber = (field: string): number | null =>
  /^\d+$/.test(field) ? Number(field) : null;
const asStep = (field: string): number | null => {
  const match = /^\*\/(\d+)$/.exec(field);
  return match ? Number(match[1]) : null;
};

/**
 * Plain-English summary of the common cron shapes, so the picker can confirm
 * what a custom expression actually does. Returns null for expressions that are
 * invalid or too complex to describe (callers show a generic label instead).
 */
export function describeCron(cron: string): string | null {
  const trimmed = cron.trim();
  if (!trimmed || !isValidCron(trimmed)) return null;

  const [minute, hour, dayOfMonth, month, dayOfWeek] = trimmed.split(/\s+/);
  if (!isWildcard(month)) return null;

  const minuteStep = asStep(minute);
  if (
    minuteStep &&
    isWildcard(hour) &&
    isWildcard(dayOfMonth) &&
    isWildcard(dayOfWeek)
  ) {
    return `Every ${minuteStep} minutes`;
  }

  const minuteValue = asNumber(minute);
  if (minuteValue === null) return null;

  const hourStep = asStep(hour);
  if (hourStep && isWildcard(dayOfMonth) && isWildcard(dayOfWeek)) {
    return `Every ${hourStep} hours at :${pad(minuteValue)}`;
  }

  if (isWildcard(hour)) {
    return isWildcard(dayOfMonth) && isWildcard(dayOfWeek)
      ? `Every hour at :${pad(minuteValue)}`
      : null;
  }

  const hourValue = asNumber(hour);
  if (hourValue === null) return null;
  const time = `${pad(hourValue)}:${pad(minuteValue)}`;

  const weekday = asNumber(dayOfWeek);
  if (weekday !== null && isWildcard(dayOfMonth)) {
    return `Every ${WEEKDAYS[weekday % 7]} at ${time}`;
  }

  const monthDay = asNumber(dayOfMonth);
  if (monthDay !== null && isWildcard(dayOfWeek)) {
    return `Monthly on day ${monthDay} at ${time}`;
  }

  if (isWildcard(dayOfMonth) && isWildcard(dayOfWeek)) {
    return `Every day at ${time}`;
  }
  return null;
}

function runOutputString(run: PipelineRun, key: string): string | null {
  const output = (run.execution_output as { output?: unknown } | undefined)?.output;
  if (!output || typeof output !== "object") return null;
  const value = (output as Record<string, unknown>)[key];
  return typeof value === "string" && value.length > 0 ? value : null;
}

/**
 * The model file a run produced, read out of the workflow's final output. Newer
 * runs give it relative to the data volume; older runs recorded the server path.
 */
export function runModelFilePath(run: PipelineRun): string | null {
  return runOutputString(run, "model_file_path");
}

/**
 * The File Manager id of the model file a run uploaded. Promotion points the
 * model at this id (see the backend's `promote_run`). Runs from before file ids
 * were recorded have none.
 */
export function runModelFileId(run: PipelineRun): string | null {
  return runOutputString(run, "pkl_file_id");
}

/** What the quality gate decided for a scheduled run (GEN-86), as the backend saved it. */
export interface RunQualityGate {
  decision: "promoted" | "kept_live";
  reason: string;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === "object" && !Array.isArray(value);

/**
 * The quality gate's decision for a run, or null for a run the gate didn't
 * check (a manual run, or the switch was off). It is in the run's final output,
 * or, when nodes follow Train Model, in that node's own output.
 */
export function runQualityGate(run: PipelineRun): RunQualityGate | null {
  const executionOutput = run.execution_output as
    | { output?: unknown; state?: { nodeExecutionStatus?: unknown } }
    | undefined;
  const output = executionOutput?.output;
  let gate: unknown = isRecord(output) ? output.quality_gate : undefined;
  if (!isRecord(gate)) {
    const statuses = executionOutput?.state?.nodeExecutionStatus;
    const trainModel = isRecord(statuses)
      ? Object.values(statuses).find(
          (entry) =>
            isRecord(entry) &&
            entry.type === "trainModelNode" &&
            isRecord(entry.output) &&
            isRecord(entry.output.quality_gate)
        )
      : undefined;
    gate = isRecord(trainModel) && isRecord(trainModel.output) ? trainModel.output.quality_gate : undefined;
  }
  if (!isRecord(gate)) return null;
  const { decision, reason } = gate;
  if (decision !== "promoted" && decision !== "kept_live") return null;
  return { decision, reason: typeof reason === "string" ? reason : "" };
}

/** One data check that found something in a run's training data. */
export interface RunDataCheck {
  check: string;
  stopped: boolean;
  message: string;
  expected: string;
  found: string;
}

/**
 * What the checks on a run's training data found, the ones that stopped it
 * first, or null when they found nothing or didn't run.
 */
export function runDataChecks(run: PipelineRun): RunDataCheck[] | null {
  const executionOutput = run.execution_output as
    | { state?: { nodeExecutionStatus?: unknown } }
    | undefined;
  const statuses = executionOutput?.state?.nodeExecutionStatus;
  if (!isRecord(statuses)) return null;
  const found = Object.values(statuses).flatMap((entry) => {
    const checks = isRecord(entry) && isRecord(entry.data_checks) ? entry.data_checks : null;
    return Array.isArray(checks?.results) ? checks.results.filter(isRecord) : [];
  });
  if (found.length === 0) return null;
  const text = (value: unknown) => (typeof value === "string" ? value : "");
  return found
    .map((r) => ({
      check: text(r.check),
      stopped: r.action === "stop",
      message: text(r.message),
      expected: text(r.expected),
      found: text(r.found),
    }))
    .sort((a, b) => Number(b.stopped) - Number(a.stopped));
}

/** The fields of a model that say which file it serves. */
export type ModelFileRef = { pkl_file?: string | null; pkl_file_id?: string | null };

/**
 * Whether this run's output is the model's currently active file. There is no
 * "promoted" column on a run, so it is derived by matching the file the run
 * produced against the one the model now points at: by uploaded file id, or by
 * path for runs that recorded no id.
 */
export function isRunPromoted(
  run: PipelineRun,
  model: ModelFileRef | null | undefined
): boolean {
  if (!model) return false;
  const fileId = runModelFileId(run);
  if (fileId) return !!model.pkl_file_id && fileId === String(model.pkl_file_id);
  const produced = runModelFilePath(run);
  return !!produced && !!model.pkl_file && produced === model.pkl_file;
}

/**
 * Whether a completed run's result is still a candidate nobody has promoted.
 * A candidate that was retired no longer waits, though its run can
 * still be promoted. False while the versions aren't loaded.
 */
export function isRunWaitingForPromote(
  run: Pick<PipelineRun, "id" | "status">,
  versions: Pick<MLModelVersion, "pipeline_run_id" | "stage">[] | null | undefined
): boolean {
  return (
    run.status === "completed" &&
    (versions ?? []).some((v) => v.stage === "candidate" && v.pipeline_run_id === run.id)
  );
}

/** The stage of the version this run made, or null when it has none (it made no model file,
 * it ran before versions were kept, or the versions aren't loaded). */
export function runVersionStage(
  run: Pick<PipelineRun, "id">,
  versions: Pick<MLModelVersion, "pipeline_run_id" | "stage">[] | null | undefined
): MLModelVersion["stage"] | null {
  const made = (versions ?? []).filter((v) => v.pipeline_run_id === run.id);
  return (made.find((v) => v.stage === "active") ?? made[0])?.stage ?? null;
}

/** Whether this run used the pipeline configuration that is the model's default. */
export function isRunDefaultPipeline(
  run: PipelineRun,
  defaultConfigId: string | null | undefined
): boolean {
  return !!defaultConfigId && run.pipeline_config_id === defaultConfigId;
}

/**
 * Whether promoting this run would still change anything. Promotion always makes
 * the run's pipeline the model's default, and additionally points the model at
 * the run's model file when it produced one — so a run that produced no file is
 * fully promoted as soon as its pipeline is the default.
 */
export function isRunFullyPromoted(
  run: PipelineRun,
  model: ModelFileRef | null | undefined,
  defaultConfigId: string | null | undefined
): boolean {
  const isDefault = isRunDefaultPipeline(run, defaultConfigId);
  if (!isDefault) return false;
  const producedFile = runModelFileId(run) || runModelFilePath(run);
  return producedFile ? isRunPromoted(run, model) : true;
}
