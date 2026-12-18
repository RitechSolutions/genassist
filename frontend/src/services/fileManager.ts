import { api, apiRequest, getApiUrl } from "@/config/api";
import { setServerUp } from "@/config/serverStatus";
import { FileManagerFileRecord } from "@/interfaces/file-manager.interface";
import { AxiosError } from "axios";
import { downloadBlob } from "@/helpers/utils";

export interface ListFileManagerFilesParams {
  storage_provider?: string;
  limit?: number;
  offset?: number;
  tag?: string;
}

export const listFileManagerFiles = async (
  params: ListFileManagerFilesParams = {}
): Promise<FileManagerFileRecord[]> => {
  const search = new URLSearchParams();
  if (params.storage_provider != null && params.storage_provider !== "") {
    search.set("storage_provider", params.storage_provider);
  }
  if (params.limit != null) {
    search.set("limit", String(params.limit));
  }
  if (params.offset != null) {
    search.set("offset", String(params.offset));
  }
  if (params.tag != null && params.tag !== "") {
    search.set("tag", params.tag);
  }
  const qs = search.toString();
  const path = qs ? `file-manager/files?${qs}` : "file-manager/files";
  const data = await apiRequest<FileManagerFileRecord[]>("GET", path);
  return data ?? [];
};

export interface FileManagerSettings {
  id?: string;
  name: string;
  description?: string;
  type: string;
  values: {
    file_manager_enabled: boolean;
    file_manager_provider: string;
    base_path: string | null;
    aws_bucket_name: string;
    azure_container_name: string;
    /**
     * Server-derived capability flag (read-only).
     * Present in `values` from `GET /file-manager/settings`.
     */
    direct_s3_upload_enabled?: boolean;
  };
  is_active: number;
}

/** Aligns with backend FileResponse */
export interface FileRecord {
  id: string;
  name: string;
  path: string;
  storage_path: string;
  storage_provider: string;
  original_filename?: string | null;
  size?: number | null;
  mime_type?: string | null;
  description?: string | null;
  file_extension?: string | null;
  file_metadata?: Record<string, unknown> | null;
  tags?: string[] | null;
  permissions?: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
  is_deleted: number;
}

export interface FileBase64Response {
  file_id: string;
  name: string;
  mime_type?: string | null;
  size?: number | null;
  content: string;
}

export interface ListFilesParams {
  storage_provider?: string;
  limit?: number;
  offset?: number;
  tag?: string;
}

export const getFileManagerSettings = async (): Promise<FileManagerSettings | null> => {
  try {
    return await apiRequest<FileManagerSettings>("GET", "file-manager/settings");
  } catch {
    return null;
  }
};

function buildUrl(path: string): Promise<string> {
  return getApiUrl().then((baseURL) => {
    const fullUrl = `${baseURL}${path.replace(/^\//, "")}`;
    return fullUrl.replace(/\/$/, "").replace(/\/([?&#])/, "$1");
  });
}

export const listFiles = async (
  params?: ListFilesParams
): Promise<FileRecord[] | null> => {
  const search = new URLSearchParams();
  if (params?.storage_provider) search.set("storage_provider", params.storage_provider);
  if (params?.limit != null) search.set("limit", String(params.limit));
  if (params?.offset != null) search.set("offset", String(params.offset));
  if (params?.tag != null && params.tag !== "") search.set("tag", params.tag);
  const q = search.toString();
  return apiRequest<FileRecord[]>("GET", `file-manager/files${q ? `?${q}` : ""}`);
};

/**
 * One file's record (name, size, …). Null on 403 (apiRequest maps it) or 404.
 * Other errors are rethrown so React Query doesn't cache them as "no file".
 */
export const getFileManagerFile = async (fileId: string): Promise<FileRecord | null> => {
  try {
    return await apiRequest<FileRecord>("GET", `file-manager/files/${fileId}`);
  } catch (error) {
    if (error instanceof AxiosError && error.response?.status === 404) return null;
    throw error;
  }
};

export const getFileBase64 = async (fileId: string): Promise<FileBase64Response | null> => {
  return apiRequest<FileBase64Response>("GET", `file-manager/files/${fileId}/base64`);
};

export interface UploadFileRecordOptions {
  /** 0–100 while upload is in progress */
  onProgress?: (percentLoaded: number) => void;
}

export interface PresignDirectUploadRequest {
  original_filename: string;
  expected_size?: number;
  content_type?: string;
  path?: string;
  name?: string;
  description?: string;
  tags?: string[];
  file_metadata?: Record<string, unknown>;
}

interface PresignDirectUploadResponse {
  session_id: string;
  file_id: string;
  object_key: string;
  presigned_url: string;
  method: string; // "PUT"
  required_headers: Record<string, string>;
  expires_in: number;
}

/**
 * Direct browser -> S3 upload for file-manager records (settings "Manage Files" page).
 * Uses the presign -> PUT -> finalize flow when enabled server-side.
 */
export async function uploadFileRecordViaPresignedS3(
  file: File,
  body: Omit<PresignDirectUploadRequest, "original_filename" | "expected_size" | "content_type">,
  options?: UploadFileRecordOptions
): Promise<void> {
  const baseURL = await getApiUrl();
  const presignUrl = `${baseURL}file-manager/upload-session/presign`;
  const { data: presigned } = await api.post<PresignDirectUploadResponse>(
    presignUrl,
    {
      original_filename: file.name,
      expected_size: file.size,
      content_type: file.type || "application/octet-stream",
      ...body,
    } satisfies PresignDirectUploadRequest,
    {}
  );

  const finalizeUrl = `${baseURL}file-manager/upload-session/${presigned.session_id}/finalize`;

  const reportFailure = async (errorMessage: string) => {
    try {
      await api.post(finalizeUrl, { success: false, error_message: errorMessage.slice(0, 1900) });
    } catch {
      // ignore best-effort cleanup failure
    }
  };

  // PUT directly to S3 with XHR so we can report progress.
  await new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(presigned.method || "PUT", presigned.presigned_url, true);
    Object.entries(presigned.required_headers || {}).forEach(([k, v]) => {
      try {
        xhr.setRequestHeader(k, v);
      } catch {
        // ignore invalid headers; S3 will reject if required
      }
    });
    xhr.upload.onprogress = (ev) => {
      const cb = options?.onProgress;
      if (!cb) return;
      const total = ev.total ?? file.size ?? 0;
      if (total > 0) cb(Math.min(100, Math.round((ev.loaded * 100) / total)));
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else reject(new Error(`S3 upload failed with status ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("S3 upload failed (network error)"));
    xhr.onabort = () => reject(new Error("S3 upload aborted"));
    xhr.send(file);
  }).catch(async (err) => {
    await reportFailure(err instanceof Error ? err.message : String(err));
    throw err;
  });

  try {
    await api.post(finalizeUrl, { success: true });
    options?.onProgress?.(100);
    setServerUp();
  } catch (err) {
    await reportFailure(err instanceof Error ? err.message : String(err));
    throw err;
  }
}

function formatAxiosErrorMessage(error: AxiosError): string {
  const data = error.response?.data as unknown;
  if (data && typeof data === "object" && data !== null && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            const o = item as { msg?: string; loc?: unknown[] };
            const locParts = Array.isArray(o.loc)
              ? o.loc.filter((x): x is string | number => x !== undefined)
              : [];
            const loc =
              locParts.length > 0 ? `${locParts.join(".")}: ` : "";
            return `${loc}${o.msg ?? "Invalid"}`;
          }
          return JSON.stringify(item);
        })
        .join("; ");
    }
  }
  return error.message || "Upload failed";
}

export const uploadFileRecord = async (
  formData: FormData,
  options?: UploadFileRecordOptions
): Promise<FileRecord> => {
  const url = await buildUrl(`file-manager/files`);
  try {
    const response = await api.post<FileRecord>(url, formData, {
      onUploadProgress: (ev) => {
        const cb = options?.onProgress;
        if (!cb) return;
        const total = ev.total ?? 0;
        if (total > 0) {
          cb(Math.min(100, Math.round((ev.loaded * 100) / total)));
        }
      },
    });
    options?.onProgress?.(100);
    setServerUp();
    return response.data;
  } catch (error) {
    const errObj = error as AxiosError;
    throw new Error(
      errObj.response ? formatAxiosErrorMessage(errObj) : errObj.message || "Upload failed"
    );
  }
};

export const deleteFileRecord = async (fileId: string): Promise<void> => {
  const url = await buildUrl(`file-manager/files/${fileId}`);
  try {
    await api.delete(url);
    setServerUp();
  } catch (error) {
    const errObj = error as AxiosError;
    // App errors (for example a file an ML model still uses) carry their message in `error`.
    const data = errObj.response?.data as { error?: string; detail?: string } | undefined;
    const detail = data?.error || data?.detail || errObj.message || "Delete failed";
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
};

/**
 * Downloads a file-manager file through the API and saves it locally.
 *
 * Deliberately not an `<a href>` to the file endpoint: for S3-backed files that
 * endpoint 302s to a presigned URL on the storage host, which Chrome refuses as
 * an "insecure download" when that hop is plain HTTP, and which also makes the
 * browser ignore the `download` attribute (it is only honoured same-origin), so
 * the file lands named after its storage key instead of `filename`.
 * `force_proxy=true` makes the API stream the bytes itself, keeping the request
 * same-origin and authenticated.
 */
export const downloadFileManagerFile = async (
  fileId: string,
  filename: string
): Promise<void> => {
  const baseURL = await getApiUrl();
  const response = await api.request<Blob>({
    method: "GET",
    url: `${baseURL}file-manager/files/${fileId}/source?force_proxy=true`,
    responseType: "blob",
  });
  downloadBlob(response.data, filename);
};
