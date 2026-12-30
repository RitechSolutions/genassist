/**
 * Refactored preprocessing configuration system
 * Uses a step-based approach where preprocessing steps can be added dynamically
 * Each step is tracked with clear markers in the generated Python code
 */

export type PreprocessingStepType =
  | "column_filter"
  | "remove_duplicates"
  | "drop_column_or_row"
  | "drop_high_null_columns"
  | "change_dtype"
  | MovedStepType;

/**
 * Step types that moved from Data Preprocessing to Train Model (PR #1076).
 * A node saved before that still has them in its code. The dialog can't
 * configure them any more, but it keeps their code exactly as written, so
 * re-saving the node doesn't silently drop the cleaning they do.
 */
export type MovedStepType =
  | "missing_value_handling"
  | "outlier_handling"
  | "categorical_encoding"
  | "feature_engineering";

const MOVED_STEP_NAMES: Record<MovedStepType, string> = {
  missing_value_handling: "Missing Value Handling",
  outlier_handling: "Outlier Handling",
  categorical_encoding: "Categorical Encoding",
  feature_engineering: "Feature Engineering",
};

export function isMovedStepType(type: string): type is MovedStepType {
  return Object.prototype.hasOwnProperty.call(MOVED_STEP_NAMES, type);
}

/** e.g. "Missing Value Handling moved to Train Model. Configure it there." */
export function getMovedStepNotice(type: MovedStepType): string {
  return `${MOVED_STEP_NAMES[type]} moved to Train Model. Configure it there.`;
}

export interface PreprocessingStep {
  id: string; // Unique identifier for this step
  type: PreprocessingStepType;
  enabled: boolean;
  config: StepConfig;
  // Set on every save (see withPredictionLabels). Missing on steps saved
  // before it existed; read it with getPredictionLabel in the dialog.
  predictionLabel?: PredictionLabel;
}

export type StepConfig =
  | ColumnFilterStepConfig
  | RemoveDuplicatesStepConfig
  | DropColumnOrRowStepConfig
  | DropHighNullColumnsStepConfig
  | ChangeDtypeStepConfig
  | MovedStepConfig;

// A step type that moved to Train Model has nothing to configure: its code is
// always taken from the node's current pythonCode (see movedStepBlock), never
// from stored data, so the code that runs is the code the Code tab shows.
export type MovedStepConfig = Record<string, never>;

/**
 * The code of the step with this id in `code`, markers included, exactly as
 * it is there (line endings too), or null if the code has no such step.
 */
function movedStepBlock(code: string, stepId: string): string | null {
  const id = stepId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = code.match(
    new RegExp(String.raw`# STEP_START:${id}:([^\r\n]+)[\s\S]*?# STEP_END:${id}:\1`)
  );
  return match ? match[0] : null;
}

/**
 * A moved step's code as it runs when the step is on. A switched-off moved
 * step keeps that code in its STEP_CONFIG comment (see movedStepCode), so it
 * stays in the Code tab, never runs, and comes back when switched on again.
 */
function liveMovedStepBlock(block: string): string {
  const startEnd = block.search(/[\r\n]/);
  const endAt = block.lastIndexOf("# STEP_END:");
  if (startEnd === -1 || endAt === -1) return block;
  const disabled = movedStepDisabledConfig(block.slice(startEnd, endAt));
  if (!disabled) return block;
  return `${block.slice(0, startEnd)}${disabled.code}${block.slice(endAt)}`;
}

/** The {enabled: false, code} STEP_CONFIG of a switched-off moved step, if it is one. */
function movedStepDisabledConfig(stepCode: string): { code: string } | null {
  const match = stepCode.match(/# STEP_CONFIG:([^\r\n]+)/);
  if (!match) return null;
  try {
    const parsed = JSON.parse(match[1]) as { enabled?: unknown; code?: unknown };
    if (parsed.enabled === false && typeof parsed.code === "string") return { code: parsed.code };
  } catch {
    // Not a switched-off moved step's config.
  }
  return null;
}

/**
 * The code to write for a moved step: its block copied unchanged from
 * `source` when it is on; when it is off, only its markers, with the code it
 * would run kept in STEP_CONFIG so it doesn't run (matching how the old
 * generator skipped a switched-off step) but isn't lost either.
 */
function movedStepCode(source: string, step: PreprocessingStep): string | null {
  const block = movedStepBlock(source, step.id);
  if (block === null) return null;
  const live = liveMovedStepBlock(block);
  if (step.enabled) return live;
  const startEnd = live.search(/[\r\n]/);
  const endAt = live.lastIndexOf("# STEP_END:");
  const code = live.slice(startEnd, endAt);
  return [
    live.slice(0, startEnd),
    `    # STEP_CONFIG:${JSON.stringify({ enabled: false, code })}`,
    "    # Step disabled - skipped",
    `    ${live.slice(endAt)}`,
  ].join("\n");
}

/**
 * The config without moved steps whose code is no longer in the generated
 * function of `pythonCode` (deleted by hand, or replaced by Generate
 * Template) - they have nothing left to run, so they aren't listed as if they
 * did. Returns `config` itself when nothing is removed.
 */
export function withoutMissingMovedSteps(
  config: PreprocessingConfig,
  pythonCode: string | undefined
): PreprocessingConfig {
  const body = (pythonCode || "").match(AUTOGEN_FUNCTION_SOURCE)?.[1] ?? "";
  const steps = config.steps.filter(
    (step) => !isMovedStepType(step.type) || movedStepBlock(body, step.id) !== null
  );
  return steps.length === config.steps.length ? config : { ...config, steps };
}

const AUTOGEN_FUNCTION_SOURCE = /def autogenerated_preprocessing_function\(df\):([\s\S]*?)(?=def |$)/;

export interface PreprocessingConfig {
  steps: PreprocessingStep[]; // Ordered list of preprocessing steps
  // Set on every save by a dialog that keeps moved steps (68076). Without it,
  // the stored steps may have lost moved steps the code still runs, and they
  // are restored from the code once (see loadPreprocessingConfig).
  movedStepsKept?: boolean;
}

// Column Filter Step
export interface ColumnFilterStepConfig {
  columns: ColumnFilterItem[];
}

export interface ColumnFilterItem {
  name: string;
  selected: boolean;
}

// Remove Duplicate Rows Step
export interface RemoveDuplicatesStepConfig {
  subsetColumns: string[]; // empty = compare all columns
  keep: "first" | "last";
}

// Remove Column/Row Step
export type DropColumnOrRowTarget = "column" | "row" | "missing_rows";

export interface DropColumnOrRowStepConfig {
  target: DropColumnOrRowTarget;
  // "column": the columns to remove. "missing_rows": remove a row when any of
  // these columns is missing in it.
  columns: string[];
  rowIndices: number[]; // used when target === "row"
}

/**
 * What happens to a step when the model predicts. Saved with every step, in
 * the stored steps (PreprocessingStep.predictionLabel) and as a comment in the
 * code. Nothing reads it yet: steps aren't repeated at prediction so far.
 */
export type PredictionLabel = "repeated_at_prediction" | "training_only";

export const PREDICTION_LABEL_NAMES: Record<PredictionLabel, string> = {
  repeated_at_prediction: "Repeated at prediction",
  training_only: "Training only",
};

export const TRAINING_ONLY_MARKER = "# TRAINING_ONLY: skipped when the model predicts";
export const REPEATED_AT_PREDICTION_MARKER =
  "# REPEATED_AT_PREDICTION: to be repeated when the model predicts";
// For steps that may also remove rows: older nodes' saved steps and hand-edited ones.
export const REPEATED_EXCEPT_ROW_REMOVAL_MARKER = `${REPEATED_AT_PREDICTION_MARKER}, except any rows it removes`;

/**
 * Steps that remove rows or columns are training only: every row being
 * predicted needs an answer, the model never reads a removed column, and a
 * missing-value share means nothing on a single row. Steps that change values
 * are repeated, so the model reads its data the way it was trained on.
 */
const PREDICTION_LABELS: Record<PreprocessingStepType, PredictionLabel> = {
  column_filter: "training_only",
  remove_duplicates: "training_only",
  drop_column_or_row: "training_only",
  drop_high_null_columns: "training_only",
  change_dtype: "repeated_at_prediction",
  missing_value_handling: "repeated_at_prediction",
  outlier_handling: "repeated_at_prediction",
  categorical_encoding: "repeated_at_prediction",
  feature_engineering: "repeated_at_prediction",
};

/**
 * The step's label. The step's code in `pythonCode` may be edited by hand, and
 * a saved Missing Value or Outlier Handling step can change values, remove
 * rows or columns, or both. So a step is training only when every line is one
 * the dialog writes for removing; otherwise it is repeated, except any rows it
 * removes.
 */
export function getPredictionLabel(
  step: Pick<PreprocessingStep, "id" | "type">,
  pythonCode = ""
): PredictionLabel {
  const mayOnlyRemove = step.type === "missing_value_handling" || step.type === "outlier_handling";
  const label = PREDICTION_LABELS[step.type];
  if (label !== "training_only" && !mayOnlyRemove) return label;

  const block = movedStepBlock(pythonCode.match(AUTOGEN_FUNCTION_SOURCE)?.[1] ?? "", step.id);
  if (block === null) return label;
  const lines = liveMovedStepBlock(block).split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  const onlyRemoves = lines.every((line) => REMOVAL_LINE.test(line) || NEUTRAL_LINE.test(line));
  // A step with nothing to run (switched off, not set up yet) keeps its type's label.
  if (onlyRemoves && !lines.some((line) => REMOVAL_LINE.test(line))) return label;
  return onlyRemoves ? "training_only" : "repeated_at_prediction";
}

/** Whether a repeated step's label excludes the rows it may remove. */
export function mayRemoveRows(type: PreprocessingStepType): boolean {
  return type !== "change_dtype";
}

function predictionLabelMarker(
  step: Pick<PreprocessingStep, "id" | "type">,
  pythonCode = ""
): string {
  if (getPredictionLabel(step, pythonCode) === "training_only") return TRAINING_ONLY_MARKER;
  return mayRemoveRows(step.type)
    ? REPEATED_EXCEPT_ROW_REMOVAL_MARKER
    : REPEATED_AT_PREDICTION_MARKER;
}

/** The config with every step carrying its label, as it is saved. */
export function withPredictionLabels(
  config: PreprocessingConfig,
  pythonCode: string
): PreprocessingConfig {
  return {
    ...config,
    steps: config.steps.map((step) => ({
      ...step,
      predictionLabel: getPredictionLabel(step, pythonCode),
    })),
  };
}

/**
 * The code with the right label comment under each step's STEP_START. Adds it
 * to moved steps and to an older node's kept code, and corrects it when the
 * step's code was edited since. Only comments change, so the code runs the same.
 */
export function withPredictionLabelMarkers(pythonCode: string): string {
  return pythonCode.replace(AUTOGEN_FUNCTION_SOURCE, (generatedFunction) =>
    generatedFunction.replace(
      /^([ \t]*)# STEP_START:([^:\r\n]+):([^\r\n]+)(\r?\n)(?:[ \t]*# (?:TRAINING_ONLY|REPEATED_AT_PREDICTION):[^\r\n]*\r?\n)?/gm,
      (match: string, indent: string, id: string, type: string, newline: string) => {
        if (!isKnownStepType(type) && !isMovedStepType(type)) return match;
        const marker = predictionLabelMarker({ id, type }, pythonCode);
        return `${indent}# STEP_START:${id}:${type}${newline}${indent}${marker}${newline}`;
      }
    )
  );
}

// Remove High-Null Columns Step
export interface DropHighNullColumnsStepConfig {
  thresholdPercent: number; // default 80 - columns with a higher missing % are dropped
  // The columns it removed when last run in the dialog. A workflow run that
  // removes a different set warns (the data changed under the step). Unset
  // until the step is first run.
  expectedColumns?: string[];
}

// Change Column Data Type Step
export type ChangeDtypeTarget = "int" | "float" | "string" | "bool" | "datetime" | "category";

export interface ChangeDtypeItem {
  columnName: string;
  dtype: ChangeDtypeTarget;
}

export interface ChangeDtypeStepConfig {
  conversions: ChangeDtypeItem[];
}

// "bool" isn't here: astype("bool") turns any non-empty string (including
// "false") into True, so bool conversion gets its own generated code.
// "Int64" (capital I) is pandas' nullable integer type - "int64" fails
// outright on any column with a missing value. Likewise "string" keeps a
// missing value missing; "str" turns it into the literal text "nan".
const DTYPE_TO_PANDAS: Record<Exclude<ChangeDtypeTarget, "datetime" | "bool">, string> = {
  int: "Int64",
  float: "float64",
  string: "string",
  category: "category",
};

// Also accepts the older "int64"/"bool"/"str" forms so code saved before
// this change still parses back into the dialog.
const PANDAS_TO_DTYPE: Record<string, Exclude<ChangeDtypeTarget, "datetime">> = {
  Int64: "int",
  int64: "int",
  float64: "float",
  string: "string",
  str: "string",
  bool: "bool",
  category: "category",
};

// Text values (case-insensitive, trimmed) accepted as booleans. Anything else
// is left as-is, so astype("boolean") fails with a clear error instead of
// silently guessing.
const PYTHON_BOOL_MAP =
  '{"true": True, "false": False, "1": True, "0": False, "1.0": True, "0.0": False, "yes": True, "no": False}';

/**
 * Render a column name as a Python string literal. A JSON string literal is
 * also a valid Python one, so quotes and backslashes in a column name are
 * escaped instead of breaking (or changing) the generated code.
 */
function pyStr(value: string): string {
  return JSON.stringify(value);
}

// One double- or single-quoted Python string literal, escapes included.
const PY_STR_SOURCE = String.raw`"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'`;

function unquotePyStr(literal: string): string {
  if (literal.startsWith('"')) {
    try {
      return JSON.parse(literal);
    } catch {
      // Not valid JSON escaping (hand-edited code) - fall through.
    }
  }
  return literal.slice(1, -1);
}

/** Every string literal in a Python list body, e.g. `"a", "b,c"` -> ["a", "b,c"]. */
function parsePyStringList(listBody: string): string[] {
  return (listBody.match(new RegExp(PY_STR_SOURCE, "g")) || [])
    .map(unquotePyStr)
    .filter((col) => col.length > 0);
}

// `[ ... ]` whose body may contain string literals with "]" in them.
const PY_STR_LIST_SOURCE = String.raw`\[((?:${PY_STR_SOURCE}|[^\]"'])*)\]`;

// Whole lines the dialog writes, now or before PR #1076, in steps that remove
// rows or columns - see getPredictionLabel.
const COLUMN_SOURCE = String.raw`df\[(?:${PY_STR_SOURCE})\]`;
const NUMBER_SOURCE = String.raw`-?[\d.]+`;
const REMOVAL_LINE = wholeLine([
  String.raw`df = df\[${PY_STR_LIST_SOURCE}\]`,
  String.raw`df = df\.drop_duplicates\((?:subset=${PY_STR_LIST_SOURCE}, )?keep="(?:first|last)"\)`,
  String.raw`df = df\.dropna\(subset=${PY_STR_LIST_SOURCE}\)`,
  String.raw`df = df\.drop\(columns=${PY_STR_LIST_SOURCE}, errors=["']ignore["']\)`,
  String.raw`df = df\.drop\(index=\[[\d, -]*\], errors="ignore"\)`,
  String.raw`df = df\.loc\[:, df\.isnull\(\)\.mean\(\) \* 100 <= ${NUMBER_SOURCE}\]`,
  String.raw`df = df\[\(${COLUMN_SOURCE} >= lower_bound\) & \(${COLUMN_SOURCE} <= upper_bound\)\]`,
  String.raw`df = df\[\(z_scores\.abs\(\) <= ${NUMBER_SOURCE}\)\]`,
]);
// Lines around a removal that don't change the data.
const NEUTRAL_LINE = wholeLine([
  String.raw`#.*`,
  String.raw`df = df\.reset_index\(drop=True\)`,
  String.raw`_missing = \[c for c in ${PY_STR_LIST_SOURCE} if c not in df\.columns\]`,
  String.raw`if _missing:`,
  String.raw`raise ValueError\((?:${PY_STR_SOURCE}) \+ ", "\.join\(_missing\)\)`,
  String.raw`_rows_before = len\(df\)`,
  String.raw`_columns_before = (?:len\(df\.columns\)|list\(df\.columns\))`,
  String.raw`_removed_columns = \[c for c in ${PY_STR_LIST_SOURCE} if c in df\.columns\]`,
  String.raw`_removed_columns = \[str\(c\) for c in _columns_before if c not in df\.columns\]`,
  String.raw`import json as _json`,
  String.raw`print\("STEP_REPORT:" \+ _json\.dumps\(\{.*\}\)\)`,
  String.raw`if (?:${PY_STR_SOURCE}) in df\.columns:`,
  String.raw`Q[13] = ${COLUMN_SOURCE}\.quantile\(0\.[27]5\)`,
  String.raw`IQR = Q3 - Q1`,
  String.raw`(?:lower|upper)_bound = Q[13] [-+] ${NUMBER_SOURCE} \* IQR`,
  String.raw`(?:mean|std) = ${COLUMN_SOURCE}\.(?:mean|std)\(\)`,
  String.raw`z_scores = \(${COLUMN_SOURCE} - mean\) / std`,
]);

function wholeLine(sources: string[]): RegExp {
  return new RegExp(`^(?:${sources.join("|")})$`);
}

/**
 * Base template for Python preprocessing code
 */
export const BASE_PYTHON_TEMPLATE = `# Generated Python function template
from typing import Optional

# Store your result in the 'result' variable
# Import any additional libraries you need
# import json
# import requests
# import datetime
import pandas as pd

# DO NOT EDIT THIS FUNCTION
def autogenerated_preprocessing_function(df):
    # STEP_MARKER_START: Preprocessing steps will be inserted here
    # STEP_MARKER_END
    return df

def executable_function(params):
    
    # This is loaded dataframe from file path:
    df = params["df"]
    # Apply the autogenerated preprocessing code
    df = autogenerated_preprocessing_function(df)

    #Write your code here

    return df`;

/**
 * Generate Python code from preprocessing configuration
 * Uses step markers to clearly identify each preprocessing step
 */
export function generatePythonCodeFromConfig(
  config: PreprocessingConfig,
  existingCode?: string,
  // Where moved steps' code is copied from, when not from existingCode - e.g.
  // the code before hand edits, when discarding them.
  movedStepSource?: string
): string {
  const codeToModify = existingCode || BASE_PYTHON_TEMPLATE;

  // Find the autogenerated_preprocessing_function
  const autogenMatch = codeToModify.match(
    /def autogenerated_preprocessing_function\(df\):([\s\S]*?)(?=def |$)/
  );

  if (!autogenMatch) {
    return codeToModify;
  }

  const existingAutogenBody = autogenMatch[1];
  const autogenFunctionStart = codeToModify.indexOf(autogenMatch[0]);
  const beforeAutogen = codeToModify.substring(0, autogenFunctionStart);
  const afterAutogen = codeToModify.substring(
    autogenFunctionStart + autogenMatch[0].length
  );

  // Build function body
  const autogenBodyLines: string[] = [];
  
  // Create a copy to avoid SettingWithCopyWarning
  autogenBodyLines.push("    # Create a copy to avoid SettingWithCopyWarning");
  autogenBodyLines.push("    df = df.copy()");
  autogenBodyLines.push("");

  const movedSource = movedStepSource ?? codeToModify;
  const movedSourceBody = movedSource.match(AUTOGEN_FUNCTION_SOURCE)?.[1] ?? "";
  // A moved step whose code is gone has nothing to write.
  const steps = withoutMissingMovedSteps(config, movedSource).steps;

  // Generate code for each step
  steps.forEach((step, index) => {
    if (index > 0 || autogenBodyLines.length > 3) {
      autogenBodyLines.push("");
    }

    // A moved step's code is copied unchanged from the current code, so its
    // cleaning still runs and nothing about it changes on save. Switched off,
    // it keeps its markers but doesn't run (see movedStepCode).
    if (isMovedStepType(step.type)) {
      autogenBodyLines.push(`    ${movedStepCode(movedSourceBody, step)}`);
      return;
    }

    // Step marker with ID and type
    autogenBodyLines.push(`    # STEP_START:${step.id}:${step.type}`);
    autogenBodyLines.push(`    ${predictionLabelMarker(step)}`);

    // A disabled step generates no code, but its markers stay - with its full
    // config in STEP_CONFIG, since there's no code left to parse it back
    // from. Without this, the dialog (which rebuilds its steps from this
    // code) would lose a disabled step on the next reopen.
    if (!step.enabled) {
      autogenBodyLines.push(
        `    # STEP_CONFIG:${JSON.stringify({ enabled: false, config: step.config })}`
      );
      autogenBodyLines.push("    # Step disabled - skipped");
      autogenBodyLines.push(`    # STEP_END:${step.id}:${step.type}`);
      return;
    }

    // Add minimal step configuration as JSON comment for robust parsing
    // Only store data that's ambiguous or hard to parse from code
    try {
      const minimalConfig = extractMinimalConfig(step.type, step.config);
      if (minimalConfig && Object.keys(minimalConfig).length > 0) {
        const configJson = JSON.stringify(minimalConfig);
        autogenBodyLines.push(`    # STEP_CONFIG:${configJson}`);
      }
    } catch (e) {
      console.error("Failed to serialize step config:", e);
    }
    
    switch (step.type) {
      case "column_filter":
        generateColumnFilterCode(step.config as ColumnFilterStepConfig, autogenBodyLines);
        break;
      case "remove_duplicates":
        generateRemoveDuplicatesCode(step.config as RemoveDuplicatesStepConfig, autogenBodyLines);
        break;
      case "drop_column_or_row":
        generateDropColumnOrRowCode(step.config as DropColumnOrRowStepConfig, step.id, autogenBodyLines);
        break;
      case "drop_high_null_columns":
        generateDropHighNullColumnsCode(step.config as DropHighNullColumnsStepConfig, step.id, autogenBodyLines);
        break;
      case "change_dtype":
        generateChangeDtypeCode(step.config as ChangeDtypeStepConfig, autogenBodyLines);
        break;
    }
    
    autogenBodyLines.push(`    # STEP_END:${step.id}:${step.type}`);
  });

  // If no steps, add placeholder
  if (steps.length === 0) {
    autogenBodyLines.push("    # No preprocessing steps configured");
  }

  autogenBodyLines.push("");
  autogenBodyLines.push("    return df");

  const newAutogenFunction = `def autogenerated_preprocessing_function(df):\n${autogenBodyLines.join("\n")}\n`;
  return beforeAutogen + newAutogenFunction + afterAutogen;
}

// Extract minimal config - only data that's ambiguous when parsing from code
function extractMinimalConfig(
  stepType: PreprocessingStepType,
  config: StepConfig
): Record<string, unknown> | null {
  switch (stepType) {
    case "column_filter": {
      const colConfig = config as ColumnFilterStepConfig;
      // Only store selected columns - can parse the rest from code
      return {
        selectedColumns: colConfig.columns
          .filter((c) => c.selected)
          .map((c) => c.name),
      };
    }
    case "drop_column_or_row": {
      // An empty row step generates no code, so its target would otherwise
      // read back as the default ("column").
      return { target: (config as DropColumnOrRowStepConfig).target };
    }
    case "drop_high_null_columns": {
      const expected = (config as DropHighNullColumnsStepConfig).expectedColumns;
      return expected ? { expectedColumns: expected } : null;
    }
    default:
      return null;
  }
}

// Restore full config from minimal config and parsed code data
function restoreConfigFromMinimal(
  stepType: PreprocessingStepType,
  minimalConfig: Record<string, unknown>,
  parsedConfig: StepConfig | null
): StepConfig | null {
  if (!parsedConfig) return null;

  switch (stepType) {
    case "column_filter": {
      const parsed = parsedConfig as ColumnFilterStepConfig;
      const minimal = minimalConfig as { selectedColumns?: string[] };
      if (minimal.selectedColumns) {
        // Merge: use selectedColumns from minimal, keep all columns from parsed
        const selectedSet = new Set(minimal.selectedColumns);
        return {
          columns: parsed.columns.map((col) => ({
            ...col,
            selected: selectedSet.has(col.name),
          })),
        };
      }
      return parsed;
    }
    case "drop_column_or_row": {
      const parsed = parsedConfig as DropColumnOrRowStepConfig;
      const minimal = minimalConfig as { target?: DropColumnOrRowStepConfig["target"] };
      return minimal.target ? { ...parsed, target: minimal.target } : parsed;
    }
    case "drop_high_null_columns": {
      const parsed = parsedConfig as DropHighNullColumnsStepConfig;
      const expected = (minimalConfig as { expectedColumns?: unknown }).expectedColumns;
      return Array.isArray(expected)
        ? { ...parsed, expectedColumns: expected.map(String) }
        : parsed;
    }
    default:
      return parsedConfig;
  }
}

// Code generation helpers

/**
 * Fail the step, naming it and the missing columns, when a column it uses is
 * not in the data (e.g. renamed, or removed by an earlier step) - instead of
 * a raw pandas error like "['citty'] not in index". Starts with a comment so
 * the STEP_CONFIG comment before it still parses on its own.
 */
function pushColumnCheck(
  stepType: PreprocessingStepType,
  columns: string[],
  lines: string[]
): void {
  const names = [...new Set(columns.map((col) => col.trim()).filter((col) => col.length > 0))];
  if (names.length === 0) return;
  const message = `${getStepTypeDisplayName(stepType)}: column(s) not found in the data: `;
  lines.push("    # Check that the step's columns exist");
  lines.push(`    _missing = [c for c in [${names.map(pyStr).join(", ")}] if c not in df.columns]`);
  lines.push("    if _missing:");
  lines.push(`        raise ValueError(${pyStr(message)} + ", ".join(_missing))`);
}

function generateColumnFilterCode(
  config: ColumnFilterStepConfig,
  lines: string[]
): void {
  const selectedColumns = config.columns
      .filter((col) => col.selected && col.name.trim().length > 0)
      .map((col) => `"${col.name.trim()}"`)
      .join(", ");

    if (selectedColumns) {
    pushColumnCheck(
      "column_filter",
      config.columns.filter((col) => col.selected).map((col) => col.name),
      lines
    );
    lines.push("    # Filter columns");
    lines.push(`    df = df[[${selectedColumns}]]`);
  }
}

function generateRemoveDuplicatesCode(
  config: RemoveDuplicatesStepConfig,
  lines: string[]
): void {
  const subset = (config.subsetColumns || [])
    .filter((col) => col.trim().length > 0)
    .map((col) => pyStr(col.trim()))
    .join(", ");
  const keep = config.keep === "last" ? "last" : "first";

  pushColumnCheck("remove_duplicates", config.subsetColumns || [], lines);
  lines.push("    # Remove duplicate rows");
  if (subset) {
    lines.push(`    df = df.drop_duplicates(subset=[${subset}], keep="${keep}")`);
  } else {
    lines.push(`    df = df.drop_duplicates(keep="${keep}")`);
  }
  lines.push("    df = df.reset_index(drop=True)");
}

export const STEP_REPORT_PREFIX = "STEP_REPORT:";

/**
 * Print how much data the step removed, as one STEP_REPORT line the
 * Data Preprocessing node turns into a message ("removed 120 of 300 rows
 * (40%)") and, for a large share, a warning (collect_step_reports in the
 * backend's ml_utils.py). Values are Python expressions.
 */
function pushStepReport(
  lines: string[],
  stepId: string,
  report: {
    step?: PreprocessingStepType;
    mode: string;
    axis: "rows" | "columns";
    removed: string;
    total: string;
    columns: string;
    // Extra fields, as Python expressions.
    extra?: Record<string, string>;
  }
): void {
  const fields = [
    `"stepId": ${pyStr(stepId)}`,
    `"step": ${pyStr(report.step ?? "drop_column_or_row")}`,
    `"mode": ${pyStr(report.mode)}`,
    `"axis": ${pyStr(report.axis)}`,
    `"removed": ${report.removed}`,
    `"total": ${report.total}`,
    `"columns": ${report.columns}`,
    ...Object.entries(report.extra ?? {}).map(([key, value]) => `${pyStr(key)}: ${value}`),
  ];
  lines.push("    import json as _json");
  lines.push(`    print(${pyStr(STEP_REPORT_PREFIX)} + _json.dumps({${fields.join(", ")}}))`);
}

function generateDropColumnOrRowCode(
  config: DropColumnOrRowStepConfig,
  stepId: string,
  lines: string[]
): void {
  if (config.target === "row") {
    const indices = (config.rowIndices || []).join(", ");
    if (config.rowIndices && config.rowIndices.length > 0) {
      lines.push("    # Remove row(s) by index");
      lines.push("    _rows_before = len(df)");
      lines.push(`    df = df.drop(index=[${indices}], errors="ignore")`);
      lines.push("    df = df.reset_index(drop=True)");
      pushStepReport(lines, stepId, {
        mode: "row",
        axis: "rows",
        removed: "_rows_before - len(df)",
        total: "_rows_before",
        columns: "[]",
      });
    }
    return;
  }

  const names = (config.columns || [])
    .map((col) => col.trim())
    .filter((col) => col.length > 0);
  if (names.length === 0) return;
  const columns = names.map(pyStr).join(", ");

  if (config.target === "missing_rows") {
    pushColumnCheck("drop_column_or_row", names, lines);
    lines.push("    # Remove rows with missing values in the chosen column(s)");
    lines.push("    _rows_before = len(df)");
    lines.push(`    df = df.dropna(subset=[${columns}])`);
    lines.push("    df = df.reset_index(drop=True)");
    pushStepReport(lines, stepId, {
      mode: "missing_rows",
      axis: "rows",
      removed: "_rows_before - len(df)",
      total: "_rows_before",
      columns: `[${columns}]`,
    });
    return;
  }

  // No column check: removing a column that's already gone (e.g. dropped by
  // an earlier Remove High-Null Columns step) is a no-op, not an error.
  lines.push("    # Remove column(s)");
  lines.push(`    _removed_columns = [c for c in [${columns}] if c in df.columns]`);
  lines.push("    _columns_before = len(df.columns)");
  lines.push(`    df = df.drop(columns=[${columns}], errors="ignore")`);
  pushStepReport(lines, stepId, {
    mode: "column",
    axis: "columns",
    removed: "len(_removed_columns)",
    total: "_columns_before",
    columns: "[str(c) for c in _removed_columns]",
  });
}

function generateDropHighNullColumnsCode(
  config: DropHighNullColumnsStepConfig,
  stepId: string,
  lines: string[]
): void {
  // Written into the code, so only ever a number.
  const value = Number(config.thresholdPercent ?? 80);
  const threshold = Number.isFinite(value) ? value : 80;
  lines.push(`    # Remove columns with more than ${threshold}% missing values`);
  lines.push("    _columns_before = list(df.columns)");
  lines.push(`    df = df.loc[:, df.isnull().mean() * 100 <= ${threshold}]`);
  lines.push("    _removed_columns = [str(c) for c in _columns_before if c not in df.columns]");
  const extra: Record<string, string> = { thresholdPercent: String(threshold) };
  if (config.expectedColumns) {
    extra.expected = `[${config.expectedColumns.map(pyStr).join(", ")}]`;
  }
  pushStepReport(lines, stepId, {
    step: "drop_high_null_columns",
    mode: "high_null",
    axis: "columns",
    removed: "len(_removed_columns)",
    total: "len(_columns_before)",
    columns: "_removed_columns",
    extra,
  });
}

function generateChangeDtypeCode(
  config: ChangeDtypeStepConfig,
  lines: string[]
): void {
  pushColumnCheck(
    "change_dtype",
    (config.conversions || []).map((item) => item.columnName || ""),
    lines
  );
  for (const item of config.conversions || []) {
    const column = (item.columnName || "").trim();
    if (!column) continue;

    const col = pyStr(column);
    // Comment text is escaped too, so a newline in a column name can't end
    // the comment and inject a line of code.
    lines.push(`    # Change data type of column ${col}`);
    if (item.dtype === "datetime") {
      // format="mixed" parses each value on its own - no "Could not infer
      // format" warning on mixed date formats. A value that still can't be
      // read fails the run with the values that failed, instead of silently
      // becoming NaT (empty).
      lines.push(`    _parsed_dates = pd.to_datetime(df[${col}], errors="coerce", format="mixed")`);
      lines.push(`    _unparsed = df[${col}].notna() & _parsed_dates.isna()`);
      lines.push(`    if _unparsed.any():`);
      lines.push(
        `        raise ValueError("Change Column Data Type: %d value(s) in column %s could not be read as dates, e.g. %s" % (int(_unparsed.sum()), ${pyStr(JSON.stringify(column))}, df.loc[_unparsed, ${col}].head(3).tolist()))`
      );
      lines.push(`    df[${col}] = _parsed_dates`);
    } else if (item.dtype === "bool") {
      lines.push(
        `    df[${col}] = df[${col}].map(lambda v: v if pd.isna(v) else ${PYTHON_BOOL_MAP}.get(str(v).strip().lower(), v)).astype("boolean")`
      );
    } else {
      const pandasDtype = DTYPE_TO_PANDAS[item.dtype];
      lines.push(`    df[${col}] = df[${col}].astype("${pandasDtype}")`);
    }
  }
}

/**
 * Parse Python code to extract preprocessing configuration
 * Uses step markers to identify and parse each step
 */
export function parsePythonCodeToConfig(code: string): PreprocessingConfig {
  const config: PreprocessingConfig = { steps: [] };

  // Extract autogenerated_preprocessing_function function body
  const autogenMatch = code.match(/def autogenerated_preprocessing_function\(df\):([\s\S]*?)(?=def |$)/);
  if (!autogenMatch) {
    return config;
  }

  const codeToParse = autogenMatch[1];

  // Find all step markers
  // The type stops before "\r" too, so code with Windows line endings parses.
  const stepPattern = /# STEP_START:([^:]+):([^\r\n]+)([\s\S]*?)# STEP_END:\1:\2/g;
  let match;
  
  while ((match = stepPattern.exec(codeToParse)) !== null) {
    const stepId = match[1];
    const stepType = match[2] as PreprocessingStepType;
    const stepCode = match[3];

    // Moved to Train Model - its code is kept as is (see MovedStepType).
    if (isMovedStepType(stepType)) {
      const enabled = movedStepDisabledConfig(stepCode) === null;
      config.steps.push({ id: stepId, type: stepType, enabled, config: {} });
      continue;
    }

    let stepConfig: StepConfig | null = null;

    // First, parse from code to get base structure
    let parsedFromCode: StepConfig | null = null;
    switch (stepType) {
      case "column_filter":
        parsedFromCode = parseColumnFilterStep(stepCode);
        break;
      case "remove_duplicates":
        parsedFromCode = parseRemoveDuplicatesStep(stepCode);
        break;
      case "drop_column_or_row":
        parsedFromCode = parseDropColumnOrRowStep(stepCode);
        break;
      case "drop_high_null_columns":
        parsedFromCode = parseDropHighNullColumnsStep(stepCode);
        break;
      case "change_dtype":
        parsedFromCode = parseChangeDtypeStep(stepCode);
        break;
    }

    // A step with markers but nothing to parse (e.g. a Change Type step with
    // no columns picked yet) is kept with its default config, instead of
    // silently disappearing on the next reopen.
    if (!parsedFromCode && stepType !== "column_filter" && isKnownStepType(stepType)) {
      parsedFromCode = createDefaultStepConfig(stepType);
    }

    // Then, try to merge with minimal config from comment if available
    const configCommentMatch = stepCode.match(/#\s*STEP_CONFIG:(.+?)(?=\n\s*#|$)/s);
    if (configCommentMatch) {
      try {
        const configJson = configCommentMatch[1].trim();
        const minimalConfig = JSON.parse(configJson) as Record<string, unknown>;
        if (minimalConfig.enabled === false) {
          // Disabled step: no code to parse, full config is in the comment.
          config.steps.push({
            id: stepId,
            type: stepType,
            enabled: false,
            config:
              (minimalConfig.config as StepConfig | undefined) ??
              createDefaultStepConfig(stepType),
          });
          continue;
        }
        // Restore full config by merging minimal config with parsed code
        stepConfig = restoreConfigFromMinimal(stepType, minimalConfig, parsedFromCode);
      } catch (e) {
        console.warn(`Failed to parse STEP_CONFIG for ${stepType}:`, e);
        // Fall back to parsed code only
        stepConfig = parsedFromCode;
      }
    } else {
      // No comment, use parsed code only
      stepConfig = parsedFromCode;
    }

    if (stepConfig) {
      config.steps.push({
        id: stepId,
        type: stepType,
        enabled: true, // If step marker exists, it's enabled
        config: stepConfig,
      });
    }
  }

  // Fallback: try to parse without markers (for backward compatibility)
  if (config.steps.length === 0) {
    // Try legacy parsing
    const legacyConfig = parseLegacyCode(code);
    if (legacyConfig.steps.length > 0) {
      return legacyConfig;
    }
  }

  return config;
}

// Step parsing helpers
function parseColumnFilterStep(code: string): ColumnFilterStepConfig | null {
  // Look for column filter pattern within step code
  const pattern = /df\s*=\s*df\[\[([^\]]+)\]\]/;
  const match = code.match(pattern);
  if (!match) return null;

        const columnNames = match[1]
          .split(",")
          .map((col) => col.trim().replace(/^["']|["']$/g, ""))
          .filter((col) => col.length > 0);

  if (columnNames.length === 0) return null;

  return {
    columns: columnNames.map((name) => ({ name, selected: true })),
  };
}

function parseRemoveDuplicatesStep(code: string): RemoveDuplicatesStepConfig | null {
  const line = code.split("\n").find((l) => /df\s*=\s*df\.drop_duplicates\(/.test(l));
  if (!line) return null;

  const subsetMatch = line.match(new RegExp(String.raw`subset\s*=\s*${PY_STR_LIST_SOURCE}`));
  const keepMatch = line.match(/keep\s*=\s*["'](first|last)["']\s*\)\s*$/);

  const subsetColumns = subsetMatch ? parsePyStringList(subsetMatch[1]) : [];

  return {
    subsetColumns,
    keep: keepMatch ? (keepMatch[1] as "first" | "last") : "first",
  };
}

function parseDropColumnOrRowStep(code: string): DropColumnOrRowStepConfig | null {
  const missingRowsMatch = code.match(
    new RegExp(String.raw`df\s*=\s*df\.dropna\(subset\s*=\s*${PY_STR_LIST_SOURCE}`)
  );
  if (missingRowsMatch) {
    const columns = parsePyStringList(missingRowsMatch[1]);
    if (columns.length === 0) return null;
    return { target: "missing_rows", columns, rowIndices: [] };
  }

  const columnMatch = code.match(
    new RegExp(String.raw`df\s*=\s*df\.drop\(columns\s*=\s*${PY_STR_LIST_SOURCE}`)
  );
  if (columnMatch) {
    const columns = parsePyStringList(columnMatch[1]);
    if (columns.length === 0) return null;
    return { target: "column", columns, rowIndices: [] };
  }

  const rowMatch = code.match(/df\s*=\s*df\.drop\(index\s*=\s*\[([^\]]*)\]/);
  if (rowMatch) {
    const rowIndices = rowMatch[1]
      .split(",")
      .map((v) => parseInt(v.trim(), 10))
      .filter((n) => !isNaN(n));
    if (rowIndices.length === 0) return null;
    return { target: "row", columns: [], rowIndices };
  }

  return null;
}

function parseDropHighNullColumnsStep(code: string): DropHighNullColumnsStepConfig | null {
  const match = code.match(/df\.isnull\(\)\.mean\(\)\s*\*\s*100\s*<=\s*([\d.]+)/);
  if (!match) return null;
  return { thresholdPercent: parseFloat(match[1]) };
}

function parseChangeDtypeStep(code: string): ChangeDtypeStepConfig | null {
  const conversions: ChangeDtypeItem[] = [];

  // Scan line by line (rather than one regex with a global flag) so multiple
  // conversions in a single step are collected in the order they were
  // generated in.
  const col = String.raw`df\[(${PY_STR_SOURCE})\]\s*=\s*`;
  // Current form (_parsed_dates = pd.to_datetime(df[col], ...)) and the
  // older one-line form (df[col] = pd.to_datetime(df[col], ...)).
  const datetimeRe = new RegExp(
    String.raw`^\s*(?:_parsed_dates\s*=\s*pd\.to_datetime\(df\[(${PY_STR_SOURCE})\]|${col}pd\.to_datetime\(df\[\2\])`
  );
  const boolRe = new RegExp(String.raw`^\s*${col}df\[\1\]\.map\(.*\)\.astype\("boolean"\)\s*$`);
  const astypeRe = new RegExp(String.raw`^\s*${col}df\[\1\]\.astype\("([^"]+)"\)\s*$`);

  for (const line of code.split("\n")) {
    const datetimeMatch = line.match(datetimeRe);
    if (datetimeMatch) {
      conversions.push({
        columnName: unquotePyStr(datetimeMatch[1] ?? datetimeMatch[2]),
        dtype: "datetime",
      });
      continue;
    }

    const boolMatch = line.match(boolRe);
    if (boolMatch) {
      conversions.push({ columnName: unquotePyStr(boolMatch[1]), dtype: "bool" });
      continue;
    }

    const astypeMatch = line.match(astypeRe);
    if (astypeMatch) {
      conversions.push({
        columnName: unquotePyStr(astypeMatch[1]),
        dtype: PANDAS_TO_DTYPE[astypeMatch[2]] || "string",
      });
    }
  }

  if (conversions.length === 0) return null;
  return { conversions };
}

/**
 * Legacy parsing for backward compatibility
 */
function parseLegacyCode(code: string): PreprocessingConfig {
  const config: PreprocessingConfig = { steps: [] };
  // This would contain the old parsing logic as fallback
  // For now, return empty config
  return config;
}

/**
 * Create a new preprocessing step
 */
export function createPreprocessingStep(
  type: PreprocessingStepType,
  id?: string
): PreprocessingStep {
  const stepId = id || `step_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`;

  return {
    id: stepId,
    type,
    enabled: true,
    config: createDefaultStepConfig(type),
  };
}

function isKnownStepType(type: string): type is PreprocessingStepType {
  return [
    "column_filter",
    "remove_duplicates",
    "drop_column_or_row",
    "drop_high_null_columns",
    "change_dtype",
  ].includes(type);
}

function createDefaultStepConfig(type: PreprocessingStepType): StepConfig {
  switch (type) {
    case "remove_duplicates":
      return { subsetColumns: [], keep: "first" };
    case "drop_column_or_row":
      return { target: "column", columns: [], rowIndices: [] };
    case "drop_high_null_columns":
      return { thresholdPercent: 80 };
    case "change_dtype":
      return { conversions: [] };
    case "column_filter":
    default:
      return { columns: [] };
  }
}

/**
 * Get step type display name
 */
export function getStepTypeDisplayName(type: PreprocessingStepType): string {
  const names: Record<PreprocessingStepType, string> = {
    column_filter: "Column Filter",
    remove_duplicates: "Remove Duplicate Rows",
    drop_column_or_row: "Remove Column/Row",
    drop_high_null_columns: "Remove High-Null Columns",
    change_dtype: "Change Column Data Type",
    ...MOVED_STEP_NAMES,
  };
  return names[type] || type;
}

// Legacy config types for component compatibility
export interface ColumnFilterConfig {
  enabled: boolean;
  columns: ColumnFilterItem[];
}

