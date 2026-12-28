import React from "react";

import { Progress } from "@/components/progress";
import { ModelFileUploadState } from "../helpers/useModelFileUpload";

const DETAIL_LABEL = { target_variable: "target variable", model_type: "model type" } as const;

/** What happened to the chosen model file: uploading, reading, read, or refused and why. */
export const ModelFileReadStatus: React.FC<{ upload: ModelFileUploadState }> = ({ upload }) => {
  const unreadable = (upload.details?.unreadable ?? []).map((name) => DETAIL_LABEL[name]);
  return (
    <div className="mt-2 space-y-2 text-sm">
      {upload.status === "uploading" && (
        <Progress value={upload.progress} className="h-2" aria-label="Model file upload" />
      )}
      <div aria-live="polite">
        {upload.status === "uploading" && <p className="text-muted-foreground">Uploading the model file…</p>}
        {upload.status === "reading" && <p className="text-muted-foreground">Reading the model file…</p>}
        {upload.status === "ready" && (
          <>
            <p className="text-muted-foreground">
              What the file says about the model is filled in and can't be changed. The file is saved as a candidate
              version: promote it on the model's page to put it live.
            </p>
            {unreadable.length > 0 && (
              <p className="mt-2 rounded-md border border-amber-300 bg-amber-50 p-3 dark:bg-amber-500/10">
                Couldn't read from the file: {unreadable.join(" and ")}. Enter {unreadable.length > 1 ? "them" : "it"}{" "}
                yourself.
              </p>
            )}
          </>
        )}
        {upload.status === "refused" && (
          <p className="rounded-md border border-destructive/50 bg-destructive/10 p-3 text-destructive">
            This file can't be used. {upload.message}
          </p>
        )}
      </div>
    </div>
  );
};
