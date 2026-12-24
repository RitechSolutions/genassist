import React from "react";
import { useQuery } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { Badge } from "@/components/badge";
import { Skeleton } from "@/components/skeleton";
import { formatDateTime } from "@/helpers/utils";
import type { MLModel } from "@/interfaces/ml-model.interface";
import type { MLModelVersion } from "@/services/mlModels";
import { BaselineGradeBadge } from "@/views/TestSuites/components/BaselineGradeBadge";
import { evaluateModel } from "@/views/TestSuites/helpers/modelAttention";
import { evaluationOf, liveEvaluationQuery, liveVersion, promotionRule } from "../helpers/modelPage";
import type { PromoteAccess } from "../helpers/pipelineRuns";
import { mainScore } from "../helpers/recipe";
import { useRereadWhile } from "../helpers/useRereadWhile";

interface VersionsState {
  // Undefined until they load.
  versions: MLModelVersion[] | undefined;
  failed: boolean;
}

const Detail: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <div className="min-w-0">
    <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</dt>
    <dd className="mt-0.5 text-sm font-medium">{children}</dd>
  </div>
);

const Muted: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <span className="text-muted-foreground">{children}</span>
);

/** The version that answers now: its training date, score against the baseline, and since when it is live. */
export const LiveVersionSummary: React.FC<VersionsState & { modelId: string }> = ({ modelId, versions, failed }) => {
  const live = versions && liveVersion(versions);
  const evaluationQuery = useQuery({ ...liveEvaluationQuery(modelId, live?.id), enabled: !!live });
  const source = evaluationOf(evaluationQuery.data, live);
  // Another version went live between the two reads: its scores aren't this one's.
  const rereading = useRereadWhile(
    live && evaluationQuery.data && !source ? `${live.id} ${evaluationQuery.data.live_version_number}` : null,
    [
      ["ml-model-versions", modelId],
      ["ml-model-evaluations", modelId],
    ]
  );

  if (!versions) {
    return failed ? (
      <p className="text-sm text-destructive">Couldn't load the live version.</p>
    ) : (
      <Skeleton className="h-12 w-full" />
    );
  }
  if (!live) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="model-live-version">
        No version is live, so workflows can't use this model yet.
      </p>
    );
  }
  const evaluation = source ? evaluateModel(source) : null;
  const score = mainScore(source?.training_metrics);
  const loaded = (value: React.ReactNode) => {
    if (evaluation) return value;
    return evaluationQuery.isPending || rereading ? <Skeleton className="h-5 w-24" /> : <Muted>Not available</Muted>;
  };
  return (
    <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4" data-testid="model-live-version">
      <Detail label="Live version">
        <Badge>v{live.version_number}</Badge>
      </Detail>
      <Detail label="Trained">
        {loaded(
          <Muted>{evaluation?.trainedAt ? formatDateTime(evaluation.trainedAt) : "Not recorded"}</Muted>
        )}
      </Detail>
      <Detail label="Score against baseline">
        {loaded(
          <span className="flex flex-wrap items-center gap-2">
            {score ?? <Muted>Not scored</Muted>}
            <BaselineGradeBadge comparison={evaluation?.comparison} hasBaseline={!!evaluation?.baseline} />
            {evaluation?.comparison && (
              <span className="text-xs font-normal text-muted-foreground">
                {evaluation.comparison.text} ({evaluation.comparison.baselineLabel})
              </span>
            )}
            {score && !live.training_metrics && (
              // Versions and Version detail show only what the version itself stores.
              <span className="text-xs font-normal text-muted-foreground">
                From the run that trained it; the version itself has no scores.
              </span>
            )}
          </span>
        )}
      </Detail>
      <Detail label="Live since">
        <Muted>{live.promoted_at ? formatDateTime(live.promoted_at) : "Not recorded"}</Muted>
      </Detail>
    </dl>
  );
};

/** When a run of the training pipeline may go live. */
export const PromotionRuleNote: React.FC<VersionsState & { model: MLModel; access: PromoteAccess }> = ({
  model,
  versions,
  failed,
  access,
}) => {
  if (!versions) {
    return failed ? (
      <p className="text-sm text-destructive">Couldn't load when a run may go live.</p>
    ) : (
      <Skeleton className="h-16 w-full" />
    );
  }
  const rule = promotionRule(model, versions);
  return (
    <div className="flex items-start gap-3 rounded-lg border bg-muted/40 p-4 text-sm" data-testid="promotion-rule">
      <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
      <div className="space-y-1">
        <h3 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Promotion rule</h3>
        <p className="font-medium">{rule.title}</p>
        <p className="text-muted-foreground">{rule.text}</p>
        {!access.allowed && access.reason && <p className="text-muted-foreground">{access.reason}</p>}
      </div>
    </div>
  );
};
