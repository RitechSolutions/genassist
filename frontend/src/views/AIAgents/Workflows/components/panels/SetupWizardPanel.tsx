import { useMemo } from "react";
import { Node } from "reactflow";
import { useQuery } from "@tanstack/react-query";
import {
  X,
  CheckCircle2,
  Sparkles,
  ChevronRight,
  AlertCircle,
  Loader2,
  Play,
} from "lucide-react";
import { currentUserIsAdmin } from "@/services/auth";
import { getAllNodeSchemas } from "@/services/workflows";
import { cn } from "@/helpers/utils";
import type { ConnectionLists } from "../../utils/setupConnections";
import { buildSetupSteps, SetupStep } from "../../utils/setupSteps";
import type { ReferenceKind } from "../../utils/workflowReferences";

// Only admins see the agents of every user group
const partialKinds = (): ReferenceKind[] => (currentUserIsAdmin() ? [] : ["agent"]);

// Nothing to fix yet, only a list to wait for
const isChecking = ({ missingFields, notFound, checking }: SetupStep) =>
  checking.length > 0 && missingFields.length + notFound.length === 0;

const StepStatusIcon = ({ step }: { step: SetupStep }) => {
  if (isChecking(step)) {
    return <Loader2 className="h-5 w-5 shrink-0 animate-spin text-muted-foreground" />;
  }
  if (!step.completed) return <AlertCircle className="h-5 w-5 text-amber-500 shrink-0" />;
  return (
    <span className="inline-flex shrink-0 animate-[scale-in_0.3s_ease-out]">
      <CheckCircle2 className="h-5 w-5 text-green-600 dark:text-green-400" />
    </span>
  );
};

const stepNotes = (step: SetupStep): string[] => {
  if (isChecking(step)) return ["Checking connections"];
  if (step.completed) {
    return [
      step.unchecked.length ? `Couldn't check: ${step.unchecked.join(", ")}` : "All fields configured",
    ];
  }
  return [
    ...(step.missingFields.length ? [`Missing: ${step.missingFields.join(", ")}`] : []),
    ...(step.notFound.length ? [`Not in this environment: ${step.notFound.join(", ")}`] : []),
  ];
};

interface SetupWizardPanelProps {
  nodes: Node[];
  connections: ConnectionLists;
  // Opens the block's dialog on the first of the given fields
  onNodeFocus: (nodeId: string, fields: string[]) => void;
  onClose: () => void;
  onTest: () => void;
}

export const SetupWizardPanel = ({
  nodes,
  connections,
  onNodeFocus,
  onClose,
  onTest,
}: SetupWizardPanelProps) => {
  // Fetch the same node schemas used by the node validation system
  const { data: nodeSchemas, isError: schemasError } = useQuery({
    queryKey: ["nodeSchemas"],
    queryFn: getAllNodeSchemas,
  });

  /** Build setup steps from canvas nodes using real schema validation + registry labels */
  const steps: SetupStep[] = useMemo(
    () => (nodeSchemas ? buildSetupSteps(nodes, nodeSchemas, connections, partialKinds()) : []),
    [nodes, nodeSchemas, connections]
  );

  const completedCount = steps.filter((s) => s.completed).length;
  const allDone = steps.length > 0 && completedCount === steps.length;
  const allChecked = steps.every((s) => s.unchecked.length === 0);

  if (schemasError || steps.length === 0) return null;

  return (
    <div className="fixed bottom-20 left-4 z-30 w-80 animate-fade-up">
      <style>{`@keyframes scale-in { from { transform: scale(0); opacity: 0; } to { transform: scale(1); opacity: 1; } }`}</style>
      <div className="rounded-2xl border border-border bg-card shadow-xl shadow-black/5 overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between px-4 py-3 bg-gradient-to-r from-ai-brand/5 to-ai-brand-light/5 border-b border-border">
          <div className="flex items-center gap-2">
            <div className="h-7 w-7 rounded-lg bg-gradient-to-br from-ai-brand to-ai-brand-light flex items-center justify-center">
              <Sparkles className="h-3.5 w-3.5 text-white" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-foreground">
                Setup your workflow
              </h3>
              <p className="text-xs text-muted-foreground">
                {completedCount}/{steps.length} configured
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="h-6 w-6 rounded-md flex items-center justify-center text-muted-foreground hover:text-muted-foreground hover:bg-muted transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Progress bar */}
        <div className="h-1 bg-muted">
          <div
            className="h-full bg-gradient-to-r from-ai-brand to-ai-brand-light transition-all duration-500"
            style={{
              width: `${steps.length > 0 ? (completedCount / steps.length) * 100 : 0}%`,
            }}
          />
        </div>

        {/* Steps */}
        <div className="p-2 space-y-1 max-h-80 overflow-y-auto">
          {steps.map((step) => (
            <button
              key={step.nodeId}
              onClick={() => onNodeFocus(step.nodeId, step.toFix)}
              className="w-full flex items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-all duration-150 hover:bg-muted group"
            >
              <StepStatusIcon step={step} />

              {/* Text */}
              <div className="min-w-0 flex-1">
                <p
                  className={`text-sm font-medium ${
                    step.completed
                      ? "text-muted-foreground line-through"
                      : "text-muted-foreground"
                  }`}
                >
                  {step.label}
                </p>
                {stepNotes(step).map((note) => (
                  <p key={note} className="text-xs text-muted-foreground line-clamp-2" title={note}>
                    {note}
                  </p>
                ))}
              </div>

              {/* Arrow */}
              {!step.completed && (
                <ChevronRight className="h-4 w-4 text-slate-300 shrink-0 group-hover:text-ai-brand transition-colors" />
              )}
            </button>
          ))}
        </div>

        {/* All done — prompt to test */}
        {allDone && (
          <div
            className={cn(
              "px-4 py-3 border-t space-y-2",
              allChecked && "bg-green-50 border-green-100 dark:bg-green-500/15 dark:border-green-500/30"
            )}
          >
            <p
              className={cn(
                "text-sm font-medium text-center",
                allChecked ? "text-green-600 dark:text-green-400" : "text-muted-foreground"
              )}
            >
              {allChecked
                ? "All integrations configured!"
                : "All fields are filled in, but some connections couldn't be checked."}
            </p>
            <button
              onClick={onTest}
              className="w-full flex items-center justify-center gap-2 rounded-lg bg-gradient-to-r from-ai-brand to-ai-brand-light px-4 py-2 text-sm font-medium text-white hover:opacity-90 transition-opacity"
            >
              <Play className="h-3.5 w-3.5" />
              Test your workflow
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

/** Small floating button to reopen the setup wizard after it's been closed */
export const SetupWizardReopenButton = ({ onClick }: { onClick: () => void }) => (
  <button
    onClick={onClick}
    className="fixed bottom-20 left-4 z-30 h-10 w-10 rounded-full bg-gradient-to-br from-ai-brand to-ai-brand-light shadow-lg shadow-ai-brand/20 flex items-center justify-center hover:opacity-90 transition-opacity"
    title="Reopen setup wizard"
  >
    <Sparkles className="h-4 w-4 text-white" />
  </button>
);
