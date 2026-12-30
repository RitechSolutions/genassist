/** Every Data Preprocessing step is saved as "repeated at prediction" or "training only" (GEN-168). */
import { describe, it, expect } from "vitest";
import {
  BASE_PYTHON_TEMPLATE,
  PredictionLabel,
  PreprocessingStepType,
  REPEATED_AT_PREDICTION_MARKER,
  REPEATED_EXCEPT_ROW_REMOVAL_MARKER,
  StepConfig,
  TRAINING_ONLY_MARKER,
  createPreprocessingStep,
  generatePythonCodeFromConfig,
  getPredictionLabel,
  parsePythonCodeToConfig,
  withPredictionLabelMarkers,
  withPredictionLabels,
} from "@/views/AIAgents/Workflows/nodeDialogs/training/preprocessingConfig";
import {
  generatedSectionMatchesConfig,
  keepsOlderNodeCode,
  loadPreprocessingConfig,
} from "@/views/AIAgents/Workflows/nodeDialogs/training/preprocessingConfigState";

const MARKERS: Record<PredictionLabel, string> = {
  repeated_at_prediction: REPEATED_AT_PREDICTION_MARKER,
  training_only: TRAINING_ONLY_MARKER,
};

const CONFIGURABLE: [PreprocessingStepType, PredictionLabel][] = [
  ["column_filter", "training_only"],
  ["remove_duplicates", "training_only"],
  ["drop_column_or_row", "training_only"],
  ["drop_high_null_columns", "training_only"],
  ["change_dtype", "repeated_at_prediction"],
];

const FILL = '    if "a" in df.columns:\n        df.loc[:, "a"] = df["a"].fillna(df["a"].median())';
const DROP_ROWS = '    if "b" in df.columns:\n        df = df.dropna(subset=["b"])';
const DROP_COLUMN = "    df = df.drop(columns=[\"c\"], errors='ignore')";
const CAP =
  '    if "a" in df.columns:\n        df.loc[:, "a"] = df["a"].clip(lower=lower_bound, upper=upper_bound)';
// Exactly as the generator before PR #1076 wrote them.
const REMOVE_IQR = `    # Handle outliers
    if "a" in df.columns:
        # Handle outliers in a using IQR method
        Q1 = df["a"].quantile(0.25)
        Q3 = df["a"].quantile(0.75)
        IQR = Q3 - Q1
        lower_bound = Q1 - 1.5 * IQR
        upper_bound = Q3 + 1.5 * IQR
        df = df[(df["a"] >= lower_bound) & (df["a"] <= upper_bound)]`;
const REMOVE_ZSCORE = `    if "a" in df.columns:
        mean = df["a"].mean()
        std = df["a"].std()
        z_scores = (df["a"] - mean) / std
        df = df[(z_scores.abs() <= 3)]`;
const ONE_HOT = '    if "a" in df.columns:\n        df = pd.get_dummies(df, columns=["a"], prefix="a")';
const FORMULA = '    df["x"] = df["a"] / df["b"]';

// Steps as the generator before PR #1076 wrote them.
const MOVED: [string, PreprocessingStepType, string, PredictionLabel][] = [
  ["fill", "missing_value_handling", FILL, "repeated_at_prediction"],
  ["drop rows", "missing_value_handling", DROP_ROWS, "training_only"],
  ["drop column", "missing_value_handling", DROP_COLUMN, "training_only"],
  ["fill and drop rows", "missing_value_handling", `${DROP_ROWS}\n${FILL}`, "repeated_at_prediction"],
  ["fill and drop column", "missing_value_handling", `${DROP_COLUMN}\n${FILL}`, "repeated_at_prediction"],
  ["cap", "outlier_handling", CAP, "repeated_at_prediction"],
  ["remove (IQR)", "outlier_handling", REMOVE_IQR, "training_only"],
  ["remove (z-score)", "outlier_handling", REMOVE_ZSCORE, "training_only"],
  ["one-hot", "categorical_encoding", ONE_HOT, "repeated_at_prediction"],
  ["formula", "feature_engineering", FORMULA, "repeated_at_prediction"],
];

const codeWith = (type: string, body: string) =>
  BASE_PYTHON_TEMPLATE.replace(
    / {4}# STEP_MARKER_START.*\n {4}# STEP_MARKER_END\n/,
    () => `    # STEP_START:s1:${type}\n${body}\n    # STEP_END:s1:${type}\n\n`
  );

describe("prediction labels (GEN-168)", () => {
  it.each(CONFIGURABLE)("%s is saved as %s, in the steps and in the code", (type, label) => {
    for (const enabled of [true, false]) {
      const config = { steps: [{ ...createPreprocessingStep(type, "s1"), enabled }] };
      const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
      expect(code).toContain(`    # STEP_START:s1:${type}\n    ${MARKERS[label]}\n`);
      expect(withPredictionLabels(config, code).steps[0].predictionLabel).toBe(label);
      // Already labelled, so saving adds nothing.
      expect(withPredictionLabelMarkers(code)).toBe(code);
    }
  });

  it.each(MOVED)("a saved %s step (%s) is labelled by what it does", (_name, type, body, label) => {
    const code = codeWith(type, body);
    expect(getPredictionLabel({ id: "s1", type }, code)).toBe(label);

    // An older step may also remove rows, so repeating it always excludes that.
    const marker = label === "training_only" ? TRAINING_ONLY_MARKER : REPEATED_EXCEPT_ROW_REMOVAL_MARKER;
    const saved = withPredictionLabelMarkers(code);
    expect(saved).toBe(
      code.replace(`# STEP_START:s1:${type}\n`, () => `# STEP_START:s1:${type}\n    ${marker}\n`)
    );
    expect(withPredictionLabelMarkers(saved)).toBe(saved);
  });

  it.each([
    '    df = df.fillna({"a": 0})\n    df = df.dropna(subset=["b"])',
    "    df = df.dropna().fillna(0)",
    '    df = df.dropna(subset=["b"]); df["a"] = 0',
    '    df = df.dropna(subset=["b"]) \\\n        .fillna(0)',
    '    if "a" in df.columns: df["a"] = 0\n    df = df.dropna(subset=["b"])',
    '    df = clean(df)\n    df = df.dropna(subset=["b"])',
    '    df = df.loc[df["a"].astype(float) < 100]',
    "    pass",
  ])("hand-edited code is repeated, except any rows it removes: %s", (body) => {
    const code = codeWith("missing_value_handling", body);
    expect(withPredictionLabelMarkers(code)).toContain(`\n    ${REPEATED_EXCEPT_ROW_REMOVAL_MARKER}\n`);
  });

  // Column names that could be mistaken for code.
  const NAMES = ["Price (USD)", "a]b", "it's", "x, y"];
  const CONFIGURED: [PreprocessingStepType, StepConfig][] = [
    ["column_filter", { columns: NAMES.map((name) => ({ name, selected: true })) }],
    ["remove_duplicates", { subsetColumns: NAMES, keep: "last" }],
    ["remove_duplicates", { subsetColumns: [], keep: "first" }],
    ["drop_column_or_row", { target: "column", columns: NAMES, rowIndices: [] }],
    ["drop_column_or_row", { target: "missing_rows", columns: NAMES, rowIndices: [] }],
    ["drop_column_or_row", { target: "row", columns: [], rowIndices: [0, 3] }],
    ["drop_high_null_columns", { thresholdPercent: 62.5, expectedColumns: NAMES }],
  ];
  it.each(CONFIGURED)("a set-up %s step stays training only until its code is edited: %j", (type, config) => {
    const steps = [{ id: "s1", type, enabled: true, config }];
    const code = generatePythonCodeFromConfig({ steps }, BASE_PYTHON_TEMPLATE);
    expect(getPredictionLabel(steps[0], code)).toBe("training_only");
    expect(withPredictionLabelMarkers(code)).toBe(code);

    const edited = code.replace("    # STEP_END:", '    df["age"] = df["age"].fillna(0)\n    # STEP_END:');
    expect(getPredictionLabel(steps[0], edited)).toBe("repeated_at_prediction");
    expect(withPredictionLabelMarkers(edited)).toContain(`\n    ${REPEATED_EXCEPT_ROW_REMOVAL_MARKER}\n`);
  });

  it("corrects the comment when a labelled step's code was edited since", () => {
    const saved = withPredictionLabelMarkers(codeWith("outlier_handling", REMOVE_IQR));
    const edited = withPredictionLabelMarkers(saved.replace(REMOVE_IQR, () => CAP));
    expect(edited).toBe(withPredictionLabelMarkers(codeWith("outlier_handling", CAP)));
    expect(edited).not.toContain("# TRAINING_ONLY:");
  });

  it("a moved step keeps its label and code when switched off and on again", () => {
    const saved = withPredictionLabelMarkers(codeWith("outlier_handling", REMOVE_IQR));
    const [step] = parsePythonCodeToConfig(saved).steps;

    const off = withPredictionLabelMarkers(
      generatePythonCodeFromConfig({ steps: [{ ...step, enabled: false }] }, saved)
    );
    expect(off).toContain(`# STEP_START:s1:outlier_handling\n    ${TRAINING_ONLY_MARKER}\n`);
    expect(getPredictionLabel(step, off)).toBe("training_only");
    expect(parsePythonCodeToConfig(off).steps[0].enabled).toBe(false);

    const on = withPredictionLabelMarkers(generatePythonCodeFromConfig({ steps: [step] }, off));
    expect(on).toContain(REMOVE_IQR);
    expect(on.match(/# TRAINING_ONLY:/g)).toHaveLength(1);
  });

  it("labels an older node's kept code without touching hand-written lines or line endings", () => {
    const code = codeWith("change_dtype", '    df["a"] = df["a"].astype("Int64")\n    df["a"] += 1').replace(
      /\n/g,
      "\r\n"
    );
    const { config, source } = loadPreprocessingConfig({ pythonCode: code });
    expect(keepsOlderNodeCode(source, true, code, config)).toBe(true);

    const saved = withPredictionLabelMarkers(code);
    expect(saved).toContain(`# STEP_START:s1:change_dtype\r\n    ${REPEATED_AT_PREDICTION_MARKER}\r\n`);
    expect(saved.replace(`    ${REPEATED_AT_PREDICTION_MARKER}\r\n`, "")).toBe(code);
    expect(loadPreprocessingConfig({ pythonCode: saved }).config).toEqual(config);
  });

  it("a node saved before the labels doesn't open as edited by hand", () => {
    const config = {
      steps: CONFIGURABLE.map(([type], i) => createPreprocessingStep(type, `s${i}`)),
    };
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    const before = code.replace(/^ +# (TRAINING_ONLY|REPEATED_AT_PREDICTION):.*\n/gm, "");
    expect(before).not.toBe(code);
    expect(generatedSectionMatchesConfig(before, config)).toBe(true);
  });

  it("only labels steps inside the generated function", () => {
    const code = `${BASE_PYTHON_TEMPLATE}\n    # STEP_START:s1:change_dtype\n    # mine`;
    expect(withPredictionLabelMarkers(code)).toBe(code);
  });
});
