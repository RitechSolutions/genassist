/**
 * The Train Model dialog's Model section (3.15): objective and class weights as
 * normal fields instead of JSON in Model Parameters. Each is an ordinary
 * constructor parameter of the model (the backend passes modelParameters to it
 * unchanged), so the fields read and write modelParameters directly and a
 * saved workflow opens with its values as they were.
 */
import { ML_MODEL_TYPES, MLModelTypeOption } from "@/constants/mlModelTypes";
import { onlyTaskTypeFor } from "./scoringOptions";

export type TaskKind = "regression" | "classification";

export interface ChoiceField {
  param: string; // the modelParameters key
  label: string;
  options: { value: string; label: string }[];
}

const option = (value: string, label = value) => ({ value, label });

const TREE_CRITERION: Partial<Record<TaskKind, ChoiceField>> = {
  regression: {
    param: "criterion",
    label: "Objective (split criterion)",
    options: [
      option("squared_error", "Squared error"),
      option("absolute_error", "Absolute error"),
      option("friedman_mse", "Friedman MSE"),
      option("poisson", "Poisson"),
    ],
  },
  classification: {
    param: "criterion",
    label: "Objective (split criterion)",
    options: [option("gini", "Gini"), option("entropy", "Entropy"), option("log_loss", "Log loss")],
  },
};

// Only the task types each library takes a choice for here; classification
// objectives of the boosting libraries depend on the number of classes, which
// the backend picks, so they are left to it.
const OBJECTIVES: Record<string, Partial<Record<TaskKind, ChoiceField>>> = {
  xgboost: {
    regression: {
      param: "objective",
      label: "Objective",
      options: [
        option("reg:squarederror", "Squared error"),
        option("reg:absoluteerror", "Absolute error"),
        option("reg:pseudohubererror", "Pseudo-Huber"),
        option("reg:squaredlogerror", "Squared log error"),
        option("count:poisson", "Poisson"),
        option("reg:tweedie", "Tweedie"),
      ],
    },
  },
  lightgbm: {
    regression: {
      param: "objective",
      label: "Objective",
      options: [
        option("regression", "Squared error"),
        option("regression_l1", "Absolute error"),
        option("huber", "Huber"),
        option("poisson", "Poisson"),
        option("tweedie", "Tweedie"),
      ],
    },
  },
  catboost: {
    regression: {
      param: "loss_function",
      label: "Objective",
      options: [option("RMSE"), option("MAE"), option("MAPE"), option("Poisson")],
    },
  },
  gradient_boosting: {
    regression: {
      param: "loss",
      label: "Objective",
      options: [
        option("squared_error", "Squared error"),
        option("absolute_error", "Absolute error"),
        option("huber", "Huber"),
        option("quantile", "Quantile"),
      ],
    },
  },
  random_forest: TREE_CRITERION,
  extra_trees: TREE_CRITERION,
  decision_tree: TREE_CRITERION,
};

const SKLEARN_CLASS_WEIGHT: ChoiceField = {
  param: "class_weight",
  label: "Class weights",
  options: [option("balanced", "Balanced")],
};

// Classification only.
const CLASS_WEIGHTS: Record<string, ChoiceField> = {
  random_forest: {
    ...SKLEARN_CLASS_WEIGHT,
    options: [option("balanced", "Balanced"), option("balanced_subsample", "Balanced per tree")],
  },
  extra_trees: SKLEARN_CLASS_WEIGHT,
  decision_tree: SKLEARN_CLASS_WEIGHT,
  logistic_regression: SKLEARN_CLASS_WEIGHT,
  svm: SKLEARN_CLASS_WEIGHT,
  lightgbm: SKLEARN_CLASS_WEIGHT,
  catboost: {
    param: "auto_class_weights",
    label: "Class weights",
    options: [option("Balanced"), option("SqrtBalanced", "Square-root balanced")],
  },
};

/** The task the dialog knows for sure, or undefined while it is auto-detected. */
export function knownTask(modelType: string, taskType: string | undefined): TaskKind | undefined {
  const only = onlyTaskTypeFor(modelType);
  if (only) return only;
  return taskType === "regression" || taskType === "classification" ? taskType : undefined;
}

/** The objective field for this model and task; undefined when it doesn't apply (hidden). */
export function objectiveFieldFor(modelType: string, task: TaskKind | undefined): ChoiceField | undefined {
  return task ? OBJECTIVES[modelType]?.[task] : undefined;
}

/** The class-weight field; classification only, and only for models that take one. */
export function classWeightFieldFor(modelType: string, task: TaskKind | undefined): ChoiceField | undefined {
  return task === "classification" ? CLASS_WEIGHTS[modelType] : undefined;
}

/** Every modelParameters key the Model section has a dedicated field for, for any task. */
export function dedicatedParams(modelType: string): Set<string> {
  const params = new Set<string>();
  for (const field of Object.values(OBJECTIVES[modelType] ?? {})) {
    if (field) params.add(field.param);
  }
  if (CLASS_WEIGHTS[modelType]) params.add(CLASS_WEIGHTS[modelType].param);
  return params;
}

/** The models offered for a task type: the others are hidden, not greyed out. */
export function modelsForTask(taskType: string | undefined): MLModelTypeOption[] {
  if (taskType !== "regression" && taskType !== "classification") return ML_MODEL_TYPES;
  return ML_MODEL_TYPES.filter((model) => {
    const only = onlyTaskTypeFor(model.value);
    return !only || only === taskType;
  });
}

/**
 * A parameter value typed in the form: a number, true/false, None/null, a JSON
 * object or list, or else the text itself. undefined for empty (not fixed).
 */
export function parseParameterValue(text: string): unknown {
  const value = text.trim();
  if (value === "") return undefined;
  if (value.includes("{{")) return value; // a template, resolved when the node runs
  if (/^-?(\d+\.?\d*|\.\d+)(e-?\d+)?$/i.test(value)) return Number(value);
  if (/^(true|false)$/i.test(value)) return value.toLowerCase() === "true";
  if (/^(none|null)$/i.test(value)) return null;
  if (/^[[{]/.test(value)) {
    try {
      return JSON.parse(value);
    } catch {
      // Not JSON: kept as text, and the model reports what it expected.
    }
  }
  return value;
}

/** How a saved parameter value shows in the form. */
export function formatParameterValue(value: unknown): string {
  if (value === undefined) return "";
  if (value === null) return "None";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** modelParameters with `param` set to `value`, or removed when value is undefined. */
export function withParameter(
  parameters: Record<string, unknown>,
  param: string,
  value: unknown
): Record<string, unknown> {
  const next = { ...parameters };
  if (value === undefined) delete next[param];
  else next[param] = value;
  return next;
}
