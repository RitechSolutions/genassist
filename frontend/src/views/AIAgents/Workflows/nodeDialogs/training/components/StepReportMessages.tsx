import React from "react";
import { PreprocessingStepReport } from "@/services/mlModels";

interface StepReportMessagesProps {
  reports: PreprocessingStepReport[];
}

/**
 * How much data a step removed ("removed 120 of 300 rows (40%) ..."), shown
 * after running it. A large share, or all of the data, is shown as a warning.
 */
export const StepReportMessages: React.FC<StepReportMessagesProps> = ({ reports }) => {
  if (reports.length === 0) return null;
  return (
    <div className="mb-2 space-y-1">
      {reports.map((report, index) => (
        <div
          key={`${report.stepId}-${index}`}
          className={
            report.warning
              ? "rounded-md border border-amber-200 bg-amber-50 p-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-400"
              : "rounded-md border p-2 text-xs text-muted-foreground"
          }
        >
          {report.message}
        </div>
      ))}
    </div>
  );
};
