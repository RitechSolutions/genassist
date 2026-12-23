import React, { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "react-hot-toast";
import { BarChart3, Loader2, Scale, Trash2 } from "lucide-react";

import { PageLayout } from "@/components/PageLayout";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/badge";
import { Button } from "@/components/button";
import { Checkbox } from "@/components/checkbox";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/select";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/dialog";
import { PageListSkeleton } from "@/components/skeletons";

import {
  deleteMLModel,
  getAllMLModels,
  getMLModel,
  getMLModelEvaluations,
  getMLModelVersions,
} from "@/services/mlModels";
import { MLModel } from "@/interfaces/ml-model.interface";
import { modelTypeLabel as getModelTypeLabel } from "@/views/MLModels/helpers/modelTypes";
import { scoringLabel } from "@/views/MLModels/helpers/recipe";
import {
  ClassificationMetrics,
  getModelEvaluationMetrics,
  isCrossValidated,
  MLTaskType,
  RegressionMetrics,
} from "@/views/TestSuites/helpers/mlModelEvaluation";
import {
  BaselineComparison,
  BaselineMetrics,
  compareToBaseline,
  describeBaseline,
} from "@/views/TestSuites/helpers/baselineGrade";
import { BaselineGradeBadge } from "@/views/TestSuites/components/BaselineGradeBadge";
import { ModelEvaluationsTable } from "@/views/TestSuites/components/ModelEvaluationsTable";
import { evaluateModel, VersionScores, versionScores } from "@/views/TestSuites/helpers/modelAttention";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";

interface EvaluationResult {
  model: MLModel;
  taskType: MLTaskType | null;
  metrics: RegressionMetrics & ClassificationMetrics;
  otherMetrics?: Record<string, number>;
  baseline?: BaselineMetrics;
  // How the scores were made (training_metrics.scoring).
  scoring?: Record<string, unknown>;
  // With the ML redesign on: the versions to choose from, and the one shown
  // (none when the model has no live version and none was chosen).
  versions?: VersionScores[];
  shown?: VersionScores;
  // Why versions have no scores (their score notes) by version number, when known.
  scoreNotes?: Map<number, string | null>;
}

/** The result showing one of its versions. */
function showVersion(result: EvaluationResult, shown: VersionScores | undefined): EvaluationResult {
  const { taskType = null, metrics = {}, otherMetrics, baseline, scoring } = shown ?? {};
  return { ...result, shown, taskType, metrics, otherMetrics, baseline, scoring };
}

/** Why the model's versions have no scores, from their score notes; empty when not known. */
async function versionScoreNotes(modelId: string): Promise<Map<number, string | null>> {
  try {
    const versions = await getMLModelVersions(modelId);
    return new Map(versions.map((version) => [version.version_number, version.score_note ?? null]));
  } catch {
    return new Map();
  }
}

/** Why the shown version has no scores to show, and what to do about it. */
function notScoredText({ versions, shown, scoreNotes }: EvaluationResult): string {
  if (!shown) {
    return versions?.length
      ? "This model has no live version. Choose a version to see its scores."
      : "This model has no live version. Train it or upload a file.";
  }
  const name = shown.stage === "live" ? "The live version of this model" : `v${shown.versionNumber}`;
  const note = scoreNotes?.get(shown.versionNumber);
  return `${name} has no stored scores${note ? ` (${note})` : ""}. Retrain the model to store its scores.`;
}

const hasScores = (metrics: object): boolean => Object.values(metrics).some((value) => value !== undefined);

function formatMetric(value: number | undefined): string {
  return value === undefined ? "—" : value.toFixed(4);
}

type QualityLabel = "Excellent" | "Good" | "Fair" | "Poor";

// R² and F1/accuracy are both unitless 0-1 scores (higher = better), so the same
// band thresholds give a consistent read across model types — unlike RMSE/MAE,
// which are in the target variable's own units and can't be compared across models.
function getQualityRating(
  taskType: MLTaskType | null,
  metrics: RegressionMetrics & ClassificationMetrics
): { label: QualityLabel; score: number } | null {
  if (taskType === "regression") {
    const score = metrics.r2_score;
    if (score === undefined) return null;
    if (score >= 0.9) return { label: "Excellent", score };
    if (score >= 0.7) return { label: "Good", score };
    if (score >= 0.5) return { label: "Fair", score };
    return { label: "Poor", score };
  }
  if (taskType === "classification") {
    const score = metrics.f1_score ?? metrics.accuracy;
    if (score === undefined) return null;
    if (score >= 0.9) return { label: "Excellent", score };
    if (score >= 0.75) return { label: "Good", score };
    if (score >= 0.6) return { label: "Fair", score };
    return { label: "Poor", score };
  }
  return null;
}

function QualityBadge({ label }: { label: QualityLabel }) {
  const styles: Record<QualityLabel, string> = {
    Excellent: "border-transparent bg-green-600 text-white hover:bg-green-600/80",
    Good: "border-transparent bg-blue-600 text-white hover:bg-blue-600/80",
    Fair: "border-transparent bg-amber-500 text-white hover:bg-amber-500/80",
    Poor: "border-transparent bg-destructive text-destructive-foreground hover:bg-destructive/80",
  };
  return <Badge className={styles[label]}>{label}</Badge>;
}

interface RankedModel {
  model: MLModel;
  taskType: MLTaskType;
  metrics: RegressionMetrics & ClassificationMetrics;
  quality: QualityLabel;
  score: number;
  rankInGroup: number;
  comparison: BaselineComparison | null;
  hasBaseline: boolean;
  // How its scores were made (training_metrics.scoring).
  scoring: Record<string, unknown> | undefined;
}

/** What Compare models shows of a model. */
type ComparedModel = Pick<RankedModel, "model" | "metrics" | "comparison" | "hasBaseline" | "scoring"> &
  Partial<Pick<RankedModel, "quality">> & { otherMetrics?: Record<string, number> };

/** The grade a model shows: against its baseline with the ML redesign on, else the fixed bands. */
function ModelGrade({ byBaseline, entry }: { byBaseline: boolean; entry: ComparedModel }) {
  return byBaseline ? (
    <BaselineGradeBadge comparison={entry.comparison} hasBaseline={entry.hasBaseline} />
  ) : entry.quality ? (
    <QualityBadge label={entry.quality} />
  ) : null;
}

const MLModelEvaluationsPage: React.FC = () => {
  // GEN-81: grade against a baseline instead of fixed R² bands. GEN-101: also
  // show one evaluation per model instead of the rankings and the model list.
  const gradeByBaseline = useFeatureFlagVisible(FeatureFlags.WORKFLOW.ML_REDESIGN);
  const [models, setModels] = useState<MLModel[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [hasError, setHasError] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [isEvaluating, setIsEvaluating] = useState(false);
  const [result, setResult] = useState<EvaluationResult | null>(null);
  const [evaluateError, setEvaluateError] = useState<string | null>(null);
  const [rankings, setRankings] = useState<RankedModel[]>([]);
  const [isLoadingRankings, setIsLoadingRankings] = useState(false);
  const [rankingsError, setRankingsError] = useState<string | null>(null);
  const [modelPendingDelete, setModelPendingDelete] = useState<MLModel | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);
  const [isCompareOpen, setIsCompareOpen] = useState(false);

  // Always re-read on opening: a run or a promotion may have changed it since.
  const evaluationsQuery = useQuery({
    queryKey: ["ml-model-evaluations"],
    queryFn: getMLModelEvaluations,
    enabled: gradeByBaseline,
    staleTime: 0,
  });
  const evaluations = useMemo(
    () => evaluationsQuery.data && new Map(evaluationsQuery.data.map((e) => [e.model_id, evaluateModel(e)])),
    [evaluationsQuery.data]
  );

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      setIsLoading(true);
      setHasError(false);
      try {
        const data = await getAllMLModels();
        if (!cancelled) setModels(data);
      } catch {
        if (!cancelled) setHasError(true);
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (models.length === 0 || gradeByBaseline) return;
    let cancelled = false;

    const loadRankings = async () => {
      setIsLoadingRankings(true);
      setRankingsError(null);
      try {
        const perModel = await Promise.all(
          models.map(async (model) => {
            const { taskType, metrics, baseline, scoring } = await getModelEvaluationMetrics(model);
            if (!taskType) return null;
            const rating = getQualityRating(taskType, metrics);
            if (!rating) return null;
            const comparison = compareToBaseline(taskType, metrics, baseline);
            return {
              model,
              taskType,
              metrics,
              quality: rating.label,
              score: rating.score,
              comparison,
              hasBaseline: !!baseline,
              scoring,
            };
          })
        );
        if (cancelled) return;

        const sorted = perModel
          .filter((r): r is Omit<RankedModel, "rankInGroup"> => r !== null)
          .sort((a, b) => {
            if (a.taskType !== b.taskType) return a.taskType.localeCompare(b.taskType);
            return b.score - a.score;
          });

        const groupCounts: Partial<Record<MLTaskType, number>> = {};
        const ranked: RankedModel[] = sorted.map((entry) => {
          // Compare shows it with a label; its scores don't rank next to a validation split's.
          if (isCrossValidated(entry)) return { ...entry, rankInGroup: 0 };
          groupCounts[entry.taskType] = (groupCounts[entry.taskType] ?? 0) + 1;
          return { ...entry, rankInGroup: groupCounts[entry.taskType]! };
        });
        setRankings(ranked);
      } catch (error) {
        if (!cancelled) {
          setRankingsError(error instanceof Error ? error.message : "Failed to load model rankings.");
        }
      } finally {
        if (!cancelled) setIsLoadingRankings(false);
      }
    };
    void loadRankings();
    return () => {
      cancelled = true;
    };
  }, [models, gradeByBaseline]);

  // With the switch on, Compare shows the live versions' evaluations, as the table does.
  const compared = useMemo<ComparedModel[]>(() => {
    if (!gradeByBaseline) return rankings;
    return models.flatMap((model) => {
      const evaluation = evaluations?.get(model.id);
      if (!evaluation?.taskType) return [];
      const { metrics, otherMetrics, comparison, baseline, scoring } = evaluation;
      return [{ model, metrics, otherMetrics, comparison, hasBaseline: !!baseline, scoring }];
    });
  }, [gradeByBaseline, rankings, models, evaluations]);
  const ranked = useMemo(() => rankings.filter((entry) => !isCrossValidated(entry)), [rankings]);

  const filteredModels = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    if (!query) return models;
    return models.filter((m) => m.name.toLowerCase().includes(query));
  }, [models, searchQuery]);

  const toggleSelected = (modelId: string) => {
    setSelectedIds((prev) =>
      prev.includes(modelId) ? prev.filter((id) => id !== modelId) : [...prev, modelId]
    );
  };

  const handleDelete = async () => {
    if (!modelPendingDelete) return;
    setIsDeleting(true);
    try {
      await deleteMLModel(modelPendingDelete.id);
      setModels((prev) => prev.filter((m) => m.id !== modelPendingDelete.id));
      setSelectedIds((prev) => prev.filter((id) => id !== modelPendingDelete.id));
      setRankings((prev) => prev.filter((r) => r.model.id !== modelPendingDelete.id));
      if (result?.model.id === modelPendingDelete.id) setResult(null);
      setModelPendingDelete(null);
    } catch {
      toast.error("Failed to delete ML model.");
    } finally {
      setIsDeleting(false);
    }
  };

  const handleEvaluate = async () => {
    const listed = models.find((m) => m.id === selectedIds[0]);
    if (!listed) return;

    setIsEvaluating(true);
    setEvaluateError(null);
    setResult(null);
    try {
      if (gradeByBaseline) {
        const { data, error } = await evaluationsQuery.refetch();
        if (error) throw error;
        const current = data?.find((e) => e.model_id === listed.id);
        if (!current) throw new Error("This model no longer exists.");
        const versions = versionScores(current);
        // A version with no scores says why (its note).
        const scoreNotes = versions.every((v) => v.taskType) ? undefined : await versionScoreNotes(listed.id);
        const live = versions.find((v) => v.stage === "live");
        setResult(showVersion({ model: listed, taskType: null, metrics: {}, versions, scoreNotes }, live));
        return;
      }
      // The list is loaded with the page; re-read the model so a retrain or
      // promotion since then shows its current metrics.
      const model = (await getMLModel(listed.id)) ?? listed;
      const { taskType, metrics, baseline, scoring } = await getModelEvaluationMetrics(model);
      setResult({ model, taskType, metrics, baseline, scoring });
    } catch (error) {
      setEvaluateError(error instanceof Error ? error.message : "Failed to fetch pipeline runs for this model.");
    } finally {
      setIsEvaluating(false);
    }
  };

  return (
    <PageLayout>
      <PageHeader
        title="Evaluate ML models"
        subtitle={
          gradeByBaseline
            ? "How each model's live version is doing, and what needs attention."
            : "Select a model to view the metrics captured during its last training run."
        }
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        searchPlaceholder="Search models..."
      />

      {!gradeByBaseline && (
        <div className="rounded-lg border bg-card dark:bg-zinc-900 overflow-hidden">
          <div className="px-6 py-3 border-b bg-muted text-sm font-semibold">Model rankings</div>
          {isLoadingRankings ? (
            <PageListSkeleton variant="standard" bordered={false} />
          ) : rankingsError ? (
            <div className="px-6 py-4 text-sm text-destructive">Couldn't load rankings: {rankingsError}</div>
          ) : ranked.length === 0 ? (
            <div className="px-6 py-4 text-sm text-muted-foreground">
              No models with a completed training run yet. Rankings appear once at least one model has trained
              successfully.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b bg-muted text-left text-xs font-medium text-muted-foreground">
                    <th className="px-6 py-3 font-medium w-10">#</th>
                    <th className="px-6 py-3 font-medium">Model</th>
                    <th className="px-6 py-3 font-medium">Task</th>
                    <th className="px-6 py-3 font-medium">Primary metric</th>
                    <th className="px-6 py-3 font-medium">Quality</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {ranked.map((entry, index) => {
                    const isNewGroup = index > 0 && ranked[index - 1].taskType !== entry.taskType;
                    return (
                      <tr key={entry.model.id} className={isNewGroup ? "border-t-2 border-border" : ""}>
                        <td className="px-6 py-4 text-muted-foreground">{entry.rankInGroup}</td>
                        <td className="px-6 py-4 font-medium">{entry.model.name}</td>
                        <td className="px-6 py-4">
                          <Badge variant="secondary">
                            {entry.taskType === "regression" ? "Regression" : "Classification"}
                          </Badge>
                        </td>
                        <td className="px-6 py-4 text-muted-foreground">
                          {entry.taskType === "regression"
                            ? `R² = ${formatMetric(entry.metrics.r2_score)}`
                            : `F1 = ${formatMetric(entry.metrics.f1_score ?? entry.metrics.accuracy)}`}
                        </td>
                        <td className="px-6 py-4">
                          <ModelGrade byBaseline={gradeByBaseline} entry={entry} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      <div className="flex items-center justify-between">
        <p className="text-sm text-muted-foreground">
          {selectedIds.length === 0
            ? "No model selected"
            : `${selectedIds.length} model${selectedIds.length > 1 ? "s" : ""} selected`}
        </p>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            onClick={() => setIsCompareOpen(true)}
            disabled={selectedIds.length < 2 || (gradeByBaseline && !evaluations)}
          >
            <Scale className="h-4 w-4 mr-2" />
            Compare models
          </Button>
          <Button onClick={handleEvaluate} disabled={selectedIds.length !== 1 || isEvaluating}>
            {isEvaluating ? (
              <>
                <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                Evaluating…
              </>
            ) : (
              "Evaluate model"
            )}
          </Button>
        </div>
      </div>

      <div className="rounded-lg border bg-card dark:bg-zinc-900 overflow-hidden">
        {isLoading ? (
          <PageListSkeleton variant="standard" bordered={false} />
        ) : hasError ? (
          <div className="py-16 text-center">
            <p className="text-sm text-muted-foreground mb-3">Couldn't load ML models.</p>
          </div>
        ) : filteredModels.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 gap-4 text-center">
            <div className="rounded-full bg-muted p-4">
              <BarChart3 className="h-12 w-12 text-muted-foreground" />
            </div>
            <h3 className="font-medium text-lg">No ML models found</h3>
            <p className="text-sm text-muted-foreground max-w-sm">
              {searchQuery
                ? "No models match your search."
                : "Add an ML model under Connect > ML Models to evaluate it here."}
            </p>
          </div>
        ) : gradeByBaseline && evaluationsQuery.isError && !evaluations ? (
          <div className="flex flex-col items-center gap-3 py-16 text-center">
            <p className="text-sm text-destructive">Couldn't load the evaluations.</p>
            <Button variant="outline" onClick={() => void evaluationsQuery.refetch()}>
              Try again
            </Button>
          </div>
        ) : gradeByBaseline ? (
          <>
            {evaluationsQuery.isError && (
              <div className="flex items-center justify-between gap-3 border-b px-6 py-3" role="alert">
                <p className="text-sm text-destructive">Couldn't refresh the evaluations. These may be out of date.</p>
                <Button variant="outline" size="sm" onClick={() => void evaluationsQuery.refetch()}>
                  Try again
                </Button>
              </div>
            )}
            <ModelEvaluationsTable
              models={filteredModels}
              evaluations={evaluations}
              selectedIds={selectedIds}
              onToggle={toggleSelected}
              onDelete={setModelPendingDelete}
            />
          </>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b bg-muted text-left text-xs font-medium text-muted-foreground">
                  <th className="px-6 py-3 font-medium w-10" />
                  <th className="px-6 py-3 font-medium">Model</th>
                  <th className="px-6 py-3 font-medium">Type</th>
                  <th className="px-6 py-3 font-medium">Target variable</th>
                  <th className="px-6 py-3 font-medium">Features</th>
                  <th className="px-6 py-3 font-medium w-10" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {filteredModels.map((model) => (
                  <tr
                    key={model.id}
                    className="hover:bg-muted transition-colors cursor-pointer"
                    onClick={() => toggleSelected(model.id)}
                  >
                    <td className="px-6 py-4" onClick={(e) => e.stopPropagation()}>
                      <Checkbox
                        checked={selectedIds.includes(model.id)}
                        onCheckedChange={() => toggleSelected(model.id)}
                        id={`model-${model.id}`}
                      />
                    </td>
                    <td className="px-6 py-4 font-medium">{model.name}</td>
                    <td className="px-6 py-4">
                      <Badge variant="secondary">{getModelTypeLabel(model.model_type)}</Badge>
                    </td>
                    <td className="px-6 py-4 text-muted-foreground">{model.target_variable}</td>
                    <td className="px-6 py-4 text-muted-foreground">{model.features?.length ?? 0}</td>
                    <td className="px-6 py-4" onClick={(e) => e.stopPropagation()}>
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={`Delete ${model.name}`}
                        onClick={() => setModelPendingDelete(model)}
                      >
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {evaluateError && (
        <div className="rounded-lg border border-destructive/50 bg-destructive/10 px-6 py-4 text-sm text-destructive">
          Couldn't evaluate this model: {evaluateError}
        </div>
      )}

      {result && (
        <div className="rounded-lg border bg-card dark:bg-zinc-900 overflow-hidden">
          <div className="px-6 py-3 border-b bg-muted text-sm font-semibold flex items-center gap-2">
            {result.model.name}
            <Badge variant="secondary">{getModelTypeLabel(result.shown?.modelType ?? result.model.model_type)}</Badge>
            {(() => {
              if (gradeByBaseline) {
                return result.taskType ? (
                  <BaselineGradeBadge
                    comparison={compareToBaseline(result.taskType, result.metrics, result.baseline)}
                    hasBaseline={!!result.baseline}
                  />
                ) : null;
              }
              const rating = getQualityRating(result.taskType, result.metrics);
              return rating ? <QualityBadge label={rating.label} /> : null;
            })()}
            {gradeByBaseline && !!result.versions?.length && (
              <div className="ml-auto w-48 font-normal">
                <Select
                  value={result.shown ? String(result.shown.versionNumber) : ""}
                  onValueChange={(value) =>
                    setResult(showVersion(result, result.versions?.find((v) => String(v.versionNumber) === value)))
                  }
                >
                  <SelectTrigger aria-label="Version" data-testid="evaluation-version">
                    <SelectValue placeholder="Choose a version" />
                  </SelectTrigger>
                  <SelectContent>
                    {result.versions.map(({ versionNumber, stage }) => (
                      <SelectItem key={versionNumber} value={String(versionNumber)}>
                        v{versionNumber} ({stage})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </div>

          {gradeByBaseline && result.baseline && (() => {
            const comparison = compareToBaseline(result.taskType, result.metrics, result.baseline);
            const baselineScore =
              result.taskType === "regression"
                ? `RMSE ${formatMetric(result.baseline.rmse)}, R² ${formatMetric(result.baseline.r2_score)}`
                : `Accuracy ${formatMetric(result.baseline.accuracy)}, F1 ${formatMetric(result.baseline.f1_score)}`;
            return (
              <div className="px-6 py-3 border-b text-sm text-muted-foreground" data-testid="baseline-comparison">
                Baseline ({result.baseline.label ? describeBaseline(result.baseline) : "naive forecast"}, same validation rows): {baselineScore}.
                {comparison && <span className="font-medium text-foreground"> {comparison.text}.</span>}
              </div>
            );
          })()}

          {(gradeByBaseline || isCrossValidated(result)) && result.taskType && scoringLabel(result.scoring) && (
            <div className="px-6 py-3 border-b text-sm text-muted-foreground" data-testid="scored-by">
              {result.shown?.stage === "live"
                ? "Live version scored by"
                : result.shown
                  ? `v${result.shown.versionNumber} scored by`
                  : "Scored by"}
              : {scoringLabel(result.scoring)}.
            </div>
          )}

          {gradeByBaseline && result.taskType && (
            <div className="px-6 py-3 border-b text-sm text-muted-foreground" data-testid="task-type">
              {result.taskType === "regression" ? "Regression" : "Classification"} model
            </div>
          )}

          {result.taskType === "regression" && hasScores(result.metrics) && (
            <div className="grid grid-cols-2 sm:grid-cols-4 divide-x divide-border">
              <MetricTile label="RMSE" value={formatMetric(result.metrics.rmse)} />
              <MetricTile label="MAE" value={formatMetric(result.metrics.mae)} />
              <MetricTile label="R²" value={formatMetric(result.metrics.r2_score)} />
              <MetricTile label="MSE" value={formatMetric(result.metrics.mse)} />
            </div>
          )}

          {result.taskType === "classification" && hasScores(result.metrics) && (
            <div className="grid grid-cols-2 sm:grid-cols-4 divide-x divide-border">
              <MetricTile label="Accuracy" value={formatMetric(result.metrics.accuracy)} />
              <MetricTile label="Precision" value={formatMetric(result.metrics.precision)} />
              <MetricTile label="Recall" value={formatMetric(result.metrics.recall)} />
              <MetricTile label="F1" value={formatMetric(result.metrics.f1_score)} />
            </div>
          )}

          {result.otherMetrics && (
            <div className="grid grid-cols-2 sm:grid-cols-4 divide-x divide-border" data-testid="other-metrics">
              {Object.entries(result.otherMetrics).map(([name, value]) => (
                <MetricTile key={name} label={name} value={formatMetric(value)} />
              ))}
            </div>
          )}

          {result.taskType === null && (
            <div className="px-6 py-4 text-sm text-muted-foreground" data-testid="not-scored">
              {gradeByBaseline
                ? notScoredText(result)
                : "No training metrics are available for this model. Train it with validation data to generate metrics."}
            </div>
          )}
        </div>
      )}

      <ConfirmDialog
        isOpen={!!modelPendingDelete}
        onOpenChange={(open) => {
          if (!open) setModelPendingDelete(null);
        }}
        onConfirm={handleDelete}
        isInProgress={isDeleting}
        itemName={modelPendingDelete?.name ?? ""}
        title="Delete ML model"
      />

      <CompareModelsDialog
        isOpen={isCompareOpen}
        onOpenChange={setIsCompareOpen}
        models={models.filter((m) => selectedIds.includes(m.id))}
        rankings={compared}
        gradeByBaseline={gradeByBaseline}
      />
    </PageLayout>
  );
};

function CompareModelsDialog({
  isOpen,
  onOpenChange,
  models,
  rankings,
  gradeByBaseline,
}: {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  models: MLModel[];
  rankings: ComparedModel[];
  gradeByBaseline: boolean;
}) {
  const selected = rankings.filter((entry) => models.some((model) => model.id === entry.model.id));
  const otherNames = [...new Set(selected.flatMap((entry) => Object.keys(entry.otherMetrics ?? {})))];
  const rows: Array<{
    label: string;
    get: (m: RegressionMetrics & ClassificationMetrics, other?: Record<string, number>) => string;
  }> = [
    { label: "RMSE", get: (m) => formatMetric(m.rmse) },
    { label: "MAE", get: (m) => formatMetric(m.mae) },
    { label: "R²", get: (m) => formatMetric(m.r2_score) },
    { label: "MSE", get: (m) => formatMetric(m.mse) },
    { label: "Accuracy", get: (m) => formatMetric(m.accuracy) },
    { label: "Precision", get: (m) => formatMetric(m.precision) },
    { label: "Recall", get: (m) => formatMetric(m.recall) },
    { label: "F1", get: (m) => formatMetric(m.f1_score) },
    ...otherNames.map((name) => ({
      label: name,
      get: (_: RegressionMetrics & ClassificationMetrics, other?: Record<string, number>) => formatMetric(other?.[name]),
    })),
  ];

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>Compare models</DialogTitle>
        </DialogHeader>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs font-medium text-muted-foreground">
                <th className="py-2 pr-4 font-medium">Metric</th>
                {models.map((model) => (
                  <th key={model.id} className="py-2 px-4 font-medium">
                    <div className="flex flex-col gap-1">
                      <span className="text-foreground">{model.name}</span>
                      {(() => {
                        const entry = rankings.find((r) => r.model.id === model.id);
                        return entry ? (
                          <>
                            <ModelGrade byBaseline={gradeByBaseline} entry={entry} />
                            {isCrossValidated(entry) && (
                              <span className="font-normal" data-testid="compare-cross-validated">
                                Scored by {scoringLabel(entry.scoring)}
                              </span>
                            )}
                          </>
                        ) : (
                          <Badge variant="secondary">No data</Badge>
                        );
                      })()}
                    </div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {rows.map((row) => {
                const values = models.map((model) => {
                  const entry = rankings.find((r) => r.model.id === model.id);
                  return entry ? row.get(entry.metrics, entry.otherMetrics) : "—";
                });
                if (values.every((v) => v === "—")) return null;
                return (
                  <tr key={row.label}>
                    <td className="py-2 pr-4 text-muted-foreground">{row.label}</td>
                    {values.map((value, i) => (
                      <td key={models[i].id} className="py-2 px-4 font-medium">
                        {value}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function MetricTile({ label, value }: { label: string; value: string }) {
  return (
    <div className="px-6 py-4">
      <div className="text-xs font-medium text-muted-foreground">{label}</div>
      <div className="text-lg font-semibold">{value}</div>
    </div>
  );
}

export default MLModelEvaluationsPage;
