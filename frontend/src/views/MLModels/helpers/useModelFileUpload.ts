import { useCallback, useEffect, useRef, useState } from "react";
import { isCancel } from "axios";

import { extractErrorMessage } from "@/helpers/apiError";
import {
  discardModelUpload,
  getUploadedModelDetails,
  uploadModelFile,
  UploadedModelDetails,
} from "@/services/mlModels";

export interface ModelFileUploadState {
  file: File;
  status: "uploading" | "reading" | "ready" | "refused";
  progress: number;
  fileId?: string;
  filePath?: string | null;
  details?: UploadedModelDetails;
  /** Why the file was refused. */
  message?: string;
}

/**
 * Uploads a chosen model file at once and reads its details from the server.
 *
 * An upload no model was saved with is removed again when the file is replaced,
 * removed or refused, and when the form closes. The server keeps a file a model uses.
 */
export const useModelFileUpload = () => {
  const [upload, setUpload] = useState<ModelFileUploadState | null>(null);
  // The upload in progress or waiting to be saved; an older one's answers are ignored.
  const current = useRef<{ fileId?: string } | null>(null);

  const drop = useCallback(() => {
    const fileId = current.current?.fileId;
    current.current = null;
    if (fileId) void discardModelUpload(fileId);
  }, []);

  useEffect(() => drop, [drop]);

  const clear = useCallback(() => {
    drop();
    setUpload(null);
  }, [drop]);

  /**
   * Call before a save: from then on a model may use the upload, so it isn't removed,
   * even when the form closes. Call the returned function when nothing was saved; it
   * makes the upload removable again, or removes it if the form has let go of it.
   */
  const hold = useCallback(() => {
    const own = current.current;
    const fileId = own?.fileId;
    if (own) own.fileId = undefined;
    return () => {
      if (!own || !fileId) return;
      if (current.current === own) own.fileId = fileId;
      else void discardModelUpload(fileId);
    };
  }, []);

  const start = useCallback(
    async (file: File, modelId: string | undefined, onRead: (details: UploadedModelDetails) => void) => {
      drop();
      const own: { fileId?: string } = {};
      current.current = own;
      const isCurrent = () => current.current === own;
      setUpload({ file, status: "uploading", progress: 0 });
      try {
        const stored = await uploadModelFile(file, (progress) => {
          if (isCurrent()) setUpload((prev) => prev && { ...prev, progress });
        });
        if (!stored.file_id) throw new Error("The model file could not be uploaded.");
        if (!isCurrent()) {
          void discardModelUpload(stored.file_id);
          return;
        }
        own.fileId = stored.file_id;
        setUpload((prev) => prev && { ...prev, status: "reading" });
        const details = await getUploadedModelDetails(stored.file_id, modelId);
        if (!isCurrent()) return;
        setUpload({
          file,
          status: "ready",
          progress: 100,
          fileId: stored.file_id,
          filePath: stored.file_path,
          details,
        });
        onRead(details);
      } catch (error) {
        if (!isCurrent()) return;
        drop();
        if (isCancel(error)) {
          setUpload(null);
          return;
        }
        const message = extractErrorMessage(error, "The model file could not be read. Try again.");
        setUpload({ file, status: "refused", progress: 0, message });
      }
    },
    [drop]
  );

  return { upload, start, clear, hold };
};
