import React, { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { Badge } from "@/components/badge";
import { Button } from "@/components/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/select";
import { Skeleton } from "@/components/skeleton";
import { useCanOpenModel } from "@/views/TestSuites/hooks/useCanOpenModel";
import { formatDateTime } from "@/helpers/utils";
import type { MLModel } from "@/interfaces/ml-model.interface";
import { cn } from "@/lib/utils";
import type { MLModelEvaluation, MLModelVersion } from "@/services/mlModels";
import { modelVersionsQuery } from "@/views/MLModels/helpers/modelVersionsQuery";
import type { ComparedRow } from "@/views/MLModels/helpers/recipe";
import type { Scored } from "../helpers/modelAttention";
import { comparableVersions, compareWithLive, VersionVerdict } from "../helpers/versionComparison";
import { BaselineGradeBadge } from "./BaselineGradeBadge";

const SOURCE_LABEL: Record<MLModelVersion["source"], string> = {
  training: "Trained",
  upload: "Uploaded",
  edit: "Edited",
  migration: "Existing model",
};

const VERDICT_STYLE: Record<NonNullable<VersionVerdict["result"]> | "unknown", string> = {
  better: "border-green-600/40 bg-green-50 dark:bg-green-500/10",
  worse: "border-destructive/40 bg-destructive/10",
  same: "bg-muted",
  unknown: "border-amber-300 bg-amber-50 dark:bg-amber-500/10",
};

/** A model's live version and one of its candidates, side by side (GEN-102). */
export const CompareWithLiveDialog: React.FC<{
  model: MLModel | null;
  /** The candidate to open with; the newest when it is no longer one. */
  candidateNumber: number | null;
  /** The model's row in the table. */
  evaluation: MLModelEvaluation | undefined;
  onClose: () => void;
}> = ({ model, candidateNumber, evaluation, onClose }) => (
  <Dialog open={model !== null} onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[85vh] max-w-3xl overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{model?.name}: live version and candidate</DialogTitle>
        <DialogDescription>Each version's scores, with the baseline scored on the same rows.</DialogDescription>
      </DialogHeader>
      {model && (
        <Comparison key={model.id} model={model} candidateNumber={candidateNumber} evaluation={evaluation} />
      )}
    </DialogContent>
  </Dialog>
);

function Comparison({
  model,
  candidateNumber,
  evaluation,
}: {
  model: MLModel;
  candidateNumber: number | null;
  evaluation: MLModelEvaluation | undefined;
}) {
  const canOpenModel = useCanOpenModel();
  const [picked, setPicked] = useState(candidateNumber);
  // Re-read on opening: a promotion or a new run may have changed the versions.
  const query = useQuery({ ...modelVersionsQuery(model.id), staleTime: 0, refetchOnMount: "always" });

  if (query.isPending) return <Skeleton className="h-48 w-full" />;
  if (query.isError) {
    return (
      <div className="flex items-center justify-between gap-3" role="alert">
        <p className="text-sm text-destructive">Couldn't load this model's versions.</p>
        <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  const { live, candidates } = comparableVersions(query.data, evaluation);
  const candidate = candidates.find((v) => v.version_number === picked) ?? candidates[0];
  if (!live || !candidate) {
    return (
      <p className="text-sm text-muted-foreground">
        {live ? "This model has no candidate waiting any more." : "This model has no live version to compare with."}
      </p>
    );
  }

  const { verdict, scores, differences, ...scored } = compareWithLive(live, candidate, evaluation);
  return (
    <div className="space-y-4" data-testid="compare-with-live">
      {candidates.length > 1 && (
        <div className="flex items-center gap-2 text-sm">
          <span className="text-muted-foreground">Candidate</span>
          <Select value={String(candidate.version_number)} onValueChange={(value) => setPicked(Number(value))}>
            <SelectTrigger className="w-64" aria-label="Candidate to compare">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {candidates.map((v) => (
                <SelectItem key={v.id} value={String(v.version_number)}>
                  v{v.version_number} · {formatDateTime(v.created_at)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}

      <div
        className={cn("rounded-md border p-3 text-sm", VERDICT_STYLE[verdict.result ?? "unknown"])}
        data-testid="compare-verdict"
      >
        <p className="font-medium">{verdict.title}</p>
        <p className="text-muted-foreground">{verdict.detail}</p>
      </div>

      <table className="w-full table-fixed text-sm">
        <thead>
          <tr className="border-b text-left align-top">
            <th className="w-40 py-2" />
            <VersionHeading version={live} label="Live" scored={scored.live} />
            <VersionHeading version={candidate} label="Candidate" scored={scored.candidate} />
          </tr>
        </thead>
        {scores.map((section) => (
          <Rows key={section.title} title={section.title} rows={section.rows} />
        ))}
        {differences.length > 0 && <Rows title="What else differs" rows={differences} />}
      </table>

      {canOpenModel && (
        <Link to={`/ml-models/${model.id}`} className="inline-block text-sm font-medium hover:underline">
          Open the model to promote v{candidate.version_number}
        </Link>
      )}
    </div>
  );
}

function VersionHeading({ version, label, scored }: { version: MLModelVersion; label: string; scored: Scored }) {
  return (
    <th className="space-y-1 py-2 pr-4 font-normal">
      <div className="flex items-center gap-2">
        <span className="font-medium">v{version.version_number}</span>
        <Badge variant={label === "Live" ? "default" : "outline"}>{label}</Badge>
      </div>
      <div className="text-xs text-muted-foreground">
        {SOURCE_LABEL[version.source] ?? version.source} {formatDateTime(version.created_at)}
      </div>
      {scored.taskType && <BaselineGradeBadge comparison={scored.comparison} hasBaseline={!!scored.baseline} />}
    </th>
  );
}

function Rows({ title, rows }: { title: string; rows: ComparedRow[] }) {
  return (
    <tbody>
      <tr>
        <th colSpan={3} scope="rowgroup" className="pb-1 pt-4 text-left font-semibold">
          {title}
        </th>
      </tr>
      {rows.map((row) => (
        <tr key={row.label} className="align-top">
          <th scope="row" className="py-1 pr-2 text-left font-normal text-muted-foreground">
            {row.label}
          </th>
          {row.values.map((value, i) => (
            <td key={i} className="break-words py-1 pr-4">
              {value}
            </td>
          ))}
        </tr>
      ))}
    </tbody>
  );
}
