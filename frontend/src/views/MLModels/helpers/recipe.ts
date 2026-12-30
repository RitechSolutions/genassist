/**
 * A model version's recipe (GEN-87) as labelled rows for the Recipe dialog:
 * where the data came from, its rows and dates, the steps, the parameters, the
 * library versions and the random seed. Reads defensively: a recipe is stored JSON.
 */

import type { MLTaskType, ModelMetrics } from "@/views/TestSuites/helpers/mlModelEvaluation";
import {
  BaselineComparison,
  compareToBaseline,
  describeBaseline,
  extractBaseline,
} from "@/views/TestSuites/helpers/baselineGrade";

export interface RecipeRow {
  label: string;
  value: string;
  /** The full value, shown on hover, when ``value`` is shortened. */
  title?: string;
}

export interface RecipeSection {
  title: string;
  rows: RecipeRow[];
}

type Json = Record<string, unknown>;

const isRecord = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const record = (value: unknown): Json => (isRecord(value) ? value : {});

const STEP_LABELS: Record<string, string> = {
  missing_value_handling: "Missing values",
  automatic_fills: "Filled automatically",
  outlier_handling: "Outliers",
  categorical_encoding: "Encoding",
  feature_engineering: "Feature engineering",
  target_transform: "Ratio target",
};

/** A value as short text: lists joined, objects as compact JSON, empties left out. */
export function formatRecipeValue(value: unknown): string | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  if (Array.isArray(value)) {
    if (value.length === 0) return undefined;
    return value.every((v) => typeof v !== "object" || v === null)
      ? value.map(String).join(", ")
      : JSON.stringify(value);
  }
  if (isRecord(value)) return Object.keys(value).length > 0 ? JSON.stringify(value) : undefined;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

function rows(entries: [string, unknown][]): RecipeRow[] {
  return entries.flatMap(([label, value]) => {
    const text = formatRecipeValue(value);
    return text === undefined ? [] : [{ label, value: text }];
  });
}

const parameterRows = (parameters: unknown): RecipeRow[] =>
  rows(Object.entries(record(parameters)).sort(([a], [b]) => a.localeCompare(b)));

const count = (value: unknown): string | undefined =>
  typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("en-US") : undefined;

const inAndOut = (from: unknown, to: unknown, unit: string): string | undefined => {
  const [before, after] = [count(from), count(to)];
  return before && after ? `${before} → ${after} ${unit}` : undefined;
};

/** What a Data Preprocessing step did to the data's size, e.g. "100 → 90 rows". */
function stepSize(step: Json): string {
  const rowsText = inAndOut(step.rows_in, step.rows_out, "rows");
  if (!rowsText) {
    const runs = count(step.runs);
    return runs ? `Ran ${runs} times, rows not recorded` : "Rows not recorded";
  }
  const columnsText =
    step.columns_in !== step.columns_out ? inAndOut(step.columns_in, step.columns_out, "columns") : undefined;
  return columnsText ? `${rowsText}, ${columnsText}` : rowsText;
}

/** The nodes the data went through before Train Model (GEN-169), the source first. */
const upstreamNodes = (data: Json, nodeType: string): Json[] =>
  (Array.isArray(data.upstream) ? data.upstream : []).filter(isRecord).filter((node) => node.node_type === nodeType);

// Titles stay unique: Compare matches sections by title.
const numbered = (title: string, index: number, total: number) => (total > 1 ? `${title} ${index + 1}` : title);

/** Where the training data was read from: a file, or a query shown only as a hash. */
function sourceSections(data: Json): RecipeSection[] {
  const sources = upstreamNodes(data, "trainDataSourceNode");
  return sources.map((source, index) => ({
    title: numbered("Source data", index, sources.length),
    rows: rows([
      ["File", source.file_name],
      ["Sheet", source.sheet],
      ["Storage key", source.storage_key],
      ["Data source", source.data_source_id],
      ["Query hash", source.query_hash],
      ["Query values hash", source.query_parameters_hash],
      ["Rows", count(source.rows_out)],
      ["Node", source.name],
      ["Node ID", source.node_id],
    ]),
  }));
}

/** Each Data Preprocessing node: its code's SHA-256, and its steps with their rows in and out. */
function preprocessingSections(data: Json): RecipeSection[] {
  const nodes = upstreamNodes(data, "preprocessingNode");
  return nodes.map((node, index) => ({
    title: numbered("Data Preprocessing", index, nodes.length),
    rows: rows([
      ...(Array.isArray(node.steps) ? node.steps : [])
        .filter(isRecord)
        .map((step, i): [string, unknown] => [`${i + 1}. ${step.label ?? step.type ?? "Step"}`, stepSize(step)]),
      ["All steps and code", inAndOut(node.rows_in, node.rows_out, "rows")],
      ["Rows out", node.rows_in == null ? count(node.rows_out) : undefined],
      ["Node", node.name],
      ["Node ID", node.node_id],
      ["Code SHA-256", node.code_sha256],
      ["Code with values hash", node.code_values_hash],
    ]),
  }));
}

export function recipeSections(recipe: unknown): RecipeSection[] {
  const r = record(recipe);
  const data = record(r.data);
  const rowCounts = record(data.rows);
  // split_periods; date_ranges in the first recipes of this branch.
  const ranges = record(data.split_periods ?? data.date_ranges);
  const range = (name: string) => {
    const span = record(ranges[name]);
    return span.start && span.end ? `${span.start} – ${span.end}` : undefined;
  };
  const split = record(r.split);
  const model = record(r.model);
  const tuning = record(r.tuning);
  const steps = record(r.steps);
  const scaling = record(steps.scaling);
  const seeds = record(r.random_seed);

  const sections: RecipeSection[] = [
    ...sourceSections(data),
    ...preprocessingSections(data),
    {
      title: "Data",
      rows: rows([
        ["File read", data.source],
        // The recipe looked for it (GEN-169) and it isn't known.
        [
          "Original source",
          Array.isArray(data.upstream) && !upstreamNodes(data, "trainDataSourceNode").length ? "Not recorded" : undefined,
        ],
        ["Rows received", rowCounts.received],
        ["Rows with a target", rowCounts.with_target],
        ["Training rows", rowCounts.training],
        ["Validation rows", rowCounts.validation],
        ["Left out by steps", rowCounts.left_out_by_steps || undefined],
        ["Date column", data.date_column],
        ["Training period", range("training")],
        ["Validation period", range("validation")],
        ["Columns", data.columns],
        ["Fingerprint", data.fingerprint],
      ]),
    },
    {
      title: "Split",
      rows: rows([
        ["Method", split.method === "time_based" ? "Time-based" : split.method === "random" ? "Random" : split.method],
        ["Validation share", typeof split.validation_split === "number" ? `${Math.round(split.validation_split * 100)}%` : undefined],
        ["Stratified", split.stratified],
        ["Scored by", scoringLabel(split.scored_by)],
      ]),
    },
    {
      title: "Steps",
      rows: [
        ...rows(Object.entries(STEP_LABELS).map(([key, label]) => [label, steps[key]])),
        ...rows([["Scaling", scaling.used ? `${scaling.used} (asked: ${scaling.requested ?? "auto"})` : undefined]]),
      ],
    },
    {
      title: "Model",
      rows: rows([
        ["Type", model.type],
        ["Task", model.task_type],
        ["Tuning", tuning.method ? (tuning.method !== "none" ? tuning.method : "None") : undefined],
        ["Tuning settings", tuning.settings],
        ["Best parameters found", tuning.best_parameters],
      ]),
    },
    { title: "Parameters given", rows: parameterRows(model.parameters_given) },
    { title: "Parameters used", rows: parameterRows(model.parameters_used) },
    {
      title: "Random seed",
      rows: rows([
        ["Split", seeds.split ?? (split.method === "time_based" ? "None (time split, not shuffled)" : undefined)],
        ["Model", seeds.model],
        ["Tuning", seeds.tuning],
      ]),
    },
    { title: "Library versions", rows: rows(Object.entries(record(r.libraries)).map(([name, v]) => [name, v ?? "not installed"])) },
    {
      title: "Run",
      rows: rows([
        ["Trained at", r.trained_at],
        ["Workflow", record(r.run).workflow_id],
        ["Node", record(r.run).node_id],
        ["Pipeline run", record(r.run).pipeline_run_id],
      ]),
    },
  ];
  return sections.filter((section) => section.rows.length > 0);
}

// A version's validation scores (training_metrics), in reading order.
const SCORE_LABELS: [string, string, "ratio" | "number"][] = [
  ["r2_score", "R²", "number"],
  ["rmse", "RMSE", "number"],
  ["mae", "MAE", "number"],
  ["mse", "MSE", "number"],
  ["accuracy", "Accuracy", "ratio"],
  ["precision", "Precision", "ratio"],
  ["recall", "Recall", "ratio"],
  ["f1_score", "F1", "ratio"],
];

function formatScore(value: number, kind: "ratio" | "number"): string {
  if (kind === "ratio") return `${(value * 100).toFixed(1)}%`;
  return Math.abs(value) >= 1000 ? value.toFixed(0) : value.toFixed(4);
}

/** The version's validation scores as rows; empty when it has none. */
export function scoreRows(metrics: unknown): RecipeRow[] {
  const m = record(metrics);
  return SCORE_LABELS.flatMap(([key, label, kind]) => {
    const value = m[key];
    return typeof value === "number" && Number.isFinite(value)
      ? [{ label, value: formatScore(value, kind) }]
      : [];
  });
}

/** How a version's scores were made, from training_metrics.scoring or a recipe's split.scored_by. */
export function scoringLabel(scoring: unknown): string | undefined {
  const s = record(scoring);
  if (s.method === "validation_split") return "Validation split";
  if (s.method === "cross_validation") {
    const method = typeof s.folds === "number" ? `${s.folds}-fold cross-validation` : "Cross-validation";
    const onRows = typeof s.rows === "number" ? ` on ${s.rows.toLocaleString("en-US")} of the training rows` : "";
    const tuned = s.tuned === true ? ", the rows its parameters were tuned on" : "";
    return `${method}${onRows}${tuned} (no validation split)`;
  }
  return undefined;
}

/** The one score a version is read by: R² for regression, accuracy for classification. */
export function mainScore(metrics: unknown): string | undefined {
  const rows = scoreRows(metrics);
  const row = rows.find((r) => r.label === "R²") ?? rows.find((r) => r.label === "Accuracy");
  return row ? `${row.label} ${row.value}` : undefined;
}

/**
 * The version's Scores section: its scores and how they were made or, with no
 * scores, why (the version's score note). Empty for no scores and no note.
 */
function scoresSection(metrics: unknown, scoreNote?: string | null): RecipeSection[] {
  const scores = scoreRows(metrics);
  if (scores.length > 0) {
    return [{ title: "Scores", rows: [...scores, ...rows([["Scored by", scoringLabel(record(metrics).scoring)]])] }];
  }
  return scoreNote ? [{ title: "Scores", rows: [{ label: "Not scored", value: scoreNote }] }] : [];
}

function taskTypeOf(metrics: Json): MLTaskType | null {
  if (typeof metrics.rmse === "number") return "regression";
  if (typeof metrics.accuracy === "number") return "classification";
  return null;
}

/** How the version did against the baseline stored with it (GEN-98), or null
 * when it has none or the two share no score. */
export function baselineComparison(metrics: unknown): BaselineComparison | null {
  const m = record(metrics);
  return compareToBaseline(taskTypeOf(m), m as ModelMetrics, extractBaseline(m.baseline));
}

/** The baseline scored on the version's validation rows (GEN-81, GEN-98):
 * which one it is, its scores, and how the version compares. Empty without one. */
export function baselineRows(metrics: unknown): RecipeRow[] {
  const baseline = extractBaseline(record(metrics).baseline);
  if (!baseline) return [];
  const comparison = baselineComparison(metrics);
  return [
    { label: "Compared with", value: describeBaseline(baseline) },
    ...scoreRows(baseline),
    ...(comparison ? [{ label: "Model vs baseline", value: `${comparison.grade} (${comparison.text})` }] : []),
  ];
}

/** The Scores and Baseline sections followed by the recipe's sections. */
export function versionSections(metrics: unknown, recipe: unknown, scoreNote?: string | null): RecipeSection[] {
  const baseline = baselineRows(metrics);
  return [
    ...scoresSection(metrics, scoreNote),
    ...(baseline.length > 0 ? [{ title: "Baseline (same validation rows)", rows: baseline }] : []),
    ...recipeSections(recipe),
  ];
}

export interface ComparedRow {
  label: string;
  values: [string, string];
  differs: boolean;
}

export interface ComparedSection {
  title: string;
  rows: ComparedRow[];
}

/** Two versions side by side: every score and recipe row either has, marked where they differ. */
export function compareVersions(
  a: { metrics: unknown; recipe: unknown; scoreNote?: string | null },
  b: { metrics: unknown; recipe: unknown; scoreNote?: string | null }
): ComparedSection[] {
  const left = versionSections(a.metrics, a.recipe, a.scoreNote);
  const right = versionSections(b.metrics, b.recipe, b.scoreNote);
  const titles = [...new Set([...left, ...right].map((s) => s.title))];
  return titles.flatMap((title) => {
    const l = left.find((s) => s.title === title)?.rows ?? [];
    const r = right.find((s) => s.title === title)?.rows ?? [];
    const labels = [...new Set([...l, ...r].map((row) => row.label))];
    const rows = labels.map((label) => {
      const values: [string, string] = [
        l.find((row) => row.label === label)?.value ?? "—",
        r.find((row) => row.label === label)?.value ?? "—",
      ];
      return { label, values, differs: values[0] !== values[1] };
    });
    return rows.length > 0 ? [{ title, rows }] : [];
  });
}
