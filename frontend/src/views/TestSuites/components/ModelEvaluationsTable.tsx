import React from "react";
import { AlertTriangle, CheckCircle2, CircleAlert, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/badge";
import { Button } from "@/components/button";
import { Checkbox } from "@/components/checkbox";
import { Skeleton } from "@/components/skeleton";
import { usePermissions } from "@/context/PermissionContext";
import { formatDateTime } from "@/helpers/utils";
import type { MLModel } from "@/interfaces/ml-model.interface";
import { modelTypeLabel } from "@/views/MLModels/helpers/modelTypes";
import { scoreNextToBaseline } from "../helpers/baselineGrade";
import { attentionRank, describeModelAge, ModelEvaluation } from "../helpers/modelAttention";
import { isCrossValidated } from "../helpers/mlModelEvaluation";
import { BaselineGradeBadge } from "./BaselineGradeBadge";

interface Props {
  models: MLModel[];
  /** By model id; undefined until loaded. */
  evaluations: Map<string, ModelEvaluation> | undefined;
  selectedIds: string[];
  onToggle: (modelId: string) => void;
  onDelete: (model: MLModel) => void;
}

/** One evaluation per model, those needing attention first (GEN-101). */
export const ModelEvaluationsTable: React.FC<Props> = ({
  models,
  evaluations,
  selectedIds,
  onToggle,
  onDelete,
}) => {
  // The model page needs the edit permission; this page only needs read.
  const permissions = usePermissions();
  const canOpenModel = permissions.includes("*") || permissions.includes("update:ml_model");
  const rows = models
    .map((model) => ({ model, evaluation: evaluations?.get(model.id) }))
    .sort((a, b) => (evaluations ? attentionRank(a.evaluation) - attentionRank(b.evaluation) : 0));

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="model-evaluations">
        <thead>
          <tr className="border-b bg-muted text-left text-xs font-medium text-muted-foreground">
            <th className="px-6 py-3 font-medium w-10" />
            <th className="px-6 py-3 font-medium">Model</th>
            <th className="px-6 py-3 font-medium">Live version</th>
            <th className="px-6 py-3 font-medium">Score against baseline</th>
            <th className="px-6 py-3 font-medium">Age</th>
            <th className="px-6 py-3 font-medium">Needs attention</th>
            <th className="px-6 py-3 font-medium w-10" />
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {rows.map(({ model, evaluation }) => (
            <tr key={model.id} className="align-top hover:bg-muted transition-colors">
              <td className="px-6 py-4">
                <Checkbox
                  checked={selectedIds.includes(model.id)}
                  onCheckedChange={() => onToggle(model.id)}
                  aria-label={`Select ${model.name}`}
                />
              </td>
              <td className="px-6 py-4">
                {canOpenModel ? (
                  <Link to={`/ml-models/${model.id}`} className="font-medium hover:underline">
                    {model.name}
                  </Link>
                ) : (
                  <span className="font-medium">{model.name}</span>
                )}
                <div className="text-xs text-muted-foreground">{modelTypeLabel(model.model_type)}</div>
              </td>
              {evaluation ? (
                <EvaluationCells evaluation={evaluation} />
              ) : (
                <td colSpan={4} className="px-6 py-4">
                  {evaluations ? (
                    <span className="text-muted-foreground">No evaluation yet. Reload the page.</span>
                  ) : (
                    <Skeleton className="h-5 w-full" />
                  )}
                </td>
              )}
              <td className="px-6 py-4">
                <Button variant="ghost" size="icon" aria-label={`Delete ${model.name}`} onClick={() => onDelete(model)}>
                  <Trash2 className="h-4 w-4 text-destructive" />
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

function EvaluationCells({ evaluation }: { evaluation: ModelEvaluation }) {
  const { liveVersion, comparison, baseline, trainedAt, attention } = evaluation;
  const scores = scoreNextToBaseline(evaluation.taskType, evaluation.metrics, baseline);
  return (
    <>
      <td className="px-6 py-4">
        {liveVersion !== null ? (
          <Badge variant="secondary">v{liveVersion}</Badge>
        ) : (
          <span className="text-muted-foreground">None</span>
        )}
      </td>
      <td className="px-6 py-4">
        {liveVersion !== null ? (
          <>
            <BaselineGradeBadge comparison={comparison} hasBaseline={!!baseline} />
            {scores && (
              <div className="mt-1 whitespace-nowrap" data-testid="evaluation-scores">
                {scores}
              </div>
            )}
            {comparison && (
              <div className="mt-1 text-xs text-muted-foreground">
                {comparison.text} ({comparison.baselineLabel})
              </div>
            )}
            {isCrossValidated(evaluation) && (
              <div className="mt-1 text-xs text-muted-foreground" data-testid="evaluation-cross-validated">
                Scored by cross-validation, not on a validation split
              </div>
            )}
          </>
        ) : (
          "—"
        )}
      </td>
      <td className="px-6 py-4 whitespace-nowrap">
        <span
          title={
            trainedAt
              ? `Trained ${formatDateTime(trainedAt)}`
              : evaluation.knownSince
                ? `The training date wasn't recorded. The file already existed on ${formatDateTime(evaluation.knownSince)}`
                : undefined
          }
        >
          {describeModelAge(evaluation) ?? "—"}
        </span>
      </td>
      <td className="px-6 py-4">
        {attention.length === 0 ? (
          <span className="flex items-center gap-2 text-muted-foreground">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-green-600" aria-hidden />
            Nothing needs attention
          </span>
        ) : (
          <ul className="space-y-2">
            {attention.map(({ level, title, action }) => (
              <li key={title} className="flex items-start gap-2">
                {level === "serious" ? (
                  <CircleAlert className="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-label="Serious" />
                ) : (
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" aria-label="Warning" />
                )}
                <span>
                  <span className="font-medium">{title}.</span> <span className="text-muted-foreground">{action}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </td>
    </>
  );
}
