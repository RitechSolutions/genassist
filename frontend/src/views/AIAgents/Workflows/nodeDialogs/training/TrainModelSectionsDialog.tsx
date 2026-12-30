import React, { useState, useEffect, useMemo } from "react";
import {
  TrainModelNodeData,
  DataChecksConfig,
  HyperparameterOptimizationMethod,
  OptimizationConfig,
  OutlierHandlingConfig,
  OutlierHandlingItem,
  CategoricalEncodingConfig,
  CategoricalEncodingItem,
  MissingValueHandlingConfig,
  MissingValueHandlingItem,
  FeatureEngineeringConfig,
  FeatureEngineeringItem,
  TargetTransform,
} from "../../types/nodes";
import { Button } from "@/components/button";
import { RichInput } from "@/components/richInput";
import { RichTextarea } from "@/components/richTextarea";
import { Label } from "@/components/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { Slider } from "@/components/slider";
import { Switch } from "@/components/switch";
import { useToast } from "@/components/use-toast";
import { Save, Plus, X, Search } from "lucide-react";
import { Badge } from "@/components/badge";
import { CollapsibleSection } from "@/components/CollapsibleSection";
import { NodeConfigPanel } from "../../components/NodeConfigPanel";
import { BaseNodeDialogProps } from "../base";
import { DraggableInput } from "../../components/custom/DraggableInput";
import { analyzeCSV, getSearchPlan, SearchPlan } from "@/services/mlModels";
import { CSVAnalysisDisplay } from "./components/CSVAnalysisDisplay";
import { OutlierHandler } from "./components/OutlierHandler";
import { CategoricalEncodingHandler } from "./components/CategoricalEncodingHandler";
import { MissingValueHandler } from "./components/MissingValueHandler";
import {
  AUTO_SCORING,
  isAutoScoring,
  scoringGroupsFor,
  onlyTaskTypeFor,
  scoringLabel,
  scoringTaskTypeFor,
} from "./scoringOptions";
import { FeatureEngineeringHandler } from "./components/FeatureEngineeringHandler";
import { ChoiceFieldInput, ModelParametersForm } from "./components/ModelParametersForm";
import { MovedToPreprocessing } from "./components/MovedToPreprocessing";
import {
  classWeightFieldFor,
  knownTask,
  modelsForTask,
  objectiveFieldFor,
} from "./modelSettings";
import { DataChecksFields } from "./components/DataChecksFields";
import { changedChecks, checksSummary, hasLimitErrors } from "./dataChecks";
import { lastRunSummary } from "./lastRun";
import { useWorkflowExecution } from "../../context/WorkflowExecutionContext";
import { useTrainingInputFile } from "../../hooks/useTrainingInputFile";
import { useNodeDialogState } from "../useNodeDialogState";
import { ML_MODEL_TYPES } from "@/constants/mlModelTypes";
import {
  OPTIMIZATION_LIMITS,
  optimizationConfigErrors,
  withoutOtherMethodsSettings,
} from "./optimizationLimits";

const HYPERPARAMETER_OPTIMIZATION_METHODS: {
  value: HyperparameterOptimizationMethod;
  label: string;
  description: string;
}[] = [
  { value: "none", label: "No Optimization", description: "Train once with the fixed parameters above." },
  {
    value: "random_search",
    label: "Random Search",
    description: "Randomly samples parameter combinations from a curated search space.",
  },
  {
    value: "grid_search",
    label: "Grid Search",
    description: "Exhaustively tries every combination on a discretized grid. Slower, thorough.",
  },
  {
    value: "bayesian_optimization",
    label: "Bayesian Optimization",
    description: "Uses Optuna to sequentially focus the search on promising regions.",
  },
];

export type TrainModelDialogProps = BaseNodeDialogProps<
  TrainModelNodeData,
  TrainModelNodeData
>;

// The Group Column choice for "no group column" (a Select item can't be empty).
const NO_GROUP_COLUMN = "__none__";

/**
 * Train Model in sections that follow the order the node runs in: task type
 * and data, split and scoring, prepare, model, tuning, then the checks a
 * pipeline run makes on its data, with the last run on top. Behind the workflow.mlRedesign feature switch.
 */
export const TrainModelSectionsDialog: React.FC<TrainModelDialogProps> = (props) => {
  const { isOpen, onClose, data, onUpdate, nodeId } = props;
  const resolveInputFile = useTrainingInputFile(nodeId);

  const { values, setField, setValues, merged } = useNodeDialogState(
    props,
    () => ({
      name: data.name || "Train Model",
      fileUrl: data.fileUrl || "",
      modelType: data.modelType || "xgboost",
      targetColumn: data.targetColumn || "",
      featureColumns: data.featureColumns || [],
      modelParameters: data.modelParameters || {},
      validationSplit: data.validationSplit || 0.2,
      randomSeed: data.randomSeed as number | undefined,
      splitGapDays: data.splitGapDays as number | undefined,
      analysisResult: data.analysisResult || null,
      // A node with a date column and no split method trains on a time split.
      splitMethod: data.splitMethod || (data.dateColumn ? "time_based" : "random"),
      dateColumn: data.dateColumn || "",
      groupColumn: data.groupColumn || "",
      hyperparameterOptimization: data.hyperparameterOptimization || "none",
      optimizationConfig: data.optimizationConfig || {},
      scalingMethod: data.scalingMethod || "auto",
      taskType: data.taskType || "auto",
      outlierHandling: data.outlierHandling || ([] as OutlierHandlingItem[]),
      categoricalEncoding:
        data.categoricalEncoding || ([] as CategoricalEncodingItem[]),
      missingValueHandling:
        data.missingValueHandling || ([] as MissingValueHandlingItem[]),
      featureEngineering:
        data.featureEngineering || ([] as FeatureEngineeringItem[]),
      targetTransform: data.targetTransform,
      dataChecks: data.dataChecks || ({} as DataChecksConfig),
    }),
    (v) => ({
      name: v.name,
      fileUrl: v.fileUrl,
      analysisResult: v.analysisResult || undefined,
      modelType: v.modelType,
      targetColumn: v.targetColumn,
      featureColumns: v.featureColumns,
      // A parameter added by name but left empty isn't set.
      modelParameters: Object.fromEntries(
        Object.entries(v.modelParameters).filter(([, value]) => value !== "")
      ),
      validationSplit: v.validationSplit,
      // Always sent, so clearing a field removes the saved value.
      randomSeed:
        v.randomSeed !== undefined && Number.isFinite(v.randomSeed) ? v.randomSeed : undefined,
      splitGapDays:
        v.splitMethod === "time_based" && v.splitGapDays && Number.isFinite(v.splitGapDays)
          ? v.splitGapDays
          : undefined,
      // A split method the node never stored and that is only the implied
      // default (time-based with a date column) isn't written back, so
      // opening such a node doesn't count as a change.
      splitMethod:
        !data.splitMethod && v.splitMethod === (data.dateColumn ? "time_based" : "random")
          ? data.splitMethod
          : v.splitMethod,
      dateColumn: v.splitMethod === "time_based" ? v.dateColumn : undefined,
      groupColumn: v.splitMethod === "time_based" && v.groupColumn ? v.groupColumn : undefined,
      hyperparameterOptimization: v.hyperparameterOptimization,
      // With Tuning off only the metric (set under Split and scoring) is kept.
      optimizationConfig:
        v.hyperparameterOptimization === "none"
          ? v.optimizationConfig.scoring
            ? { scoring: v.optimizationConfig.scoring }
            : undefined
          : v.optimizationConfig,
      scalingMethod: v.scalingMethod,
      taskType: v.taskType,
      outlierHandling: v.outlierHandling,
      categoricalEncoding: v.categoricalEncoding,
      missingValueHandling: v.missingValueHandling,
      featureEngineering: v.featureEngineering,
      targetTransform: v.targetTransform,
      dataChecks: changedChecks(v.dataChecks),
    })
  );

  // Linear/Ridge/Lasso/Elastic Net only support regression and Logistic
  // Regression only classification - keep taskType in sync with those so it
  // never disagrees with modelType (the backend rejects a conflict).
  const onlyTaskType = onlyTaskTypeFor(values.modelType);
  useEffect(() => {
    if (onlyTaskType && values.taskType !== onlyTaskType) {
      setField("taskType", onlyTaskType);
    }
  }, [onlyTaskType, values.taskType, setField]);

  // targetTransform (ratio target) is only meaningful for regression - clear
  // it if the task becomes classification so the two never disagree.
  useEffect(() => {
    if (values.taskType === "classification" && values.targetTransform) {
      setField("targetTransform", undefined);
    }
  }, [values.taskType, values.targetTransform, setField]);

  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const { toast } = useToast();

  // Each section is one line until opened; a node without its file or target opens the first.
  const [openSections, setOpenSections] = useState({
    task: !data.targetColumn || !data.fileUrl,
    split: false,
    prepare: false,
    model: !data.modelType,
    tuning: false,
    checks: false,
  });
  const toggleSection = (section: keyof typeof openSections) =>
    setOpenSections((prev) => ({ ...prev, [section]: !prev[section] }));

  // Training Configuration steps - shown one at a time via the ADD button
  // below (same UX as the Data Preprocessing node's step list), except each
  // of these four can only be added once. Initialized from any existing
  // config so a previously-configured node still shows its steps on reopen.
  const trainingStepTypes = [
    "outlier",
    "encoding",
    "missingValues",
    "featureEngineering",
  ] as const;
  type TrainingStepType = (typeof trainingStepTypes)[number];
  const trainingStepDisplayName: Record<TrainingStepType, string> = {
    outlier: "Handle Outliers",
    encoding: "Categorical Encoding",
    missingValues: "Handle Missing Values",
    featureEngineering: "Feature Engineering",
  };
  const [activeTrainingSteps, setActiveTrainingSteps] = useState<
    TrainingStepType[]
  >(() => {
    const initial: TrainingStepType[] = [];
    if ((data.outlierHandling || []).length > 0) initial.push("outlier");
    if ((data.categoricalEncoding || []).length > 0) initial.push("encoding");
    if ((data.missingValueHandling || []).length > 0)
      initial.push("missingValues");
    if ((data.featureEngineering || []).length > 0)
      initial.push("featureEngineering");
    return initial;
  });
  const handleAddTrainingStep = (type: TrainingStepType) => {
    setActiveTrainingSteps((prev) =>
      prev.includes(type) ? prev : [...prev, type]
    );
  };
  const handleRemoveTrainingStep = (type: TrainingStepType) => {
    setActiveTrainingSteps((prev) => prev.filter((t) => t !== type));
    if (type === "outlier") setField("outlierHandling", []);
    else if (type === "encoding") setField("categoricalEncoding", []);
    else if (type === "missingValues") setField("missingValueHandling", []);
    else if (type === "featureEngineering") setField("featureEngineering", []);
  };

  // Clean up featureColumns: remove targetColumn and invalid columns
  useEffect(() => {
    setValues((v) => {
      let cleaned = [...v.featureColumns];

      // Remove targetColumn if it's in featureColumns
      if (v.targetColumn) {
        cleaned = cleaned.filter((col) => col !== v.targetColumn);
      }

      // If we have analysisResult, only keep columns that exist in the analysis
      if (v.analysisResult) {
        const analysis = v.analysisResult;
        cleaned = cleaned.filter((col) => analysis.column_names.includes(col));
      }

      return { ...v, featureColumns: cleaned };
    });
  }, [values.targetColumn, values.analysisResult, setValues]);

  const optimizationErrors = optimizationConfigErrors(
    values.hyperparameterOptimization,
    values.optimizationConfig,
    data.optimizationConfig
  );
  const hasOptimizationErrors = Object.keys(optimizationErrors).length > 0;

  const hasCheckErrors = hasLimitErrors(values.dataChecks);

  const handleSave = () => {
    if (hasOptimizationErrors || hasCheckErrors) return;

    if (!values.targetColumn.trim()) {
      toast({
        title: "Validation Error",
        description: "Please specify the target column",
        variant: "destructive",
      });
      return;
    }

    if (values.featureColumns.length === 0) {
      toast({
        title: "Validation Error",
        description: "Please select at least one feature column",
        variant: "destructive",
      });
      return;
    }

    if (values.splitMethod === "time_based" && !values.dateColumn.trim()) {
      toast({
        title: "Validation Error",
        description: "Please specify a date column for a time-based split",
        variant: "destructive",
      });
      return;
    }

    onUpdate(merged);
    onClose();
  };

  const handleAnalyzeCSV = async () => {
    if (!values.fileUrl.trim()) {
      toast({
        title: "Validation Error",
        description: "Please provide a file URL to analyze",
        variant: "destructive",
      });
      return;
    }

    // The source's current settings or its latest run - never an unfilled
    // {{source.data_path}}.
    const input = resolveInputFile(values.fileUrl);
    if (input.ok === false) {
      toast({ title: "Can't analyze yet", description: input.message, variant: "destructive" });
      return;
    }

    try {
      setIsAnalyzing(true);

      const result = await analyzeCSV(input.fileUrl, undefined, input.file);
      setField("analysisResult", result);
      // Data with a date column is split by time by default (GEN-81). Only
      // for a new node (never given a target or analyzed) whose split wasn't
      // picked by hand: a saved node keeps the split it has.
      // A column named like a date wins over another that only reads as one.
      const dateColumns = result.columns_info.filter((col) => col.is_date);
      const dateColumn = (
        dateColumns.find((col) => /date|time|day|month|week|year|period/i.test(col.name)) ??
        dateColumns[0]
      )?.name;
      const isNewNode = !data.targetColumn && !data.analysisResult;
      if (dateColumn && isNewNode && !splitChosen) {
        setValues((v) => ({ ...v, splitMethod: "time_based", dateColumn: v.dateColumn || dateColumn }));
      }

      toast({
        title: "Analysis Complete",
        description: `Found ${result.column_count} columns and ${result.row_count} rows`,
      });
    } catch (err) {
      toast({
        title: "Analysis Failed",
        description: err instanceof Error ? err.message : "Failed to analyze CSV file",
        variant: "destructive",
      });
    } finally {
      setIsAnalyzing(false);
    }
  };


  const addFeatureColumn = () => {
    setField("featureColumns", [...values.featureColumns, ""]);
  };

  const removeFeatureColumn = (index: number) => {
    setField(
      "featureColumns",
      values.featureColumns.filter((_, i) => i !== index)
    );
  };

  const handleFeatureColumnToggle = (columnName: string) => {
    // Prevent adding targetColumn as a feature
    if (columnName === values.targetColumn) {
      return;
    }
    const isSelected = values.featureColumns.includes(columnName);
    if (isSelected) {
      setField(
        "featureColumns",
        values.featureColumns.filter((col) => col !== columnName)
      );
    } else {
      setField("featureColumns", [...values.featureColumns, columnName]);
    }
  };

  const handleCommaSeparatedInputChange = (value: string) => {
    // Parse comma-separated values
    const parsedColumns = value
      .split(",")
      .map((col) => col.trim())
      .filter((col) => col.length > 0);
    setField("featureColumns", parsedColumns);
  };

  const handleModelTypeChange = (value: string) => {
    setField("modelType", value as TrainModelNodeData["modelType"]);
  };

  const handleScalingMethodChange = (value: string) => {
    setField("scalingMethod", value as TrainModelNodeData["scalingMethod"]);
  };

  const handleTaskTypeChange = (value: string) => {
    const taskType = value as TrainModelNodeData["taskType"];
    // Models that don't fit the task are hidden; one that was chosen is
    // replaced by the default instead of staying selected out of sight.
    const fits = modelsForTask(taskType).some((model) => model.value === values.modelType);
    setValues((v) => ({ ...v, taskType, ...(fits ? {} : { modelType: "xgboost" as const }) }));
  };

  const isTaskTypeLocked = onlyTaskType !== undefined;
  const modelTypeLabel =
    ML_MODEL_TYPES.find((option) => option.value === values.modelType)?.label ?? values.modelType;

  // Set once the split method is picked by hand, so Analyze doesn't change it.
  const [splitChosen, setSplitChosen] = useState(false);
  const handleSplitMethodChange = (value: string) => {
    setSplitChosen(true);
    setField("splitMethod", value as TrainModelNodeData["splitMethod"]);
  };

  const handleHyperparameterOptimizationChange = (value: string) => {
    const method = value as HyperparameterOptimizationMethod;
    setValues((v) => ({
      ...v,
      hyperparameterOptimization: method,
      optimizationConfig: withoutOtherMethodsSettings(method, v.optimizationConfig),
    }));
  };

  const scoringTaskType = scoringTaskTypeFor(values.modelType, values.taskType);
  // "auto" typed into the old free-text field means the same as unset.
  const savedScoring = isAutoScoring(values.optimizationConfig.scoring)
    ? undefined
    : values.optimizationConfig.scoring;
  // A scoring value saved before the dropdown (free text) or for another task
  // stays selectable so it isn't silently dropped; training explains the problem.
  const savedScoringNotOffered =
    !!savedScoring &&
    !scoringGroupsFor(scoringTaskType).some((group) =>
      group.options.some((option) => option.value === savedScoring)
    );

  const updateOptimizationConfig = (patch: Partial<OptimizationConfig>) => {
    setField("optimizationConfig", { ...values.optimizationConfig, ...patch });
  };

  // Options that don't apply to the task type are hidden, not greyed out.
  const knownTaskType = knownTask(values.modelType, values.taskType);
  const modelOptions = modelsForTask(values.taskType);
  const objectiveField = objectiveFieldFor(values.modelType, knownTaskType);
  const classWeightField = classWeightFieldFor(values.modelType, knownTaskType);

  // The model's parameter form and the search's size, from the backend's
  // own search space (debounced while typing).
  const [searchPlan, setSearchPlan] = useState<SearchPlan | null>(null);
  const planRequest = useMemo(
    () =>
      JSON.stringify({
        modelType: values.modelType,
        modelParameters: values.modelParameters,
        hyperparameterOptimization: values.hyperparameterOptimization,
        optimizationConfig: values.optimizationConfig,
      }),
    [values.modelType, values.modelParameters, values.hyperparameterOptimization, values.optimizationConfig]
  );
  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      getSearchPlan(JSON.parse(planRequest))
        .then((plan) => {
          if (!cancelled) setSearchPlan(plan);
        })
        .catch(() => {
          // The form falls back to named parameters; the size check still
          // runs when the node does.
          if (!cancelled) setSearchPlan(null);
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [planRequest, isOpen]);
  const plan = values.hyperparameterOptimization === "none" ? null : searchPlan?.plan ?? null;
  const searchTooLarge =
    (!!plan && !!searchPlan && plan.fits > searchPlan.maxFits) ||
    (!!searchPlan?.error && values.hyperparameterOptimization !== "none");
  const searchSizeText = searchPlan?.error && values.hyperparameterOptimization !== "none"
    ? searchPlan.error
    : plan
    ? `Trains about ${plan.fits.toLocaleString()} models (${plan.candidates.toLocaleString()} parameter sets × ${plan.cv_folds} folds)` +
      (searchPlan ? `, limit ${searchPlan.maxFits.toLocaleString()}.` : ".") +
      (searchTooLarge ? " Use fewer values, folds, iterations or trials, or fix some parameters under Model." : "")
    : undefined;

  const { getLatestNodeOutput } = useWorkflowExecution();
  const latest = nodeId ? getLatestNodeOutput(nodeId) : undefined;
  const lastRun =
    latest?.status === "success" ? lastRunSummary(latest.output, latest.timestamp) : undefined;

  const taskLabel =
    values.taskType === "classification"
      ? "Classification"
      : values.taskType === "regression"
      ? "Regression"
      : "Auto-detect";
  const stepNames = activeTrainingSteps.map((step) => trainingStepDisplayName[step]);
  const sectionSummaries = {
    task: `${taskLabel} · target ${values.targetColumn || "not set"} · ${values.featureColumns.length} feature${values.featureColumns.length === 1 ? "" : "s"}`,
    split: `${values.splitMethod === "time_based" ? `Time-based${values.dateColumn ? ` by ${values.dateColumn}` : ""}` : "Random"} · ${Math.round(values.validationSplit * 100)}% validation · ${savedScoring ? scoringLabel(savedScoring) ?? savedScoring : "Auto metric"}`,
    prepare: stepNames.length > 0 ? stepNames.join(", ") : "No steps",
    model: `${modelTypeLabel} · scaling ${values.scalingMethod}`,
    tuning:
      values.hyperparameterOptimization === "none"
        ? "Off"
        : `${HYPERPARAMETER_OPTIMIZATION_METHODS.find((m) => m.value === values.hyperparameterOptimization)?.label ?? values.hyperparameterOptimization}${plan ? ` · ${plan.fits.toLocaleString()} models` : ""}`,
    checks: checksSummary(values.dataChecks),
  };


  return (
    <>
      <NodeConfigPanel
        isOpen={isOpen}
        onClose={onClose}
        footer={
          <>
            {hasOptimizationErrors && (
              <p role="alert" className="mr-auto text-xs text-destructive">
                Fix the settings under Tuning to save.
              </p>
            )}
            {!hasOptimizationErrors && hasCheckErrors && (
              <p role="alert" className="mr-auto text-xs text-destructive">
                Fix the limits under Data checks to save.
              </p>
            )}
            <Button variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button onClick={handleSave} disabled={hasOptimizationErrors || hasCheckErrors}>
              <Save className="h-4 w-4 mr-2" />
              Save Changes
            </Button>
          </>
        }
        {...props}
        data={merged}
      >
        <div className="space-y-4">
          {/* Node Name */}
          <div className="space-y-2">
            <Label htmlFor="name">Node Name</Label>
            <RichInput
              id="name"
              value={values.name}
              onChange={(e) => setField("name", e.target.value)}
              placeholder="Enter the name of this node"
              className="w-full"
            />
          </div>

          {/* Last run */}
          <p className="text-xs text-muted-foreground" data-testid="train-model-last-run">
            {lastRun ? `Last run: ${lastRun}` : "Not run yet."}
          </p>

          {/* 1 Task type and data */}
          <CollapsibleSection
            title="1 Task type and data"
            summary={openSections.task ? undefined : sectionSummaries.task}
            open={openSections.task}
            onOpenChange={() => toggleSection("task")}
          >
            <div className="space-y-4">
              {/* Task Type */}
              <div className="space-y-2">
                <Label htmlFor="taskType">Task Type</Label>
                <Select
                  value={values.taskType}
                  onValueChange={handleTaskTypeChange}
                  disabled={isTaskTypeLocked}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue placeholder="Select task type" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="auto">Auto-detect</SelectItem>
                    <SelectItem value="classification">Classification</SelectItem>
                    <SelectItem value="regression">Regression</SelectItem>
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  {isTaskTypeLocked
                    ? `${modelTypeLabel} only supports ${onlyTaskType}`
                    : "Choose first: the rest of the dialog only offers what fits the task. Auto-detect infers it from the target column."}
                </p>
              </div>

              {/* File URL */}
              <div className="space-y-2" data-field="fileUrl">
                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <DraggableInput
                      id="fileUrl"
                      label="File URL"
                      value={values.fileUrl}
                      onChange={(e) => setField("fileUrl", e.target.value)}
                      placeholder="Enter file URL or drag variable"
                      className="w-full"
                    />
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={handleAnalyzeCSV}
                    disabled={isAnalyzing || !values.fileUrl.trim()}
                    className="mb-0"
                  >
                    <Search className="h-4 w-4 mr-2" />
                    {isAnalyzing ? "Analyzing..." : "Analyze"}
                  </Button>
                </div>
                {values.analysisResult && (
                  <CSVAnalysisDisplay analysisResult={values.analysisResult} />
                )}
              </div>

              {/* Target Column */}
              <div className="space-y-2" data-field="targetColumn">
                <Label htmlFor="targetColumn">Target Column *</Label>
                {values.analysisResult ? (
                  <Select
                    value={values.targetColumn}
                    onValueChange={(v) => setField("targetColumn", v)}
                  >
                    <SelectTrigger className="w-full">
                      <SelectValue placeholder="Select target column" />
                    </SelectTrigger>
                    <SelectContent>
                      {values.analysisResult.column_names.map((columnName) => (
                        <SelectItem key={columnName} value={columnName}>
                          {columnName}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                ) : (
                  <DraggableInput
                    id="targetColumn"
                    value={values.targetColumn}
                    onChange={(e) => setField("targetColumn", e.target.value)}
                    placeholder="Enter target column name"
                    className="w-full"
                  />
                )}
                <p className="text-xs text-muted-foreground">
                  Name of the column containing the target variable to predict
                </p>
              </div>

              {/* Ratio target: regression only, hidden otherwise */}
              {knownTaskType !== "classification" && (
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <Label htmlFor="targetTransformEnabled">
                    Train on a ratio of the target
                  </Label>
                  <Switch
                    id="targetTransformEnabled"
                    checked={!!values.targetTransform}
                    onCheckedChange={(checked: boolean) =>
                      setField(
                        "targetTransform",
                        checked
                          ? ({ type: "ratio", baselineColumn: "" } as TargetTransform)
                          : undefined
                      )
                    }
                  />
                </div>
                {values.targetTransform ? (
                  <>
                    <Label htmlFor="baselineColumn">Baseline Column *</Label>
                    {values.analysisResult ? (
                      <Select
                        value={values.targetTransform.baselineColumn}
                        onValueChange={(v) =>
                          setField("targetTransform", {
                            type: "ratio",
                            baselineColumn: v,
                          })
                        }
                      >
                        <SelectTrigger className="w-full">
                          <SelectValue placeholder="Select baseline column" />
                        </SelectTrigger>
                        <SelectContent>
                          {values.analysisResult.column_names
                            .filter((columnName) => columnName !== values.targetColumn)
                            .map((columnName) => (
                              <SelectItem key={columnName} value={columnName}>
                                {columnName}
                              </SelectItem>
                            ))}
                        </SelectContent>
                      </Select>
                    ) : (
                      <DraggableInput
                        id="baselineColumn"
                        value={values.targetTransform.baselineColumn}
                        onChange={(e) =>
                          setField("targetTransform", {
                            type: "ratio",
                            baselineColumn: e.target.value,
                          })
                        }
                        placeholder="Enter baseline column name"
                        className="w-full"
                      />
                    )}
                    <p className="text-xs text-muted-foreground">
                      The model is fit on {values.targetColumn || "target"} / baseline
                      instead of the raw target, then predictions are multiplied back
                      by baseline before computing metrics - so RMSE/MAE/R² stay in
                      real units. Pick a column that isn't already a feature (e.g. a
                      rolling mean); including it as a feature too can let the model
                      trivially learn to predict a ratio of ~1.
                    </p>
                  </>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    Useful for a target with strong trend/seasonality (e.g. daily revenue) - trains on the target's ratio to a baseline column (like a rolling mean) instead of its raw value.
                  </p>
                )}
              </div>
              )}

              {/* Feature Columns */}
              <div className="space-y-2" data-field="featureColumns">
                <Label>Feature Columns *</Label>
                {values.analysisResult ? (
                  /* Badge view when column names are available */
                  <div className="space-y-3">
                    <div className="flex flex-wrap gap-2 max-h-64 overflow-y-auto p-2 border rounded">
                      {values.analysisResult.column_names
                        .filter((columnName) => columnName !== values.targetColumn)
                        .map((columnName) => {
                          const isSelected =
                            values.featureColumns.includes(columnName);
                          return (
                            <Badge
                              key={columnName}
                              variant={isSelected ? "default" : "outline"}
                              className="cursor-pointer hover:opacity-80 transition-opacity"
                              onClick={() => handleFeatureColumnToggle(columnName)}
                            >
                              {columnName}
                            </Badge>
                          );
                        })}
                    </div>
                    <p className="text-xs text-muted-foreground">
                      {values.featureColumns.length} of{" "}
                      {values.analysisResult.column_names.filter(
                        (col) => col !== values.targetColumn
                      ).length}{" "}
                      columns selected. Click badges to toggle selection.
                    </p>
                  </div>
                ) : (
                  /* Text input when no column names available */
                  <div className="space-y-3">
                    <div className="flex items-center justify-between">
                      <span className="text-sm text-muted-foreground">Columns</span>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={addFeatureColumn}
                      >
                        <Plus className="h-4 w-4 mr-1" />
                        Add Feature
                      </Button>
                    </div>
                    <div className="space-y-2">
                      <RichInput
                        value={values.featureColumns.join(", ")}
                        onChange={(e) =>
                          handleCommaSeparatedInputChange(e.target.value)
                        }
                        placeholder="Enter column names separated by commas (e.g., col1, col2, col3)"
                        className="w-full"
                      />
                      {values.featureColumns.length > 0 && (
                        <>
                          <div className="flex flex-wrap gap-2 p-2 border rounded bg-muted">
                            {values.featureColumns.map((column, index) => (
                              <div key={index} className="flex items-center gap-1">
                                <Badge variant="default">{column}</Badge>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-5 w-5 p-0"
                                  onClick={() => removeFeatureColumn(index)}
                                >
                                  <X className="h-3 w-3" />
                                </Button>
                              </div>
                            ))}
                          </div>
                          <p className="text-xs text-muted-foreground">
                            {values.featureColumns.length} column
                            {values.featureColumns.length !== 1 ? "s" : ""} added
                          </p>
                        </>
                      )}
                      {values.featureColumns.length === 0 && (
                        <p className="text-sm text-muted-foreground italic">
                          No feature columns defined. Add columns to specify which
                          features to use for training.
                        </p>
                      )}
                    </div>
                  </div>
                )}
                <p className="text-xs text-muted-foreground">
                  Select the columns to use as features for training the model
                </p>
              </div>
            </div>
          </CollapsibleSection>

          {/* 2 Split and scoring */}
          <CollapsibleSection
            title="2 Split and scoring"
            summary={openSections.split ? undefined : sectionSummaries.split}
            open={openSections.split}
            onOpenChange={() => toggleSection("split")}
          >
            <div className="space-y-4">
              {/* Split Method */}
              <div className="space-y-2">
                <Label htmlFor="splitMethod">Split Method</Label>
                <Select value={values.splitMethod} onValueChange={handleSplitMethodChange}>
                  <SelectTrigger className="w-full">
                    <SelectValue placeholder="Select split method" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="random">Random</SelectItem>
                    <SelectItem value="time_based">Time-based</SelectItem>
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  Random shuffles rows before splitting. Time-based sorts by a date
                  column and reserves the most recent rows for validation — use this
                  for time-series data.
                </p>
              </div>

              {/* Date Column (time-based split only) */}
              {values.splitMethod === "time_based" && (
                <div className="space-y-2">
                  <Label htmlFor="dateColumn">Date Column *</Label>
                  {values.analysisResult ? (
                    <Select
                      value={values.dateColumn}
                      onValueChange={(v) => setField("dateColumn", v)}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue placeholder="Select date column" />
                      </SelectTrigger>
                      <SelectContent>
                        {values.analysisResult.column_names.map((columnName) => (
                          <SelectItem key={columnName} value={columnName}>
                            {columnName}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  ) : (
                    <DraggableInput
                      id="dateColumn"
                      value={values.dateColumn}
                      onChange={(e) => setField("dateColumn", e.target.value)}
                      placeholder="Enter date/timestamp column name"
                      className="w-full"
                    />
                  )}
                  <p className="text-xs text-muted-foreground">
                    Column used to sort rows chronologically before splitting
                  </p>
                </div>
              )}

              {/* Group column (time-based split only, GEN-165) */}
              {values.splitMethod === "time_based" && (
                <div className="space-y-2">
                  <Label htmlFor="groupColumn">Group Column</Label>
                  {values.analysisResult ? (
                    <Select
                      value={values.groupColumn || NO_GROUP_COLUMN}
                      onValueChange={(v) => setField("groupColumn", v === NO_GROUP_COLUMN ? "" : v)}
                    >
                      <SelectTrigger id="groupColumn" className="w-full">
                        <SelectValue placeholder="None" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NO_GROUP_COLUMN}>None</SelectItem>
                        {values.analysisResult.column_names.map((columnName) => (
                          <SelectItem key={columnName} value={columnName}>
                            {columnName}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  ) : (
                    <DraggableInput
                      id="groupColumn"
                      value={values.groupColumn}
                      onChange={(e) => setField("groupColumn", e.target.value)}
                      placeholder="Optional, e.g. location"
                      className="w-full"
                    />
                  )}
                  <p className="text-xs text-muted-foreground">
                    Optional. For data with several series (one row per location per
                    hour, say): the column naming each row's series, so the "same time
                    last week" baseline compares each row with its own series.
                  </p>
                </div>
              )}

              {/* Validation Size */}
              <div className="space-y-2" data-field="validationSplit">
                <Label>
                  Validation Split: {Math.round(values.validationSplit * 100)}%
                </Label>
                <Slider
                  value={[values.validationSplit]}
                  onValueChange={(value) => setField("validationSplit", value[0])}
                  max={0.5}
                  min={0.1}
                  step={0.05}
                  className="w-full"
                />
                <p className="text-xs text-muted-foreground">
                  {values.splitMethod === "time_based"
                    ? "Fraction of the most recent rows to reserve for validation (10% - 50%)"
                    : "Fraction of data to use for validation (10% - 50%)"}
                </p>
              </div>

              {/* Gap (time-based split only) */}
              {values.splitMethod === "time_based" && (
                <div className="space-y-2">
                  <Label htmlFor="splitGapDays">Gap (days)</Label>
                  <RichInput
                    id="splitGapDays"
                    type="number"
                    min="0"
                    step="any"
                    value={values.splitGapDays ?? ""}
                    placeholder="0"
                    onChange={(e) =>
                      setField(
                        "splitGapDays",
                        e.target.value === "" ? undefined : Number(e.target.value)
                      )
                    }
                    className="w-[160px]"
                  />
                  <p className="text-xs text-muted-foreground">
                    Training rows dated within this many days before the first
                    validation row are left out, so the model isn't scored on the
                    days right after the ones it learned from (0.25 = 6 hours).
                  </p>
                </div>
              )}

              {/* Random Seed (random split only) */}
              {values.splitMethod !== "time_based" && (
                <div className="space-y-2">
                  <Label htmlFor="randomSeed">Random Seed</Label>
                  <RichInput
                    id="randomSeed"
                    type="number"
                    min="0"
                    value={values.randomSeed ?? ""}
                    placeholder="42"
                    onChange={(e) =>
                      setField(
                        "randomSeed",
                        e.target.value === "" ? undefined : Number(e.target.value)
                      )
                    }
                    className="w-[160px]"
                  />
                  <p className="text-xs text-muted-foreground">
                    The same seed gives the same split on every run (default 42).
                  </p>
                </div>
              )}

                    <div className="space-y-2">
                      <Label htmlFor="scoring">
                        Metric to Optimise
                      </Label>
                      <Select
                        value={savedScoring || AUTO_SCORING}
                        onValueChange={(value) =>
                          updateOptimizationConfig({
                            scoring: value === AUTO_SCORING ? undefined : value,
                          })
                        }
                      >
                        <SelectTrigger id="scoring" className="w-full">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value={AUTO_SCORING}>
                            Auto (accuracy / R²)
                          </SelectItem>
                          {scoringGroupsFor(scoringTaskType).map((group) => (
                            <SelectGroup key={group.label}>
                              <SelectLabel>{group.label}</SelectLabel>
                              {group.options.map((option) => (
                                <SelectItem key={option.value} value={option.value}>
                                  {option.label}
                                </SelectItem>
                              ))}
                            </SelectGroup>
                          ))}
                          {savedScoringNotOffered && (
                            <SelectItem value={savedScoring as string}>
                              {scoringLabel(savedScoring as string) ?? savedScoring}
                              {scoringLabel(savedScoring as string) ? " (not for this task)" : ""}
                            </SelectItem>
                          )}
                        </SelectContent>
                      </Select>
                      <p className="text-xs text-muted-foreground">
                        {values.hyperparameterOptimization === "none"
                          ? "Used by Tuning to pick the best parameters. Tuning is off."
                          : "Tuning keeps the parameters that score best on this metric."}
                      </p>
                    </div>
            </div>
          </CollapsibleSection>

          {/* 3 Prepare */}
          <CollapsibleSection
            title="3 Prepare"
            summary={openSections.prepare ? undefined : sectionSummaries.prepare}
            open={openSections.prepare}
            onOpenChange={() => toggleSection("prepare")}
          >
            <div className="space-y-4">
              <p className="text-xs text-muted-foreground">
                Only steps learned from the training rows: they are fit on the
                training split only, after the split in section 2, so validation
                rows never leak into them. Removing columns or rows is done in
                Data Preprocessing.
              </p>

              {activeTrainingSteps.includes("outlier") && (
                <div className="space-y-2 border rounded-md p-3 relative">
                  <button
                    type="button"
                    onClick={() => handleRemoveTrainingStep("outlier")}
                    className="absolute top-2 right-2 text-muted-foreground hover:text-destructive"
                    aria-label="Remove outlier handling"
                  >
                    <X className="h-4 w-4" />
                  </button>
                  <OutlierHandler
                    config={{
                      enabled: true,
                      columns: values.outlierHandling,
                    }}
                    analysisResult={values.analysisResult}
                    onChange={(config: OutlierHandlingConfig) =>
                      setField("outlierHandling", config.columns)
                    }
                  />
                  <p className="text-xs text-muted-foreground">
                    Bounds are computed from the training split only, so
                    validation rows never influence which values get capped
                    or removed.
                  </p>
                </div>
              )}

              {activeTrainingSteps.includes("encoding") && (
                <div className="space-y-2 border rounded-md p-3 relative">
                  <button
                    type="button"
                    onClick={() => handleRemoveTrainingStep("encoding")}
                    className="absolute top-2 right-2 text-muted-foreground hover:text-destructive"
                    aria-label="Remove categorical encoding"
                  >
                    <X className="h-4 w-4" />
                  </button>
                  <CategoricalEncodingHandler
                    config={{
                      enabled: true,
                      columns: values.categoricalEncoding,
                    }}
                    analysisResult={values.analysisResult}
                    onChange={(config: CategoricalEncodingConfig) =>
                      setField("categoricalEncoding", config.columns)
                    }
                  />
                  <p className="text-xs text-muted-foreground">
                    One-Hot and Label mappings are fit on the training split
                    only, so validation-only categories never leak into
                    training.
                  </p>
                </div>
              )}

              <MovedToPreprocessing
                missingValueHandling={values.missingValueHandling}
                onStopUsing={(columnName) =>
                  setField(
                    "missingValueHandling",
                    values.missingValueHandling.map((item) =>
                      item.columnName === columnName ? { ...item, strategy: "no_action" } : item
                    )
                  )
                }
              />

              {activeTrainingSteps.includes("missingValues") && (
                <div className="space-y-2 border rounded-md p-3 relative">
                  <button
                    type="button"
                    onClick={() => handleRemoveTrainingStep("missingValues")}
                    className="absolute top-2 right-2 text-muted-foreground hover:text-destructive"
                    aria-label="Remove missing value handling"
                  >
                    <X className="h-4 w-4" />
                  </button>
                  <MissingValueHandler
                    config={{
                      enabled: true,
                      columns: values.missingValueHandling,
                    }}
                    analysisResult={values.analysisResult}
                    onChange={(config: MissingValueHandlingConfig) =>
                      setField("missingValueHandling", config.columns)
                    }
                    movedSettingsListed
                  />
                  <p className="text-xs text-muted-foreground">
                    Impute fill values (mean/median/mode) are computed from
                    the training split only, so validation rows never
                    influence what a missing value gets replaced with.
                  </p>
                </div>
              )}

              {activeTrainingSteps.includes("featureEngineering") && (
                <div className="space-y-2 border rounded-md p-3 relative">
                  <button
                    type="button"
                    onClick={() =>
                      handleRemoveTrainingStep("featureEngineering")
                    }
                    className="absolute top-2 right-2 text-muted-foreground hover:text-destructive"
                    aria-label="Remove feature engineering"
                  >
                    <X className="h-4 w-4" />
                  </button>
                  <FeatureEngineeringHandler
                    config={{
                      enabled: true,
                      features: values.featureEngineering,
                    }}
                    analysisResult={values.analysisResult}
                    targetColumn={values.targetColumn}
                    featureColumns={values.featureColumns}
                    onChange={(config: FeatureEngineeringConfig) =>
                      setField("featureEngineering", config.features)
                    }
                  />
                  <p className="text-xs text-muted-foreground">
                    Bin edges, polynomial features, quantiles, power-transform
                    parameters and PCA components are fit on the training split
                    only, so validation rows never influence a derived feature's
                    definition. Missing values are filled before these run. To
                    rescale numeric features, use Scaling Method.
                  </p>
                </div>
              )}

              {/* Add Training Step */}
              {activeTrainingSteps.length < trainingStepTypes.length && (
                <div className="flex items-center justify-center py-2">
                  <div className="relative inline-block">
                    <Select
                      value=""
                      onValueChange={(value) => {
                        if (value) {
                          handleAddTrainingStep(value as TrainingStepType);
                        }
                      }}
                    >
                      <SelectTrigger className="h-9 p-2 border rounded-md">
                        <div className="flex items-center gap-2 pr-2">ADD</div>
                      </SelectTrigger>
                      <SelectContent className="z-[1002]" position="popper">
                        {trainingStepTypes
                          .filter((type) => !activeTrainingSteps.includes(type))
                          .map((type) => (
                            <SelectItem key={type} value={type}>
                              {trainingStepDisplayName[type]}
                            </SelectItem>
                          ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              )}
            </div>
          </CollapsibleSection>

          {/* 4 Model */}
          <CollapsibleSection
            title="4 Model"
            summary={openSections.model ? undefined : sectionSummaries.model}
            open={openSections.model}
            onOpenChange={() => toggleSection("model")}
          >
            <div className="space-y-4">
              {/* Model Type */}
              <div className="space-y-2" data-field="modelType">
                <Label htmlFor="modelType">Model Type *</Label>
                <Select value={values.modelType} onValueChange={handleModelTypeChange}>
                  <SelectTrigger className="w-full">
                    <SelectValue placeholder="Select model type" />
                  </SelectTrigger>
                  <SelectContent>
                    {modelOptions.map(({ value, label }) => (
                      <SelectItem key={value} value={value}>
                        {label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  Select the machine learning algorithm to use
                </p>
              </div>

              {/* Feature Scaling */}
              <div className="space-y-2">
                <Label htmlFor="scalingMethod">Feature Scaling</Label>
                <Select value={values.scalingMethod} onValueChange={handleScalingMethodChange}>
                  <SelectTrigger className="w-full">
                    <SelectValue placeholder="Select feature scaling" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">None</SelectItem>
                    <SelectItem value="standard">Standardized (Z-score)</SelectItem>
                    <SelectItem value="minmax">Min-Max</SelectItem>
                    <SelectItem value="maxabs">Abs-Max</SelectItem>
                    <SelectItem value="robust">Robust</SelectItem>
                    <SelectItem value="auto">Auto (Recommended)</SelectItem>
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  Auto selects a scaling method based on the model type and dataset
                  (e.g. Robust for outlier-heavy data, None for tree-based models)
                </p>
              </div>

              {objectiveField && (
                <ChoiceFieldInput
                  field={objectiveField}
                  parameters={values.modelParameters}
                  onChange={(next) => setField("modelParameters", next)}
                  hint="What the model minimises while it trains."
                />
              )}

              {classWeightField && (
                <ChoiceFieldInput
                  field={classWeightField}
                  parameters={values.modelParameters}
                  onChange={(next) => setField("modelParameters", next)}
                  hint="Balanced gives rare classes as much weight as common ones."
                />
              )}

              <ModelParametersForm
                space={searchPlan?.parameters ?? {}}
                parameters={values.modelParameters}
                // Only fields shown above are left out of the form; a saved
                // objective or class weight stays visible while hidden there.
                dedicated={
                  new Set(
                    [objectiveField?.param, classWeightField?.param].filter(
                      (param): param is string => !!param
                    )
                  )
                }
                onChange={(next) => setField("modelParameters", next)}
                tuning={values.hyperparameterOptimization !== "none"}
              />
            </div>
          </CollapsibleSection>

          {/* 5 Tuning */}
          <CollapsibleSection
            title="5 Tuning"
            summary={openSections.tuning ? undefined : sectionSummaries.tuning}
            open={openSections.tuning}
            onOpenChange={() => toggleSection("tuning")}
          >
            <div className="space-y-2">
              <div className="space-y-2">
                <Label htmlFor="hyperparameterOptimization">Search Method</Label>
                <Select
                  value={values.hyperparameterOptimization}
                  onValueChange={handleHyperparameterOptimizationChange}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue placeholder="Select optimization method" />
                  </SelectTrigger>
                  <SelectContent>
                    {HYPERPARAMETER_OPTIMIZATION_METHODS.map(({ value, label }) => (
                      <SelectItem key={value} value={value}>
                        {label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  {
                    HYPERPARAMETER_OPTIMIZATION_METHODS.find(
                      (m) => m.value === values.hyperparameterOptimization
                    )?.description
                  }{" "}
                  Any parameter set under Model is fixed and excluded from the search.
                </p>

                {values.hyperparameterOptimization !== "none" && (
                  <div className="grid grid-cols-2 gap-3 pt-2">
                    <div className="space-y-1">
                      <Label htmlFor="cvFolds" className="text-xs">
                        CV Folds
                      </Label>
                      <RichInput
                        id="cvFolds"
                        type="number"
                        min={OPTIMIZATION_LIMITS.cvFolds.min}
                        max={OPTIMIZATION_LIMITS.cvFolds.max}
                        value={values.optimizationConfig.cvFolds ?? 3}
                        onChange={(e) =>
                          updateOptimizationConfig({
                            cvFolds: e.target.value ? Number(e.target.value) : undefined,
                          })
                        }
                        aria-invalid={!!optimizationErrors.cvFolds}
                        aria-describedby={optimizationErrors.cvFolds ? "cvFolds-error" : undefined}
                        className="w-full"
                      />
                      {optimizationErrors.cvFolds && (
                        <p id="cvFolds-error" className="text-xs text-destructive">{optimizationErrors.cvFolds}</p>
                      )}
                    </div>

                    {values.hyperparameterOptimization === "random_search" && (
                      <div className="space-y-1">
                        <Label htmlFor="nIter" className="text-xs">
                          Iterations
                        </Label>
                        <RichInput
                          id="nIter"
                          type="number"
                          min={OPTIMIZATION_LIMITS.nIter.min}
                          max={OPTIMIZATION_LIMITS.nIter.max}
                          value={values.optimizationConfig.nIter ?? 20}
                          onChange={(e) =>
                            updateOptimizationConfig({ nIter: Number(e.target.value) })
                          }
                          aria-invalid={!!optimizationErrors.nIter}
                          aria-describedby={optimizationErrors.nIter ? "nIter-error" : undefined}
                          className="w-full"
                        />
                        {optimizationErrors.nIter && (
                          <p id="nIter-error" className="text-xs text-destructive">{optimizationErrors.nIter}</p>
                        )}
                      </div>
                    )}

                    {values.hyperparameterOptimization === "random_search" && (
                      <div className="space-y-1">
                        <Label htmlFor="randomPoints" className="text-xs">
                          Values / Parameter
                        </Label>
                        <RichInput
                          id="randomPoints"
                          type="number"
                          min={OPTIMIZATION_LIMITS.randomPoints.min}
                          max={OPTIMIZATION_LIMITS.randomPoints.max}
                          value={values.optimizationConfig.randomPoints ?? 8}
                          onChange={(e) =>
                            updateOptimizationConfig({
                              randomPoints: e.target.value ? Number(e.target.value) : undefined,
                            })
                          }
                          aria-invalid={!!optimizationErrors.randomPoints}
                          aria-describedby={optimizationErrors.randomPoints ? "randomPoints-error" : undefined}
                          className="w-full"
                        />
                        {optimizationErrors.randomPoints && (
                          <p id="randomPoints-error" className="text-xs text-destructive">{optimizationErrors.randomPoints}</p>
                        )}
                      </div>
                    )}

                    {values.hyperparameterOptimization === "grid_search" && (
                      <div className="space-y-1">
                        <Label htmlFor="gridPoints" className="text-xs">
                          Values / Parameter
                        </Label>
                        <RichInput
                          id="gridPoints"
                          type="number"
                          min={OPTIMIZATION_LIMITS.gridPoints.min}
                          max={OPTIMIZATION_LIMITS.gridPoints.max}
                          value={values.optimizationConfig.gridPoints ?? 3}
                          onChange={(e) =>
                            updateOptimizationConfig({
                              gridPoints: e.target.value ? Number(e.target.value) : undefined,
                            })
                          }
                          aria-invalid={!!optimizationErrors.gridPoints}
                          aria-describedby={optimizationErrors.gridPoints ? "gridPoints-error" : undefined}
                          className="w-full"
                        />
                        {optimizationErrors.gridPoints && (
                          <p id="gridPoints-error" className="text-xs text-destructive">{optimizationErrors.gridPoints}</p>
                        )}
                      </div>
                    )}

                    {values.hyperparameterOptimization === "bayesian_optimization" && (
                      <>
                        <div className="space-y-1">
                          <Label htmlFor="nTrials" className="text-xs">
                            Trials
                          </Label>
                          <RichInput
                            id="nTrials"
                            type="number"
                            min={OPTIMIZATION_LIMITS.nTrials.min}
                            max={OPTIMIZATION_LIMITS.nTrials.max}
                            value={values.optimizationConfig.nTrials ?? 30}
                            onChange={(e) =>
                              updateOptimizationConfig({ nTrials: Number(e.target.value) })
                            }
                            aria-invalid={!!optimizationErrors.nTrials}
                            aria-describedby={optimizationErrors.nTrials ? "nTrials-error" : undefined}
                            className="w-full"
                          />
                          {optimizationErrors.nTrials && (
                            <p id="nTrials-error" className="text-xs text-destructive">{optimizationErrors.nTrials}</p>
                          )}
                        </div>
                        <div className="space-y-1">
                          <Label htmlFor="timeoutSeconds" className="text-xs">
                            Time Limit (seconds)
                          </Label>
                          <RichInput
                            id="timeoutSeconds"
                            type="number"
                            min="1"
                            value={values.optimizationConfig.timeoutSeconds ?? ""}
                            placeholder="none"
                            onChange={(e) =>
                              updateOptimizationConfig({
                                timeoutSeconds: e.target.value ? Number(e.target.value) : undefined,
                              })
                            }
                            className="w-full"
                          />
                        </div>
                      </>
                    )}
                  </div>
                )}

                {searchSizeText && (
                  <p
                    className={
                      searchTooLarge
                        ? "text-xs text-destructive"
                        : "text-xs text-muted-foreground"
                    }
                    data-testid="train-model-search-size"
                  >
                    {searchSizeText}
                  </p>
                )}
              </div>
            </div>
          </CollapsibleSection>

          {/* 6 Data checks */}
          <CollapsibleSection
            title="6 Data checks"
            summary={openSections.checks ? undefined : sectionSummaries.checks}
            open={openSections.checks}
            onOpenChange={() => toggleSection("checks")}
          >
            <DataChecksFields
              value={values.dataChecks}
              onChange={(next) => setField("dataChecks", next)}
              columns={values.analysisResult?.column_names}
              splitDateColumn={values.splitMethod === "time_based" ? values.dateColumn : undefined}
            />
          </CollapsibleSection>
        </div>
      </NodeConfigPanel>
    </>
  );
};
