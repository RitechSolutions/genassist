import { usePermissions } from "@/context/PermissionContext";

/** The model page needs the edit permission; Evaluations only needs read. */
export function useCanOpenModel(): boolean {
  const permissions = usePermissions();
  return permissions.includes("*") || permissions.includes("update:ml_model");
}
