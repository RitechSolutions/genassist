import { describe, it, expect } from "vitest";
import {
  BASE_PYTHON_TEMPLATE,
  ChangeDtypeStepConfig,
  DropColumnOrRowStepConfig,
  DropHighNullColumnsStepConfig,
  PreprocessingConfig,
  RemoveDuplicatesStepConfig,
  generatePythonCodeFromConfig,
  parsePythonCodeToConfig,
  createPreprocessingStep,
  getStepTypeDisplayName,
  isTrainingOnlyStep,
  TRAINING_ONLY_MARKER,
} from "@/views/AIAgents/Workflows/nodeDialogs/training/preprocessingConfig";

describe("preprocessingConfig - new operations", () => {
  it("remove_duplicates: generates drop_duplicates code and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "remove_duplicates",
          enabled: true,
          config: {
            subsetColumns: ["email", "name"],
            keep: "last",
          } as RemoveDuplicatesStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df.drop_duplicates(subset=["email", "name"], keep="last")');

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps).toHaveLength(1);
    expect(parsed.steps[0].type).toBe("remove_duplicates");
    expect(parsed.steps[0].config).toEqual({
      subsetColumns: ["email", "name"],
      keep: "last",
    });
  });

  it("remove_duplicates: with no subset compares all columns", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "remove_duplicates",
          enabled: true,
          config: { subsetColumns: [], keep: "first" } as RemoveDuplicatesStepConfig,
        },
      ],
    };
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df.drop_duplicates(keep="first")');
    expect(code).not.toContain("subset=");
  });

  it("drop_column_or_row: column mode generates df.drop(columns=...) and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "drop_column_or_row",
          enabled: true,
          config: {
            target: "column",
            columns: ["legacy_id", "notes"],
            rowIndices: [],
          } as DropColumnOrRowStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df.drop(columns=["legacy_id", "notes"], errors="ignore")');

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps[0].config).toEqual({
      target: "column",
      columns: ["legacy_id", "notes"],
      rowIndices: [],
    });
  });

  it("drop_column_or_row: row mode generates df.drop(index=...) and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "drop_column_or_row",
          enabled: true,
          config: {
            target: "row",
            columns: [],
            rowIndices: [0, 5, 12],
          } as DropColumnOrRowStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df.drop(index=[0, 5, 12], errors="ignore")');

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps[0].config).toEqual({
      target: "row",
      columns: [],
      rowIndices: [0, 5, 12],
    });
  });

  it("drop_high_null_columns: generates a null-percentage filter and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "drop_high_null_columns",
          enabled: true,
          config: { thresholdPercent: 80 } as DropHighNullColumnsStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain("df = df.loc[:, df.isnull().mean() * 100 <= 80]");

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps[0].config).toEqual({ thresholdPercent: 80 });
  });

  it("change_dtype: numeric astype generates code and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: true,
          config: {
            conversions: [{ columnName: "age", dtype: "int" }],
          } as ChangeDtypeStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df["age"] = df["age"].astype("Int64")');

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps[0].config).toEqual({
      conversions: [{ columnName: "age", dtype: "int" }],
    });
  });

  it("change_dtype: datetime uses pd.to_datetime and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: true,
          config: {
            conversions: [{ columnName: "created_at", dtype: "datetime" }],
          } as ChangeDtypeStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain(
      '_parsed_dates = pd.to_datetime(df["created_at"], errors="coerce", format="mixed")'
    );

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps[0].config).toEqual({
      conversions: [{ columnName: "created_at", dtype: "datetime" }],
    });
  });

  it("change_dtype: multiple columns in one step generate and round-trip in order", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: true,
          config: {
            conversions: [
              { columnName: "lag_336", dtype: "float" },
              { columnName: "created_at", dtype: "datetime" },
              { columnName: "is_active", dtype: "bool" },
            ],
          } as ChangeDtypeStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df["lag_336"] = df["lag_336"].astype("float64")');
    expect(code).toContain(
      '_parsed_dates = pd.to_datetime(df["created_at"], errors="coerce", format="mixed")'
    );
    expect(code).toContain('df["is_active"] = df["is_active"].map(');
    expect(code).toContain('.astype("boolean")');

    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps[0].config).toEqual({
      conversions: [
        { columnName: "lag_336", dtype: "float" },
        { columnName: "created_at", dtype: "datetime" },
        { columnName: "is_active", dtype: "bool" },
      ],
    });
  });

  it("createPreprocessingStep gives each new type a sensible default config", () => {
    expect(createPreprocessingStep("remove_duplicates").config).toEqual({
      subsetColumns: [],
      keep: "first",
    });
    expect(createPreprocessingStep("drop_column_or_row").config).toEqual({
      target: "column",
      columns: [],
      rowIndices: [],
    });
    expect(createPreprocessingStep("drop_high_null_columns").config).toEqual({
      thresholdPercent: 80,
    });
    expect(createPreprocessingStep("change_dtype").config).toEqual({
      conversions: [],
    });
  });

  it("getStepTypeDisplayName returns a label for each new type", () => {
    expect(getStepTypeDisplayName("remove_duplicates")).toBe("Remove Duplicate Rows");
    expect(getStepTypeDisplayName("drop_column_or_row")).toBe("Remove Column/Row");
    expect(getStepTypeDisplayName("drop_high_null_columns")).toBe(
      "Remove High-Null Columns"
    );
    expect(getStepTypeDisplayName("change_dtype")).toBe("Change Column Data Type");
  });

  it("multiple new steps chain together in one generated function", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "remove_duplicates",
          enabled: true,
          config: { subsetColumns: [], keep: "first" } as RemoveDuplicatesStepConfig,
        },
        {
          id: "step_2",
          type: "drop_high_null_columns",
          enabled: true,
          config: { thresholdPercent: 50 } as DropHighNullColumnsStepConfig,
        },
        {
          id: "step_3",
          type: "change_dtype",
          enabled: true,
          config: {
            conversions: [{ columnName: "score", dtype: "float" }],
          } as ChangeDtypeStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    const parsed = parsePythonCodeToConfig(code);

    expect(parsed.steps.map((s) => s.type)).toEqual([
      "remove_duplicates",
      "drop_high_null_columns",
      "change_dtype",
    ]);
    expect(parsed.steps[1].config).toEqual({ thresholdPercent: 50 });
    expect(parsed.steps[2].config).toEqual({
      conversions: [{ columnName: "score", dtype: "float" }],
    });
  });

  it("change_dtype: code saved before the Int64/boolean change still parses", () => {
    const code = BASE_PYTHON_TEMPLATE.replace(
      "    # STEP_MARKER_START: Preprocessing steps will be inserted here\n    # STEP_MARKER_END\n",
      [
        "    # STEP_START:step_1:change_dtype",
        '    df["age"] = df["age"].astype("int64")',
        '    df["flag"] = df["flag"].astype("bool")',
        "    # STEP_END:step_1:change_dtype",
        "",
      ].join("\n")
    );
    expect(parsePythonCodeToConfig(code).steps[0].config).toEqual({
      conversions: [
        { columnName: "age", dtype: "int" },
        { columnName: "flag", dtype: "bool" },
      ],
    });
  });
});

describe("preprocessingConfig - bug fixes", () => {
  const roundTrip = (config: PreprocessingConfig) =>
    parsePythonCodeToConfig(generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE));

  it("a disabled step generates no code but survives a save/reopen round-trip", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "remove_duplicates",
          enabled: false,
          config: { subsetColumns: ["email"], keep: "last" } as RemoveDuplicatesStepConfig,
        },
        {
          id: "step_2",
          type: "drop_high_null_columns",
          enabled: true,
          config: { thresholdPercent: 50 } as DropHighNullColumnsStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).not.toContain("drop_duplicates");
    expect(code).toContain("df.isnull().mean() * 100 <= 50");

    expect(parsePythonCodeToConfig(code).steps).toEqual(config.steps);
  });

  it("re-enabling a disabled step brings its code back", () => {
    const disabled = roundTrip({
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: false,
          config: { conversions: [{ columnName: "age", dtype: "float" }] } as ChangeDtypeStepConfig,
        },
      ],
    });
    const reEnabled = { steps: disabled.steps.map((s) => ({ ...s, enabled: true })) };
    expect(generatePythonCodeFromConfig(reEnabled, BASE_PYTHON_TEMPLATE)).toContain(
      'df["age"] = df["age"].astype("float64")'
    );
  });

  it("column names with quotes, backslashes, commas and brackets are escaped and round-trip", () => {
    const tricky = ['say "hi"', "C:\\path", "a, b", "x]y", "it's"];
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "remove_duplicates",
          enabled: true,
          config: { subsetColumns: tricky, keep: "first" } as RemoveDuplicatesStepConfig,
        },
        {
          id: "step_2",
          type: "drop_column_or_row",
          enabled: true,
          config: { target: "column", columns: tricky, rowIndices: [] } as DropColumnOrRowStepConfig,
        },
        {
          id: "step_3",
          type: "change_dtype",
          enabled: true,
          config: {
            conversions: tricky.map((columnName) => ({ columnName, dtype: "string" as const })),
          } as ChangeDtypeStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain(String.raw`"say \"hi\""`);
    expect(code).toContain(String.raw`"C:\\path"`);
    expect(parsePythonCodeToConfig(code).steps).toEqual(config.steps);
  });

  it("a newline in a column name can't break out of the generated comment", () => {
    const code = generatePythonCodeFromConfig(
      {
        steps: [
          {
            id: "step_1",
            type: "change_dtype",
            enabled: true,
            config: {
              conversions: [{ columnName: "a\nimport os", dtype: "float" }],
            } as ChangeDtypeStepConfig,
          },
        ],
      },
      BASE_PYTHON_TEMPLATE
    );
    expect(code).not.toMatch(/^\s*import os/m);
  });

  it("steps with nothing configured yet survive a round-trip with their defaults", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: true,
          config: { conversions: [] } as ChangeDtypeStepConfig,
        },
        {
          id: "step_2",
          type: "drop_column_or_row",
          enabled: true,
          config: { target: "row", columns: [], rowIndices: [] } as DropColumnOrRowStepConfig,
        },
        {
          id: "step_3",
          type: "drop_column_or_row",
          enabled: true,
          config: { target: "column", columns: [], rowIndices: [] } as DropColumnOrRowStepConfig,
        },
      ],
    };
    expect(roundTrip(config).steps).toEqual(config.steps);
  });

  it("int conversion uses nullable Int64 and bool conversion maps text values", () => {
    const code = generatePythonCodeFromConfig(
      {
        steps: [
          {
            id: "step_1",
            type: "change_dtype",
            enabled: true,
            config: {
              conversions: [
                { columnName: "age", dtype: "int" },
                { columnName: "flag", dtype: "bool" },
              ],
            } as ChangeDtypeStepConfig,
          },
        ],
      },
      BASE_PYTHON_TEMPLATE
    );
    expect(code).toContain('df["age"] = df["age"].astype("Int64")');
    expect(code).toContain(
      'df["flag"] = df["flag"].map(lambda v: v if pd.isna(v) else {"true": True, "false": False, "1": True, "0": False, "1.0": True, "0.0": False, "yes": True, "no": False}.get(str(v).strip().lower(), v)).astype("boolean")'
    );
  });

  it("datetime conversion fails on unreadable values instead of silently emptying them", () => {
    const code = generatePythonCodeFromConfig(
      {
        steps: [
          {
            id: "step_1",
            type: "change_dtype",
            enabled: true,
            config: {
              conversions: [{ columnName: "created_at", dtype: "datetime" }],
            } as ChangeDtypeStepConfig,
          },
        ],
      },
      BASE_PYTHON_TEMPLATE
    );
    expect(code).toContain('_unparsed = df["created_at"].notna() & _parsed_dates.isna()');
    expect(code).toContain("raise ValueError(");
    expect(code).toContain('df["created_at"] = _parsed_dates');
  });

  it("datetime code saved in the older one-line form still parses", () => {
    const code = BASE_PYTHON_TEMPLATE.replace(
      "    # STEP_MARKER_START: Preprocessing steps will be inserted here\n    # STEP_MARKER_END\n",
      [
        "    # STEP_START:step_1:change_dtype",
        '    df["d"] = pd.to_datetime(df["d"], errors="coerce")',
        "    # STEP_END:step_1:change_dtype",
        "",
      ].join("\n")
    );
    expect(parsePythonCodeToConfig(code).steps[0].config).toEqual({
      conversions: [{ columnName: "d", dtype: "datetime" }],
    });
  });

  it("category conversion generates astype(\"category\") and round-trips", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: true,
          config: {
            conversions: [{ columnName: "level", dtype: "category" }],
          } as ChangeDtypeStepConfig,
        },
      ],
    };
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df["level"] = df["level"].astype("category")');
    expect(parsePythonCodeToConfig(code).steps).toEqual(config.steps);
  });
});

describe("preprocessingConfig - string conversion keeps missing values missing", () => {
  it("generates astype(\"string\"), not astype(\"str\") which turns NaN into the text \"nan\"", () => {
    const config: PreprocessingConfig = {
      steps: [
        {
          id: "step_1",
          type: "change_dtype",
          enabled: true,
          config: { conversions: [{ columnName: "zip", dtype: "string" }] } as ChangeDtypeStepConfig,
        },
      ],
    };

    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('df["zip"] = df["zip"].astype("string")');
    expect(code).not.toContain('.astype("str")');
    expect(parsePythonCodeToConfig(code).steps).toEqual(config.steps);
  });

  it("still parses code saved with the older astype(\"str\") form", () => {
    const code = generatePythonCodeFromConfig(
      {
        steps: [
          {
            id: "step_1",
            type: "change_dtype",
            enabled: true,
            config: { conversions: [{ columnName: "zip", dtype: "string" }] } as ChangeDtypeStepConfig,
          },
        ],
      },
      BASE_PYTHON_TEMPLATE
    ).replace('.astype("string")', '.astype("str")');

    expect(parsePythonCodeToConfig(code).steps[0].config).toEqual({
      conversions: [{ columnName: "zip", dtype: "string" }],
    });
  });
});

describe("preprocessingConfig - column checks (DP-19)", () => {
  const steps: PreprocessingConfig["steps"] = [
    {
      id: "step_filter",
      type: "column_filter",
      enabled: true,
      config: {
        columns: [
          { name: "city", selected: true },
          { name: "age", selected: true },
          { name: "id", selected: false },
        ],
      },
    },
    {
      id: "step_dupes",
      type: "remove_duplicates",
      enabled: true,
      config: { subsetColumns: ["city"], keep: "first" } as RemoveDuplicatesStepConfig,
    },
    {
      id: "step_drop",
      type: "drop_column_or_row",
      enabled: true,
      config: { target: "column", columns: ["age"], rowIndices: [] } as DropColumnOrRowStepConfig,
    },
    {
      id: "step_dtype",
      type: "change_dtype",
      enabled: true,
      config: {
        conversions: [
          { columnName: "city", dtype: "category" },
          { columnName: 'we"ird', dtype: "string" },
        ],
      } as ChangeDtypeStepConfig,
    },
  ];

  it("checks every column a step uses before using it, naming the step", () => {
    const code = generatePythonCodeFromConfig({ steps }, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('_missing = [c for c in ["city", "age"] if c not in df.columns]');
    expect(code).toContain('raise ValueError("Column Filter: column(s) not found in the data: " + ", ".join(_missing))');
    expect(code).toContain('_missing = [c for c in ["city"] if c not in df.columns]');
    expect(code).toContain('"Remove Duplicate Rows: column(s) not found in the data: "');
    // Removing a column that's already gone stays a no-op (errors="ignore")
    expect(code).not.toContain('"Remove Column/Row: column(s) not found in the data: "');
    expect(code).toContain('df = df.drop(columns=["age"], errors="ignore")');
    expect(code).toContain('_missing = [c for c in ["city", "we\\"ird"] if c not in df.columns]');
    expect(code).toContain('"Change Column Data Type: column(s) not found in the data: "');
    // The check comes before the step's own code
    expect(code.indexOf('in ["city", "age"] if')).toBeLessThan(code.indexOf('df = df[["city", "age"]]'));
  });

  it("still parses every step back after adding the checks", () => {
    const code = generatePythonCodeFromConfig({ steps }, BASE_PYTHON_TEMPLATE);
    const parsed = parsePythonCodeToConfig(code);
    expect(parsed.steps.map((s) => s.type)).toEqual(steps.map((s) => s.type));
    expect(parsed.steps[1].config).toEqual(steps[1].config);
    expect(parsed.steps[2].config).toEqual(steps[2].config);
    expect(parsed.steps[3].config).toEqual(steps[3].config);
    // Only the selected columns are written, so only they come back selected
    const filter = parsed.steps[0].config as { columns: { name: string; selected: boolean }[] };
    expect(filter.columns.filter((c) => c.selected).map((c) => c.name)).toEqual(["city", "age"]);
  });

  it("adds no check to steps that name no columns", () => {
    const code = generatePythonCodeFromConfig(
      {
        steps: [
          {
            id: "step_rows",
            type: "drop_column_or_row",
            enabled: true,
            config: { target: "row", columns: [], rowIndices: [0, 2] } as DropColumnOrRowStepConfig,
          },
          {
            id: "step_nulls",
            type: "drop_high_null_columns",
            enabled: true,
            config: { thresholdPercent: 50 } as DropHighNullColumnsStepConfig,
          },
          {
            id: "step_dupes_all",
            type: "remove_duplicates",
            enabled: true,
            config: { subsetColumns: [], keep: "first" } as RemoveDuplicatesStepConfig,
          },
        ],
      },
      BASE_PYTHON_TEMPLATE
    );
    expect(code).not.toContain("_missing");
  });
});

describe("preprocessingConfig - Remove Column/Row moved from Train Model (2.4)", () => {
  const step = (config: DropColumnOrRowStepConfig, enabled = true): PreprocessingConfig => ({
    steps: [{ id: "step_mr", type: "drop_column_or_row", enabled, config }],
  });

  it("missing_rows mode drops rows with a gap in the chosen columns and round-trips", () => {
    const config = step({ target: "missing_rows", columns: ["age", "income"], rowIndices: [] });
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);

    expect(code).toContain('_missing = [c for c in ["age", "income"] if c not in df.columns]');
    expect(code).toContain('    df = df.dropna(subset=["age", "income"])\n    df = df.reset_index(drop=True)');
    expect(parsePythonCodeToConfig(code).steps[0]).toEqual(config.steps[0]);
  });

  it("missing_rows mode with no columns picked generates nothing but keeps its mode", () => {
    const config = step({ target: "missing_rows", columns: [], rowIndices: [] });
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);

    expect(code).not.toContain("dropna");
    expect(parsePythonCodeToConfig(code).steps[0].config).toEqual({
      target: "missing_rows",
      columns: [],
      rowIndices: [],
    });
  });

  it("every mode prints one STEP_REPORT line with what it removed", () => {
    const missingRows = generatePythonCodeFromConfig(
      step({ target: "missing_rows", columns: ["age", "income"], rowIndices: [] }),
      BASE_PYTHON_TEMPLATE
    );
    // The exact line backend/tests/unit/test_preprocessing_step_reports.py runs.
    expect(missingRows).toContain(
      '    print("STEP_REPORT:" + _json.dumps({"stepId": "step_mr", "step": "drop_column_or_row", "mode": "missing_rows", "axis": "rows", "removed": _rows_before - len(df), "total": _rows_before, "columns": ["age", "income"]}))'
    );

    const columns = generatePythonCodeFromConfig(
      step({ target: "column", columns: ["notes"], rowIndices: [] }),
      BASE_PYTHON_TEMPLATE
    );
    expect(columns).toContain('_removed_columns = [c for c in ["notes"] if c in df.columns]');
    expect(columns).toContain('"axis": "columns", "removed": len(_removed_columns), "total": _columns_before');

    const rows = generatePythonCodeFromConfig(
      step({ target: "row", columns: [], rowIndices: [3] }),
      BASE_PYTHON_TEMPLATE
    );
    expect(rows).toContain('"mode": "row", "axis": "rows", "removed": _rows_before - len(df)');

    for (const code of [missingRows, columns, rows]) {
      expect(code.match(/print\("STEP_REPORT:"/g)).toHaveLength(1);
      expect(code).toContain("    import json as _json");
    }
  });

  it("is marked training only, in the code and by isTrainingOnlyStep", () => {
    const code = generatePythonCodeFromConfig(
      step({ target: "column", columns: ["notes"], rowIndices: [] }),
      BASE_PYTHON_TEMPLATE
    );
    expect(code).toContain(
      `    # STEP_START:step_mr:drop_column_or_row\n    ${TRAINING_ONLY_MARKER}\n`
    );
    expect(isTrainingOnlyStep("drop_column_or_row")).toBe(true);
    expect(isTrainingOnlyStep("change_dtype")).toBe(false);
    expect(isTrainingOnlyStep("remove_duplicates")).toBe(false);
  });

  it("a switched-off missing_rows step keeps its config and generates no code", () => {
    const config = step({ target: "missing_rows", columns: ["age"], rowIndices: [] }, false);
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);

    expect(code).not.toContain("dropna");
    expect(code).not.toContain("STEP_REPORT");
    expect(parsePythonCodeToConfig(code).steps[0]).toEqual(config.steps[0]);
  });

  it("code saved before this change (no report, no marker) still reads back", () => {
    const saved = BASE_PYTHON_TEMPLATE.replace(
      "    # STEP_MARKER_START: Preprocessing steps will be inserted here\n    # STEP_MARKER_END\n",
      [
        "    # STEP_START:step_old:drop_column_or_row",
        '    # STEP_CONFIG:{"target":"column"}',
        "    # Remove column(s)",
        '    df = df.drop(columns=["legacy_id"], errors="ignore")',
        "    # STEP_END:step_old:drop_column_or_row",
        "",
      ].join("\n")
    );
    expect(parsePythonCodeToConfig(saved).steps).toEqual([
      {
        id: "step_old",
        type: "drop_column_or_row",
        enabled: true,
        config: { target: "column", columns: ["legacy_id"], rowIndices: [] },
      },
    ]);
  });
});

describe("preprocessingConfig - Remove High-Null Columns lists what it removed (2.14)", () => {
  const step = (config: DropHighNullColumnsStepConfig): PreprocessingConfig => ({
    steps: [{ id: "step_hn", type: "drop_high_null_columns", enabled: true, config }],
  });

  it("reports the removed columns and the threshold", () => {
    const code = generatePythonCodeFromConfig(step({ thresholdPercent: 60 }), BASE_PYTHON_TEMPLATE);
    expect(code).toContain("    df = df.loc[:, df.isnull().mean() * 100 <= 60]");
    expect(code).toContain(
      '    print("STEP_REPORT:" + _json.dumps({"stepId": "step_hn", "step": "drop_high_null_columns", "mode": "high_null", "axis": "columns", "removed": len(_removed_columns), "total": len(_columns_before), "columns": _removed_columns, "thresholdPercent": 60}))'
    );
    expect(parsePythonCodeToConfig(code).steps[0].config).toEqual({ thresholdPercent: 60 });
  });

  it("keeps the columns removed at the last Run and sends them as expected", () => {
    const config = step({ thresholdPercent: 80, expectedColumns: ["notes", "fax"] });
    const code = generatePythonCodeFromConfig(config, BASE_PYTHON_TEMPLATE);
    expect(code).toContain('"thresholdPercent": 80, "expected": ["notes", "fax"]}))');
    expect(parsePythonCodeToConfig(code).steps[0]).toEqual(config.steps[0]);
  });
});
