import type { DataCheckAction, DataCheckName, DataChecksConfig } from "../../types/nodes";

/** The checks a pipeline run makes on its training data, with the backend's defaults (data_checks.py). */
export const DATA_CHECKS: ReadonlyArray<{
  name: DataCheckName;
  label: string;
  hint: string;
  action: DataCheckAction;
  limit?: { value: number; label: string; max?: number; step: number };
}> = [
  { name: "columns", label: "Missing column", hint: "A column this model uses is gone.", action: "stop" },
  { name: "types", label: "Changed type", hint: "A column this model uses changed type, such as numbers to text.", action: "stop" },
  {
    name: "rows",
    label: "Fewer rows",
    hint: "The number of rows fell by more than this.",
    action: "stop",
    limit: { value: 50, label: "Fall (%)", max: 100, step: 5 },
  },
  { name: "newDates", label: "No new dates", hint: "The latest date is not after the last run's.", action: "stop" },
  {
    name: "duplicates",
    label: "More duplicates",
    hint: "The share of rows that copy another row rose by this many points.",
    action: "warn",
    limit: { value: 10, label: "Rise (points)", max: 100, step: 5 },
  },
  {
    name: "missing",
    label: "More missing values",
    hint: "The share of missing values in a column rose by this many points.",
    action: "warn",
    limit: { value: 10, label: "Rise (points)", max: 100, step: 5 },
  },
  {
    name: "shift",
    label: "Shifted values",
    hint: "A column's values are spread differently. A score above 0.25 is a clear shift.",
    action: "warn",
    limit: { value: 0.25, label: "Shift score", step: 0.05 },
  },
];

export const ACTION_LABELS: Record<DataCheckAction, string> = { stop: "Stop the run", warn: "Warn", off: "Off" };

const definition = (name: DataCheckName) => DATA_CHECKS.find((c) => c.name === name)!;

export function checkAction(config: DataChecksConfig, name: DataCheckName): DataCheckAction {
  const action = config[name]?.action;
  return action && action in ACTION_LABELS ? action : definition(name).action;
}

/** Why a check's limit can't be used, or null. An empty limit is the default. */
export function limitError(config: DataChecksConfig, name: DataCheckName): string | null {
  const value = config[name]?.limit;
  const limit = definition(name).limit;
  if (!limit || value === undefined) return null;
  if (!Number.isFinite(value) || value <= 0) return "Enter a number above 0.";
  return limit.max && value > limit.max ? `Enter ${limit.max} or less.` : null;
}

export const hasLimitErrors = (config: DataChecksConfig): boolean =>
  DATA_CHECKS.some((c) => checkAction(config, c.name) !== "off" && limitError(config, c.name) !== null);

/** Only what differs from the defaults is saved; undefined when nothing does. */
export function changedChecks(config: DataChecksConfig): DataChecksConfig | undefined {
  const changed: DataChecksConfig = {};
  for (const { name, action, limit } of DATA_CHECKS) {
    const own = config[name];
    const kept: { action?: DataCheckAction; limit?: number } = {};
    if (own?.action && own.action !== action) kept.action = own.action;
    if (limit && own?.limit !== undefined && own.limit !== limit.value && !limitError(config, name)) kept.limit = own.limit;
    if (Object.keys(kept).length > 0) changed[name] = kept;
  }
  if (config.dateColumn && checkAction(config, "newDates") !== "off") changed.dateColumn = config.dateColumn;
  return Object.keys(changed).length > 0 ? changed : undefined;
}

export function checksSummary(config: DataChecksConfig): string {
  const count = (action: DataCheckAction) => DATA_CHECKS.filter((c) => checkAction(config, c.name) === action).length;
  const parts = [
    [count("stop"), "stop the run"],
    [count("warn"), "warn"],
    [count("off"), "off"],
  ] as const;
  return parts.filter(([n]) => n > 0).map(([n, text]) => `${n} ${text}`).join(" · ");
}
