import React from "react";

import { Badge } from "@/components/badge";
import { Skeleton } from "@/components/skeleton";
import { formatDate, formatDateTime } from "@/helpers/utils";
import { BaselineGradeBadge } from "@/views/TestSuites/components/BaselineGradeBadge";
import { ModelListStatus, NONE_YET } from "../helpers/modelListStatus";
import { runStatusMeta } from "../helpers/pipelineRuns";

const Detail: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <div className="min-w-0">
    <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
    <dd className="mt-1 text-sm">{children}</dd>
  </div>
);

const Empty: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <span className="text-muted-foreground">{children}</span>
);

const Note: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="mt-1 text-xs text-muted-foreground">{children}</div>
);

/**
 * How a model is doing, on its row in the ML Models list. Shown behind
 * workflow.mlRedesign. ``status`` is undefined while it loads, null when it couldn't be loaded.
 */
export const ModelListDetails: React.FC<{ status: ModelListStatus | null | undefined }> = ({ status }) => {
  const show = (content: (loaded: ModelListStatus) => React.ReactNode) => {
    if (status) return content(status);
    return status === null ? <Empty>Not available</Empty> : <Skeleton className="h-5 w-24" />;
  };

  return (
    <dl className="mt-2 grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2 xl:grid-cols-4">
      <Detail label="Live version">
        {show(({ liveVersion }) =>
          liveVersion !== null ? <Badge variant="secondary">v{liveVersion}</Badge> : <Empty>{NONE_YET}</Empty>
        )}
      </Detail>
      <Detail label="Last trained">
        {show(({ lastTrained: { at, empty, liveNote } }) => (
          <>
            {at ? <span title={formatDateTime(at)}>{formatDate(at)}</span> : <Empty>{empty}</Empty>}
            {liveNote && <Note>{liveNote}</Note>}
          </>
        ))}
      </Detail>
      <Detail label="Score against baseline">
        {show(({ liveVersion, score: { comparison, hasBaseline, crossValidated } }) =>
          liveVersion === null ? (
            <Empty>{NONE_YET}</Empty>
          ) : (
            <>
              <BaselineGradeBadge comparison={comparison} hasBaseline={hasBaseline} />
              {comparison && (
                <Note>
                  {comparison.text} ({comparison.baselineLabel})
                </Note>
              )}
              {crossValidated && <Note>Scored by cross-validation, not on a validation split</Note>}
            </>
          )
        )}
      </Detail>
      <Detail label="Last run">
        {show(({ lastRun }) =>
          lastRun ? (
            <>
              <Badge variant="outline" className={runStatusMeta(lastRun.status).className}>
                {runStatusMeta(lastRun.status).label}
              </Badge>
              {lastRun.endedAt && (
                <Note>
                  <span title={formatDateTime(lastRun.endedAt)}>{formatDate(lastRun.endedAt)}</span>
                </Note>
              )}
            </>
          ) : (
            <Empty>{NONE_YET}</Empty>
          )
        )}
      </Detail>
    </dl>
  );
};
