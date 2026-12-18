import type { MLModel } from "@/interfaces/ml-model.interface";
import type { MLModelVersion } from "@/services/mlModels";

// Who made each model and version is recorded from this day on.
export const CREATOR_RECORDED_FROM = "2026-12-09";

export const UNKNOWN_CREATOR = "Unknown";
export const UNKNOWN_BEFORE_RECORDING = "Unknown (before Dec 2026)";
export const SCHEDULED_RUN = "Scheduled run";

function before(date: string | undefined | null, day: string): boolean {
  return !!date && date.slice(0, 10) < day;
}

/**
 * Who created a model version, as the Versions list shows it.
 * Never blank: a version carried over by the migration predates recording,
 * and since then a pipeline version with no creator can only come from a
 * scheduled run whose owner is no longer active.
 */
export function versionCreatorLabel(
  version: Pick<MLModelVersion, "created_by" | "created_by_name" | "source" | "pipeline_run_id" | "created_at">,
): string {
  if (version.created_by_name) return version.created_by_name;
  if (version.created_by) return UNKNOWN_CREATOR;
  if (version.source === "migration" || before(version.created_at, CREATOR_RECORDED_FROM)) return UNKNOWN_BEFORE_RECORDING;
  if (version.pipeline_run_id) return SCHEDULED_RUN;
  return UNKNOWN_CREATOR;
}

// A new row records only its creator; its first save stamps both times
// within the same moment.
const SAME_SAVE_MS = 1000;

function neverChanged(model: Pick<MLModel, "created_at" | "updated_at">): boolean {
  if (!model.created_at || !model.updated_at) return false;
  return Math.abs(Date.parse(model.updated_at) - Date.parse(model.created_at)) < SAME_SAVE_MS;
}

/**
 * Who created, or last changed, a model, for Model information.
 * A model nobody has changed since it was created was last saved by its creator.
 */
export function modelUserLabel(
  model: Pick<MLModel, "created_at" | "updated_at" | "created_by" | "created_by_name" | "updated_by" | "updated_by_name">,
  which: "created" | "updated",
): string {
  if (which === "updated" && !model.updated_by && neverChanged(model)) {
    return modelUserLabel(model, "created");
  }
  const userId = which === "created" ? model.created_by : model.updated_by;
  const name = which === "created" ? model.created_by_name : model.updated_by_name;
  if (name) return name;
  if (userId) return UNKNOWN_CREATOR;
  const date = which === "created" ? model.created_at : model.updated_at;
  return before(date, CREATOR_RECORDED_FROM) ? UNKNOWN_BEFORE_RECORDING : UNKNOWN_CREATOR;
}
