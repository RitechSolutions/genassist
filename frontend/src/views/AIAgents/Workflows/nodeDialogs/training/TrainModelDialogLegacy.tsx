import React, { useState, useEffect } from "react";
import {
  TrainModelNodeData,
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
import { analyzeCSV } from "@/services/mlModels";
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

type TrainModelDialogProps = BaseNodeDialogProps<
  TrainModelNodeData,
  TrainModelNodeData
>;

/** The Train Model dialog before 3.15, shown while workflow.mlRedesign is off. */
export const TrainModelDialogLegacy: React.FC<TrainModelDialogProps> = (props) => {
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
      analysisResult: data.analysisResult || null,
      // A node with a date column and no split method trains on a time split.
      splitMethod: data.splitMethod || (data.dateColumn ? "time_based" : "random"),
      dateColumn: data.dateColumn || "",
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
    }),
    (v) => ({
      name: v.name,
      fileUrl: v.fileUrl,
      analysisResult: v.analysisResult || undefined,
      modelType: v.modelType,
      targetColumn: v.targetColumn,
      featureColumns: v.featureColumns,
      modelParameters: v.modelParameters,
      validationSplit: v.validationSplit,
      // A split method the node never stored and that is only the implied
      // default (time-based with a date column) isn't written back, so
      // opening such a node doesn't count as a change.
      splitMethod:
        !data.splitMethod && v.splitMethod === (data.dateColumn ? "time_based" : "random")
          ? data.splitMethod
          : v.splitMethod,
      dateColumn: v.splitMethod === "time_based" ? v.dateColumn : undefined,
      hyperparameterOptimization: v.hyperparameterOptimization,
      optimizationConfig:
        v.hyperparameterOptimization === "none" ? undefined : v.optimizationConfig,
      scalingMethod: v.scalingMethod,
      taskType: v.taskType,
      outlierHandling: v.outlierHandling,
      categoricalEncoding: v.categoricalEncoding,
      missingValueHandling: v.missingValueHandling,
      featureEngineering: v.featureEngineering,
      targetTransform: v.targetTransform,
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

  const [openSections, setOpenSections] = useState({
    data: true,
    model: true,
    training: true,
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

  const handleSave = () => {
    if (hasOptimizationErrors) return;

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
    setField("taskType", value as TrainModelNodeData["taskType"]);
  };

  const isTaskTypeLocked = onlyTaskType !== undefined;
  const modelTypeLabel =
    ML_MODEL_TYPES.find((option) => option.value === values.modelType)?.label ?? values.modelType;

  const handleSplitMethodChange = (value: string) => {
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

  return (
    <>
      <NodeConfigPanel
        isOpen={isOpen}
        onClose={onClose}
        footer={
          <>
            {hasOptimizationErrors && (
              <p role="alert" className="mr-auto text-xs text-destructive">
                Fix the Hyperparameter Optimization settings under Model Configuration to save.
              </p>
            )}
            <Button variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button onClick={handleSave} disabled={hasOptimizationErrors}>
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

          {/* Data Source */}
          <CollapsibleSection
            title="Data Source"
            open={openSections.data}
            onOpenChange={() => toggleSection("data")}
          >
            <div className="space-y-4">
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

              {/* Target Transform (ratio) */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <Label htmlFor="targetTransformEnabled">
                    Train on a ratio of the target
                  </Label>
                  <Switch
                    id="targetTransformEnabled"
                    checked={!!values.targetTransform}
                    disabled={values.taskType === "classification"}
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
                    {values.taskType === "classification"
                      ? "Not available for classification tasks."
                      : "Useful for a target with strong trend/seasonality (e.g. daily revenue) - trains on the target's ratio to a baseline column (like a rolling mean) instead of its raw value."}
                  </p>
                )}
              </div>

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

          {/* Model Configuration */}
          <CollapsibleSection
            title="Model Configuration"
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
                    {ML_MODEL_TYPES.map(({ value, label }) => (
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
                    : "Auto-detect infers the task from the target column. Override it if the heuristic picks the wrong type for your dataset."}
                </p>
              </div>

              {/* Hyperparameter Optimization */}
              <div className="space-y-2">
                <Label htmlFor="hyperparameterOptimization">Hyperparameter Optimization</Label>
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
                  Any parameter set in Model Parameters is fixed and excluded from the search.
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
                    <div className="space-y-1">
                      <Label htmlFor="scoring" className="text-xs">
                        Scoring Metric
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

                    {values.hyperparameterOptimization === "grid_search" && (
                      <div className="space-y-1">
                        <Label htmlFor="gridPoints" className="text-xs">
                          Grid Points / Parameter
                        </Label>
                        <RichInput
                          id="gridPoints"
                          type="number"
                          min="2"
                          max="6"
                          value={values.optimizationConfig.gridPoints ?? 3}
                          onChange={(e) =>
                            updateOptimizationConfig({ gridPoints: Number(e.target.value) })
                          }
                          className="w-full"
                        />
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
                            Timeout (seconds)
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
            </div>
          </CollapsibleSection>

          {/* Training Configuration */}
          <CollapsibleSection
            title="Training Configuration"
            open={openSections.training}
            onOpenChange={() => toggleSection("training")}
          >
            <div className="space-y-4">
              <p className="text-xs text-muted-foreground">
                All steps below are fit on the training split only, after the
                validation split further down is made, so validation rows
                never leak into how these are computed.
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

              {/* Validation Split */}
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
            </div>
          </CollapsibleSection>
        </div>
      </NodeConfigPanel>
    </>
  );
};
