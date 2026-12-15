import type { MLModelVersion } from "@/services/mlModels";

export type VersionAction = "promote" | "roll_back";

export const INPUTS_DIFFER_KEY = "ML_MODEL_VERSION_INPUTS_DIFFER";

/**
 * What a version's button does (GEN-85): a candidate can be promoted, a
 * retired version rolled back to, and the Active version has no button.
 */
export function versionAction(version: Pick<MLModelVersion, "stage">): VersionAction | null {
  if (version.stage === "candidate") return "promote";
  if (version.stage === "retired") return "roll_back";
  return null;
}

export function versionActionLabel(action: VersionAction): string {
  return action === "promote" ? "Promote" : "Roll back";
}

/** True when the server refused because the version's inputs differ, so the person can confirm. */
export function isInputsDiffer(error: unknown): boolean {
  const data = (error as { response?: { data?: { error_key?: unknown } } } | null)?.response?.data;
  return data?.error_key === INPUTS_DIFFER_KEY;
}

/** The toast after a change of the Active version. */
export function versionActionDone(action: VersionAction, versionNumber: number): string {
  return action === "promote" ? `v${versionNumber} is now Active.` : `Rolled back: v${versionNumber} is Active again.`;
}
