import React from "react";
import { useQuery } from "@tanstack/react-query";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/dialog";
import { getRunTurnTrace } from "@/services/testSuites";
import RecordedRunExecution from "@/views/AIAgents/Workflows/components/execution/RecordedRunExecution";

interface TurnStepsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  runId: string;
  caseId: string;
  /** The version the run used, whose graph the steps are drawn on. */
  workflowId: string;
  runCreatedAt?: string;
  title: string;
  description?: string;
}

/** The steps one turn took, drawn on the workflow like the editor's test runs. */
export const TurnStepsDialog: React.FC<TurnStepsDialogProps> = ({
  open,
  onOpenChange,
  runId,
  caseId,
  workflowId,
  runCreatedAt,
  title,
  description = "The steps this turn took. Select a step to see what went in and what came out.",
}) => {
  const trace = useQuery({
    queryKey: ["run-turn-trace", runId, caseId],
    queryFn: () => getRunTurnTrace(runId, caseId),
    enabled: open,
    staleTime: Infinity,
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[95vh] w-[95vw] max-w-6xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {trace.isError || (!trace.isLoading && !trace.data) ? (
          <p className="py-10 text-center text-sm text-destructive">The steps could not be loaded.</p>
        ) : (
          <RecordedRunExecution
            response={trace.data?.execution_trace ?? null}
            loading={trace.isLoading}
            workflowId={workflowId}
            ranAt={runCreatedAt}
            editedNote="This version was edited after the run, so the diagram may not match it exactly."
            emptyNote="This turn has no recorded steps."
          />
        )}
      </DialogContent>
    </Dialog>
  );
};
