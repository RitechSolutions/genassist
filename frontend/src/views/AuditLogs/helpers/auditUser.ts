import type { User } from "@/interfaces/user.interface";

export const BACKGROUND_JOB_LABEL = "Background job";
export const UNKNOWN_USER_LABEL = "Unknown User";

/**
 * Who an audit row names. A change made by a background job (a scheduled or
 * triggered run, a training job) records no user by design, so it reads
 * "Background job" rather than looking like a missing person. A user id that
 * isn't in the list (deleted, or not visible to this viewer) stays "Unknown User".
 */
export function auditUserLabel(modifiedBy: string | null | undefined, users: Pick<User, "id" | "username">[]): string {
  if (!modifiedBy) return BACKGROUND_JOB_LABEL;
  return users.find((user) => user.id === modifiedBy)?.username || UNKNOWN_USER_LABEL;
}
