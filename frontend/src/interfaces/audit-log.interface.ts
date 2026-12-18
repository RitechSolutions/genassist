import { User } from "@/interfaces/user.interface";

export interface AuditLog {
  id: string;
  table_name: string;
  record_id: string;
  action_name: "Insert" | "Update" | "Delete";
  json_changes: Record<string, unknown>;
  modified_at: string;
  // null for a change made by a background job.
  modified_by: string | null;
}

export interface AuditLogDetailsDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  auditLogId: string;
  users: User[];
}

export interface AuditLogCardProps {
  searchQuery: string;
  auditLogs: AuditLog[];
  users: User[];
  onViewDetails: (logId: string) => void;
  loading?: boolean;
  isRefreshing?: boolean;
  error?: string | null;
  onRetry?: () => void;
}
