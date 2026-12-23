import type { MLModel } from '@/interfaces/ml-model.interface';
import { getModelPipelineRuns } from '@/services/mlModelPipelines';
import { BaselineMetrics, extractBaseline } from './baselineGrade';

export interface RegressionMetrics {
  rmse?: number;
  mae?: number;
  r2_score?: number;
  mse?: number;
}

export interface ClassificationMetrics {
  accuracy?: number;
  precision?: number;
  recall?: number;
  f1_score?: number;
}

export type MLTaskType = 'regression' | 'classification';
export type ModelMetrics = RegressionMetrics & ClassificationMetrics;

export interface ModelEvaluationMetrics {
  taskType: MLTaskType | null;
  metrics: ModelMetrics;
  // Scores that aren't among the usual ones of its task type, by their own names.
  otherMetrics?: Record<string, number>;
  // The naive forecast scored on the same validation rows (GEN-81), when the
  // model was trained after it was added.
  baseline?: BaselineMetrics;
  // How the stored scores were made (training_metrics.scoring), when recorded.
  scoring?: Record<string, unknown>;
}

export function extractTrainingMetrics(
  metricValues: Record<string, unknown> | null | undefined
): ModelEvaluationMetrics {
  const metrics = metricValues ?? {};

  if (typeof metrics.accuracy === 'number') {
    return {
      taskType: 'classification',
      metrics: {
        accuracy: metrics.accuracy,
        precision: typeof metrics.precision === 'number' ? metrics.precision : undefined,
        recall: typeof metrics.recall === 'number' ? metrics.recall : undefined,
        f1_score: typeof metrics.f1_score === 'number' ? metrics.f1_score : undefined,
      },
    };
  }

  if (typeof metrics.mse === 'number' || typeof metrics.r2_score === 'number') {
    const mse = typeof metrics.mse === 'number' ? metrics.mse : undefined;
    const rmse = typeof metrics.rmse === 'number' ? metrics.rmse : mse !== undefined ? Math.sqrt(mse) : undefined;
    return {
      taskType: 'regression',
      metrics: {
        mse,
        rmse,
        mae: typeof metrics.mae === 'number' ? metrics.mae : undefined,
        r2_score: typeof metrics.r2_score === 'number' ? metrics.r2_score : undefined,
      },
    };
  }

  return { taskType: null, metrics: {} };
}

const TASK_METRICS: Record<MLTaskType, (keyof ModelMetrics)[]> = {
  regression: ['rmse', 'mae', 'r2_score', 'mse'],
  classification: ['accuracy', 'precision', 'recall', 'f1_score'],
};

/** Scores read as the given task type, whatever they are called. No task type when there are none. */
function readAs(taskType: MLTaskType, scores: Record<string, unknown> | null | undefined): ModelEvaluationMetrics {
  const numbers = Object.entries(scores ?? {}).filter(
    (entry): entry is [string, number] => typeof entry[1] === 'number' && Number.isFinite(entry[1])
  );
  if (numbers.length === 0) return { taskType: null, metrics: {} };
  const usual = (key: string) => (TASK_METRICS[taskType] as string[]).includes(key);
  const metrics: ModelMetrics = Object.fromEntries(numbers.filter(([key]) => usual(key)));
  if (taskType === 'regression' && metrics.rmse === undefined && metrics.mse !== undefined) {
    metrics.rmse = Math.sqrt(metrics.mse);
  }
  const others = numbers.filter(([key]) => !usual(key));
  return { taskType, metrics, ...(others.length ? { otherMetrics: Object.fromEntries(others) } : {}) };
}

/** Scores with the baseline scored next to them and how they were made, when recorded. */
function withDetails(
  scores: unknown,
  baselineScores: unknown,
  scoring: unknown,
  taskType?: MLTaskType | null
): ModelEvaluationMetrics {
  const values = scores as Record<string, unknown> | null | undefined;
  const extracted = taskType ? readAs(taskType, values) : extractTrainingMetrics(values);
  const baseline = extractBaseline(baselineScores);
  return {
    ...extracted,
    ...(baseline ? { baseline } : {}),
    ...(extracted.taskType && typeof scoring === 'object' && scoring !== null
      ? { scoring: scoring as Record<string, unknown> }
      : {}),
  };
}

function extractPipelineRunMetrics(executionOutput: Record<string, unknown> | undefined): ModelEvaluationMetrics {
  const output = (executionOutput?.output ?? {}) as Record<string, unknown>;
  return withDetails(output.metrics, output.baseline, output.scoring);
}

/**
 * Scores as a model or version stores them, with their baseline and how they were made.
 * Read as the task type known for it; without one, the metric names decide.
 */
export function extractStoredMetrics(
  trainingMetrics: Record<string, unknown> | null | undefined,
  taskType?: MLTaskType | null
): ModelEvaluationMetrics {
  return withDetails(trainingMetrics, trainingMetrics?.baseline, trainingMetrics?.scoring, taskType);
}

/** Scored by cross-validation on its training rows: not comparable with a validation split's scores. */
export const isCrossValidated = ({ scoring }: Pick<ModelEvaluationMetrics, 'scoring'>): boolean =>
  scoring?.method === 'cross_validation';

export async function getModelEvaluationMetrics(model: MLModel): Promise<ModelEvaluationMetrics> {
  const stored = extractStoredMetrics(model.training_metrics);
  // Any stored value is final: an empty object means the model's current file has
  // no validation metrics, so an older run's metrics must not stand in for it.
  if (model.training_metrics != null) return stored;

  // Compatibility for models created before training_metrics was introduced.
  // New Train Model runs and promoted pipeline runs use the model field directly.
  const runs = await getModelPipelineRuns(model.id);
  const latestCompleted = runs.find((run) => run.status === 'completed');
  return latestCompleted ? extractPipelineRunMetrics(latestCompleted.execution_output) : stored;
}
