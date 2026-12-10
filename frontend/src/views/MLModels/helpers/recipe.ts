/**
 * A model version's recipe (GEN-87) as labelled rows for the Recipe dialog:
 * the data rows and dates, the steps, the parameters, the library versions and
 * the random seed. Reads defensively: a recipe is stored JSON.
 */

export interface RecipeRow {
  label: string;
  value: string;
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
    {
      title: "Data",
      rows: rows([
        ["Source", data.source],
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
