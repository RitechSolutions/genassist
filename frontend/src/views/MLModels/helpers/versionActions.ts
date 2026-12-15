import type { MLModelVersion } from "@/services/mlModels";

export type VersionAction = "promote" | "roll_back";

export const INPUTS_DIFFER_KEY = "ML_MODEL_VERSION_INPUTS_DIFFER";

/**
 * What a version's button does (GEN-85): a retired version that was Active
 * before can be rolled back to; a candidate, or a candidate retired without
 * ever going live, is promoted; the Active version has no button.
 */
export function versionAction(
  version: Pick<MLModelVersion, "stage" | "has_been_active">
): VersionAction | null {
  if (version.stage === "active") return null;
  return version.stage === "retired" && version.has_been_active ? "roll_back" : "promote";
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
