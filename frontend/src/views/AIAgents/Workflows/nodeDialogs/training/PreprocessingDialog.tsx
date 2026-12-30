import React, { useState, useEffect, useRef } from "react";
import { Textarea } from "@/components/ui/textarea";
import { PreprocessingNodeData } from "../../types/nodes";
import { Button } from "@/components/button";
import { RichInput } from "@/components/richInput";
import { Label } from "@/components/label";
import { useToast } from "@/components/use-toast";
import {
  Save,
  Sparkles,
  Code,
  Settings,
  Search,
  X,
  GripVertical,
  Play,
} from "lucide-react";
import { toast as hotToast } from "react-hot-toast";
import "ace-builds/src-noconflict/mode-python";
import "ace-builds/src-noconflict/theme-twilight";
import { generatePythonTemplate } from "@/services/workflows";
import { DraggableAceEditor } from "../../components/custom/DraggableAceEditor";
import { DraggableInput } from "../../components/custom/DraggableInput";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from "@/components/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/tabs";
import { NodeConfigPanel } from "../../components/NodeConfigPanel";
import { BaseNodeDialogProps } from "../base";
import {
  PreprocessingConfig,
  PreprocessingStep,
  PreprocessingStepType,
  PredictionLabel,
  generatePythonCodeFromConfig,
  BASE_PYTHON_TEMPLATE,
  createPreprocessingStep,
  getStepTypeDisplayName,
  StepConfig,
  ColumnFilterStepConfig,
  RemoveDuplicatesStepConfig,
  DropColumnOrRowStepConfig,
  DropHighNullColumnsStepConfig,
  ChangeDtypeStepConfig,
  getMovedStepNotice,
  isMovedStepType,
  getPredictionLabel,
  mayRemoveRows,
  PREDICTION_LABEL_NAMES,
  withoutMissingMovedSteps,
  withPredictionLabelMarkers,
  withPredictionLabels,
} from "./preprocessingConfig";
import {
  cloneConfig,
  generatedSectionMatchesConfig,
  hasUnsavedHandEdits,
  keepsOlderNodeCode,
  loadPreprocessingConfig,
  type ConfigSource,
} from "./preprocessingConfigState";
import { ColumnFilter } from "./components/ColumnFilter";
import { RemoveDuplicatesStep } from "./components/RemoveDuplicatesStep";
import { DropColumnOrRowStep } from "./components/DropColumnOrRowStep";
import { StepReportMessages } from "./components/StepReportMessages";
import { DropHighNullColumnsStep } from "./components/DropHighNullColumnsStep";
import { ChangeDtypeStep } from "./components/ChangeDtypeStep";
import { CSVAnalysisDisplay } from "./components/CSVAnalysisDisplay";
import { analyzeCSV, CSVAnalysisResult, PreprocessingStepReport } from "@/services/mlModels";
import { useTrainingInputFile } from "../../hooks/useTrainingInputFile";
import type { ResolvedInputFile } from "../../utils/trainingInputFile";
import { Switch } from "@/components/switch";

type ResolvedFile = Extract<ResolvedInputFile, { ok: true }>;

type PreprocessingDialogProps = BaseNodeDialogProps<
  PreprocessingNodeData,
  PreprocessingNodeData
>;


/**
 * The steps from the first up to `stepId`, as text, without the columns
 * High-Null steps remembered - to tell whether a run's result still belongs
 * to the steps as they are now.
 */
function stepsUpTo(config: PreprocessingConfig, stepId: string): string {
  const end = config.steps.findIndex((step) => step.id === stepId);
  const steps = end === -1 ? config.steps : config.steps.slice(0, end + 1);
  return JSON.stringify(
    steps.map((step) =>
      step.type === "drop_high_null_columns"
        ? { ...step, config: { ...step.config, expectedColumns: undefined } }
        : step
    )
  );
}

function predictionLabelHint(step: PreprocessingStep, label: PredictionLabel): string {
  if (!step.enabled) return "Switched off, so it doesn't run. The label applies when it is on.";
  if (label === "training_only") {
    return "Prepares training data only. Don't use it on data you predict on.";
  }
  const exception = mayRemoveRows(step.type) ? ", except any rows it removes" : "";
  // Older nodes' fills, caps and encodings compute from the data they run on.
  const trainingValues = isMovedStepType(step.type)
    ? " Use the values worked out from the training data, such as its median or categories."
    : "";
  return `The data you predict on needs this step too${exception}. Repeating it at prediction isn't on yet, so do it yourself for now.${trainingValues}`;
}

const PredictionLabelBadge: React.FC<{ step: PreprocessingStep; pythonCode: string }> = ({
  step,
  pythonCode,
}) => {
  const label = getPredictionLabel(step, pythonCode);
  return (
    <span
      className="rounded border px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-muted-foreground"
      title={predictionLabelHint(step, label)}
    >
      {PREDICTION_LABEL_NAMES[label]}
    </span>
  );
};

export const PreprocessingDialog: React.FC<PreprocessingDialogProps> = (
  props
) => {
  const { isOpen, onClose, data, onUpdate, nodeId } = props;
  // The file Analyze and the step previews read: the source's current
  // settings or its latest run, never an unfilled {{source.data_path}}.
  const resolveInputFile = useTrainingInputFile(nodeId);

  const [name, setName] = useState(data.name || "Data Preprocessing");
  const [pythonCode, setPythonCode] = useState(data.pythonCode || "");
  const [fileUrl, setFileUrl] = useState(data.fileUrl || "");
  const [loading, setLoading] = useState(false);
  const [isPromptDialogOpen, setIsPromptDialogOpen] = useState(false);
  const [templatePrompt, setTemplatePrompt] = useState("");
  const [mode, setMode] = useState<"configure" | "code">("configure");
  const [config, setConfig] = useState<PreprocessingConfig>({ steps: [] });
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [analysisResults, setAnalysisResults] = useState<
    Record<string, CSVAnalysisResult>
  >({});
  const [runningStepId, setRunningStepId] = useState<string | null>(null);
  // The resolved file the current analysis results were made from
  const [analyzedFileUrl, setAnalyzedFileUrl] = useState("");
  // The generated function in the code was edited by hand, so regenerating it
  // from the steps would overwrite those edits - see generatedSectionMatchesConfig.
  const [hasHandEdits, setHasHandEdits] = useState(false);
  const [isDiscardEditsDialogOpen, setIsDiscardEditsDialogOpen] = useState(false);
  const isInitializingRef = useRef(true);
  // The steps the current code was generated from (or loaded with). When the
  // steps differ from this, the code is regenerated - see syncCodeToConfig.
  const syncedConfigRef = useRef<PreprocessingConfig | null>(null);
  // The steps as loaded when the dialog opened
  const loadedConfigRef = useRef<PreprocessingConfig | null>(null);
  // Where those steps came from - see keepsOlderNodeCode
  const loadedSourceRef = useRef<ConfigSource>("empty");
  // Bumped when the dialog opens or closes and on Analyze. An analysis
  // response that started before the latest bump is dropped, so a slow,
  // older request can't overwrite newer results or a reopened dialog.
  const analysisGenerationRef = useRef(0);
  const pythonCodeRef = useRef<string>("");
  // The code as loaded or last generated from the steps - edits to the
  // generated function are measured against this (see hasUnsavedHandEdits).
  const baselineCodeRef = useRef<string>("");
  const { toast } = useToast();

  // The steps (config) are the source of truth - switching back to Configure
  // keeps them as they are instead of re-reading them from the code. If the
  // generated function was edited by hand in Code mode, ask before the steps
  // regenerate (and so overwrite) it.
  const handleModeChange = (newMode: "configure" | "code") => {
    if (
      newMode === "configure" &&
      (hasHandEdits || hasUnsavedHandEdits(pythonCode, config, baselineCodeRef.current))
    ) {
      setIsDiscardEditsDialogOpen(true);
      return;
    }
    // A moved step's code deleted in Code mode means the step is gone too.
    if (newMode === "configure") setConfig((prev) => withoutMissingMovedSteps(prev, pythonCode));
    setMode(newMode);
  };

  // Moved steps have no settings to regenerate their code from, so their
  // code comes from the code before the hand edits, not the edited text.
  const discardHandEditsAndConfigure = () => {
    const beforeEdits = baselineCodeRef.current || BASE_PYTHON_TEMPLATE;
    const pruned = withoutMissingMovedSteps(config, beforeEdits);
    setConfig(pruned);
    syncCodeToConfig(pruned, beforeEdits);
    setHasHandEdits(false);
    setIsDiscardEditsDialogOpen(false);
    setMode("configure");
  };

  // Update ref when pythonCode changes
  useEffect(() => {
    pythonCodeRef.current = pythonCode;
  }, [pythonCode]);

  // Regenerate the code from the steps. Returns the new code.
  // movedStepSource: where moved steps' code is copied from, when not from
  // the current code - see generatePythonCodeFromConfig.
  const syncCodeToConfig = (
    stepsConfig: PreprocessingConfig,
    movedStepSource?: string
  ): string => {
    const existingCode = pythonCodeRef.current || BASE_PYTHON_TEMPLATE;
    const generatedCode = generatePythonCodeFromConfig(stepsConfig, existingCode, movedStepSource);
    setPythonCode(generatedCode);
    pythonCodeRef.current = generatedCode;
    baselineCodeRef.current = generatedCode;
    syncedConfigRef.current = stepsConfig;
    return generatedCode;
  };

  // Regenerate the code every time the steps change in Configure mode. Every
  // change is applied: an earlier version skipped changes made within 100 ms
  // of the previous one, so quick edits were stored in the steps but not in
  // the code, and the node then reopened in Code mode as "edited by hand"
  // (DP-11). Comparing against the steps the code was last generated from,
  // instead of a timer, also skips the steps loaded on open.
  useEffect(() => {
    if (isOpen && mode === "configure" && config !== syncedConfigRef.current) {
      syncCodeToConfig(config);
    }
  }, [config, mode, isOpen]);

  useEffect(() => {
    analysisGenerationRef.current += 1;
    if (isOpen) {
      isInitializingRef.current = true;
      setIsAnalyzing(false);
      setRunningStepId(null);
      setName(data.name || "Data Preprocessing");
      const initialPythonCode = data.pythonCode || BASE_PYTHON_TEMPLATE;
      setPythonCode(initialPythonCode);
      pythonCodeRef.current = initialPythonCode;
      const newFileUrl = data.fileUrl || "";
      setFileUrl(newFileUrl);

      // Initialize analysis results - restore from persisted data, unless
      // they were made from a different file than the one this node now
      // reads (e.g. the CSV in the upstream Train Data Source was swapped).
      // Then drop them and re-analyze the current file.
      const currentFile = newFileUrl ? resolveInputFile(newFileUrl) : undefined;
      const currentFileUrl = currentFile?.ok ? currentFile.fileUrl : "";
      const savedResults =
        data.stepAnalysisResults ??
        (data.analysisResult ? { initial: data.analysisResult } : {});
      const hasSavedResults = Object.keys(savedResults).length > 0;
      const hasResolvedFile = !!currentFileUrl;
      // Nodes saved before analyzedFileUrl existed have no record of which
      // file their results came from, so there's nothing to compare against -
      // keep their results rather than treating every open as a dataset change.
      const datasetChanged =
        hasSavedResults &&
        hasResolvedFile &&
        !!data.analyzedFileUrl &&
        currentFileUrl !== data.analyzedFileUrl;

      if (datasetChanged) {
        setAnalysisResults({});
        setAnalyzedFileUrl("");
        void analyzeChangedDataset(currentFile as ResolvedFile);
      } else if (hasSavedResults && !data.analyzedFileUrl && hasResolvedFile) {
        // Legacy node: assume the results match the current file and record it,
        // so the next save starts tracking dataset swaps.
        setAnalysisResults(savedResults);
        setAnalyzedFileUrl(currentFileUrl);
      } else {
        setAnalysisResults(savedResults);
        setAnalyzedFileUrl(data.analyzedFileUrl || "");
      }

      // Stored steps if the node has them; older nodes are read from their
      // code once and store their steps on the next save.
      const loaded = loadPreprocessingConfig(data);
      // The loaded code belongs to these steps - don't regenerate on open
      syncedConfigRef.current = loaded.config;
      loadedConfigRef.current = loaded.config;
      loadedSourceRef.current = loaded.source;
      setConfig(loaded.config);
      // Code whose generated function was edited by hand opens in Code mode,
      // so nothing regenerates over those edits without asking.
      // Only checked for stored steps: an older node's steps were just read
      // from this very code, so it has nothing hand-edited to protect.
      const handEdited =
        loaded.source === "stored" &&
        !generatedSectionMatchesConfig(initialPythonCode, loaded.config);
      baselineCodeRef.current = initialPythonCode;
      setHasHandEdits(handEdited);
      setMode(handEdited ? "code" : "configure");

      setTimeout(() => {
        isInitializingRef.current = false;
      }, 100);
    } else {
      isInitializingRef.current = true;
    }
    // Only (re)initialize when the dialog opens or the node data changes -
    // the resolver/analyzer helpers are recreated every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, data]);

  useEffect(() => {
    if (!isInitializingRef.current && fileUrl) {
      // Clear all analysis results when file URL changes
      setAnalysisResults({});
    }
  }, [fileUrl]);

  // Analyze the node's input file from scratch (used when the dialog opens
  // and the saved analysis belongs to a different file).
  const analyzeChangedDataset = async ({ fileUrl: resolvedFileUrl, file }: ResolvedFile) => {
    const generation = analysisGenerationRef.current;
    try {
      setIsAnalyzing(true);
      const result = await analyzeCSV(resolvedFileUrl, undefined, file);
      if (generation !== analysisGenerationRef.current) return;
      setAnalysisResults({ initial: result });
      setAnalyzedFileUrl(resolvedFileUrl);
      toast({
        title: "Dataset changed",
        description: `Re-analyzed the current file: ${result.column_count} columns and ${result.row_count} rows. Run each step again to refresh its results.`,
      });
    } catch (err) {
      console.error(err);
      if (generation !== analysisGenerationRef.current) return;
      toast({
        title: "Dataset changed",
        description: "The input file changed. Click Analyze to load the new dataset.",
        variant: "destructive",
      });
    } finally {
      if (generation === analysisGenerationRef.current) setIsAnalyzing(false);
    }
  };

  // The one save path - used by Save Changes and by Save in the panel's
  // "You have unsaved changes!" prompt (Esc / close), so the steps are never
  // left out of a save (DP-12).
  const handleSave = () => {
    if (isAnalyzing) {
      // Saving mid-analysis would store results that are about to change
      toast({
        title: "Analysis in progress",
        description: "Wait for the analysis to finish, then save.",
        variant: "destructive",
      });
      return;
    }
    // In Configure mode the steps own the generated function, so the code is
    // regenerated from them here and always matches the stored steps (DP-11).
    // This also covers an older node whose code came from an earlier version
    // of the generator: storing its steps next to that code would otherwise
    // make it reopen in Code mode as "edited by hand". In Code mode the code
    // is saved as written; edits to the generated function are detected on
    // the next open. An older node whose steps weren't changed keeps its code
    // (and stores no steps), so hand-written lines in it aren't dropped.
    const keepCode =
      mode === "configure" &&
      keepsOlderNodeCode(
        loadedSourceRef.current,
        config === loadedConfigRef.current,
        pythonCode,
        config
      );
    // Only the label comments are added or corrected in code that is kept.
    const codeToSave = withPredictionLabelMarkers(
      mode === "configure" && !keepCode ? syncCodeToConfig(config) : pythonCode
    );
    if (!codeToSave.trim()) {
      toast({
        title: "Validation Error",
        description: "Please provide Python preprocessing code",
        variant: "destructive",
      });
      return;
    }

    // Save all analysis results (initial + all step results)
    // Also keep analysisResult for backward compatibility (initial result)
    onUpdate({
      ...data,
      name,
      pythonCode: codeToSave,
      fileUrl,
      // The steps, stored as data (DP-7) - the dialog loads these instead of
      // re-reading them from pythonCode. pythonCode is still what runs.
      preprocessingConfig: keepCode
        ? data.preprocessingConfig
        : { ...withPredictionLabels(cloneConfig(config), codeToSave), movedStepsKept: true },
      analysisResult: analysisResults.initial || undefined, // For backward compatibility
      stepAnalysisResults:
        Object.keys(analysisResults).length > 0 ? analysisResults : undefined,
      analyzedFileUrl: analyzedFileUrl || undefined,
    });
    onClose();
  };

  const handleGenerateTemplate = async (prompt?: string) => {
    try {
      setLoading(true);
      const result = await generatePythonTemplate({}, prompt);
      if (result && typeof result === "object" && "template" in result) {
        setPythonCode(result.template as string);
        hotToast.success("Template generated successfully.");
      }
    } catch (err) {
      hotToast.error("Failed to generate template.");
    } finally {
      setLoading(false);
    }
  };

  const handleAnalyzeCSV = async () => {
    if (!fileUrl.trim()) {
      toast({
        title: "Validation Error",
        description: "Please provide a file URL to analyze",
        variant: "destructive",
      });
      return;
    }

    const input = resolveInputFile(fileUrl);
    if (input.ok === false) {
      toast({ title: "Can't analyze yet", description: input.message, variant: "destructive" });
      return;
    }

    // Analyze replaces all results, so anything still in flight is outdated.
    const generation = ++analysisGenerationRef.current;
    setRunningStepId(null);
    try {
      setIsAnalyzing(true);

      const resolvedFileUrl = input.fileUrl;
      const result = await analyzeCSV(resolvedFileUrl, undefined, input.file);
      if (generation !== analysisGenerationRef.current) return;
      // Store initial analysis result
      setAnalysisResults({ initial: result });
      setAnalyzedFileUrl(resolvedFileUrl);

      toast({
        title: "Analysis Complete",
        description: `Found ${result.column_count} columns and ${result.row_count} rows`,
      });
    } catch (err) {
      console.error(err);
      if (generation !== analysisGenerationRef.current) return;
      toast({
        title: "Analysis Failed",
        description:
          err instanceof Error ? err.message : "Failed to analyze CSV file",
        variant: "destructive",
      });
    } finally {
      if (generation === analysisGenerationRef.current) setIsAnalyzing(false);
    }
  };

  // Generate code up to a specific step (inclusive)
  const generateCodeUpToStep = (stepId: string): string => {
    const stepIndex = config.steps.findIndex((step) => step.id === stepId);
    if (stepIndex === -1) {
      return pythonCodeRef.current || BASE_PYTHON_TEMPLATE;
    }

    // Create a config with only steps up to and including this step
    const partialConfig: PreprocessingConfig = {
      steps: config.steps.slice(0, stepIndex + 1),
    };

    const existingCode = pythonCodeRef.current || BASE_PYTHON_TEMPLATE;
    return generatePythonCodeFromConfig(partialConfig, existingCode);
  };

  // Run a specific step
  const handleRunStep = async (stepId: string) => {
    if (!fileUrl.trim()) {
      toast({
        title: "Validation Error",
        description: "Please provide a file URL to analyze",
        variant: "destructive",
      });
      return;
    }

    const input = resolveInputFile(fileUrl);
    if (input.ok === false) {
      toast({ title: "Can't run the step yet", description: input.message, variant: "destructive" });
      return;
    }

    const generation = analysisGenerationRef.current;
    try {
      setRunningStepId(stepId);

      // Generate code up to this step
      const stepCode = generateCodeUpToStep(stepId);
      const stepsRun = stepsUpTo(config, stepId);

      const resolvedFileUrl = input.fileUrl;
      const result = await analyzeCSV(resolvedFileUrl, stepCode, input.file);
      if (generation !== analysisGenerationRef.current) return;
      // Store result for this specific step. Results from a different file
      // are stale, so they're dropped rather than mixed with this one.
      const sameFile = !analyzedFileUrl || analyzedFileUrl === resolvedFileUrl;
      setAnalysisResults((prev) => ({
        ...(sameFile ? prev : {}),
        [stepId]: result,
      }));
      // Record the file, so the next open doesn't take these results for
      // another dataset's and delete them.
      setAnalyzedFileUrl(resolvedFileUrl);
      rememberHighNullColumns(result.step_reports ?? [], stepId, stepsRun);

      const stepReports = (result.step_reports ?? []).filter((report) => report.stepId === stepId);
      toast({
        title: "Step Execution Complete",
        description: [
          `Step executed successfully. Found ${result.column_count} columns and ${result.row_count} rows`,
          ...stepReports.map((report) => report.message),
        ].join(" "),
      });
    } catch (err) {
      console.error(err);
      if (generation !== analysisGenerationRef.current) return;
      toast({
        title: "Step Execution Failed",
        description:
          err instanceof Error ? err.message : "Failed to execute step",
        variant: "destructive",
      });
    } finally {
      if (generation === analysisGenerationRef.current) setRunningStepId(null);
    }
  };

  /**
   * Remember which columns each Remove High-Null Columns step removed in this
   * run. A workflow run that removes a different set warns that the data
   * changed under the step (2.14).
   */
  const rememberHighNullColumns = (
    reports: PreprocessingStepReport[],
    runStepId: string,
    stepsRun: string
  ) => {
    const removedByStep = new Map(
      reports
        .filter((report) => report.step === "drop_high_null_columns")
        .map((report) => [report.stepId, (report.columns ?? []).map(String)])
    );
    if (removedByStep.size === 0) return;
    setConfig((prevConfig) => {
      // Steps edited while the run was in flight (e.g. a new threshold): the
      // result no longer says what the steps remove, so nothing is kept.
      if (stepsUpTo(prevConfig, runStepId) !== stepsRun) return prevConfig;
      return {
      ...prevConfig,
      steps: prevConfig.steps.map((step) => {
        const removed = removedByStep.get(step.id);
        if (!removed || step.type !== "drop_high_null_columns") return step;
        const stepConfig = step.config as DropHighNullColumnsStepConfig;
        const same =
          stepConfig.expectedColumns?.length === removed.length &&
          stepConfig.expectedColumns.every((col, i) => col === removed[i]);
        return same ? step : { ...step, config: { ...stepConfig, expectedColumns: removed } };
      }),
      };
    });
  };

  // Step management functions
  const handleAddStep = (type: PreprocessingStepType) => {
    const newStep = createPreprocessingStep(type);
    setConfig((prevConfig) => ({
      ...prevConfig,
      steps: [...prevConfig.steps, newStep],
    }));
  };

  const handleRemoveStep = (stepId: string) => {
    setConfig((prevConfig) => {
      const stepIndex = prevConfig.steps.findIndex((step) => step.id === stepId);
      const newSteps = prevConfig.steps.filter((step) => step.id !== stepId);
      
      // Clear analysis results for this step and all subsequent steps
      setAnalysisResults((prev) => {
        const updated = { ...prev };
        // Remove result for this step
        delete updated[stepId];
        // Remove results for all steps after this one (they depend on previous steps)
        if (stepIndex >= 0) {
          newSteps.slice(stepIndex).forEach((step) => {
            delete updated[step.id];
          });
        }
        return updated;
      });
      
      return {
        ...prevConfig,
        steps: newSteps,
      };
    });
  };

  const handleToggleStep = (stepId: string, enabled: boolean) => {
    setConfig((prevConfig) => ({
      ...prevConfig,
      steps: prevConfig.steps.map((step) =>
        step.id === stepId ? { ...step, enabled } : step
      ),
    }));
  };

  const handleUpdateStepConfig = (stepId: string, newConfig: StepConfig) => {
    setConfig((prevConfig) => ({
      ...prevConfig,
      steps: prevConfig.steps.map((step) =>
        step.id === stepId ? { ...step, config: newConfig } : step
      ),
    }));
  };

  const handleMoveStep = (stepId: string, direction: "up" | "down") => {
    setConfig((prevConfig) => {
      const index = prevConfig.steps.findIndex((step) => step.id === stepId);
      if (index === -1) return prevConfig;

      const newIndex = direction === "up" ? index - 1 : index + 1;
      if (newIndex < 0 || newIndex >= prevConfig.steps.length) return prevConfig;

      const newSteps = [...prevConfig.steps];
      [newSteps[index], newSteps[newIndex]] = [
        newSteps[newIndex],
        newSteps[index],
      ];
      
      // Clear analysis results for moved step and all subsequent steps (they depend on order)
      setAnalysisResults((prev) => {
        const updated = { ...prev };
        const minIndex = Math.min(index, newIndex);
        // Clear results for all steps from the minimum moved index onwards
        newSteps.slice(minIndex).forEach((step) => {
          delete updated[step.id];
        });
        return updated;
      });
      
      return { ...prevConfig, steps: newSteps };
    });
  };

  // Get analysis result for a specific step (from previous step or initial)
  const getAnalysisResultForStep = (
    stepIndex: number
  ): CSVAnalysisResult | null => {
    // Column names don't change from filling in a column's config (only from
    // running the step), so this step's own "Run" result is an acceptable
    // fallback when the file was never separately analyzed with the top
    // "Analyze" button - without it, a step added first with no prior
    // Analyze click would never show a column dropdown at all.
    const ownStep = config.steps[stepIndex];
    const ownResult = ownStep ? analysisResults[ownStep.id] : undefined;

    if (stepIndex === 0) {
      // First step uses initial analysis result
      return analysisResults.initial || ownResult || null;
    }

    // Get result from previous step
    const previousStep = config.steps[stepIndex - 1];
    if (previousStep && analysisResults[previousStep.id]) {
      return analysisResults[previousStep.id];
    }

    // Fallback to initial, then to this step's own result, if the previous
    // step hasn't been run
    return analysisResults.initial || ownResult || null;
  };

  // Render step configuration component
  const renderStepConfig = (step: PreprocessingStep, stepIndex: number) => {
    // Get analysis result from previous step
    const stepAnalysisResult = getAnalysisResultForStep(stepIndex);

    switch (step.type) {
      case "column_filter":
        return (
          <ColumnFilter
            config={{
              enabled: step.enabled,
              columns: (step.config as ColumnFilterStepConfig).columns,
            }}
            availableColumns={stepAnalysisResult?.column_names || []}
            onChange={(columnFilterConfig) => {
              handleUpdateStepConfig(step.id, {
                columns: columnFilterConfig.columns,
              });
            }}
          />
        );
      case "remove_duplicates":
        return (
          <RemoveDuplicatesStep
            config={step.config as RemoveDuplicatesStepConfig}
            availableColumns={stepAnalysisResult?.column_names || []}
            onChange={(newConfig) => handleUpdateStepConfig(step.id, newConfig)}
          />
        );
      case "drop_column_or_row":
        return (
          <DropColumnOrRowStep
            config={step.config as DropColumnOrRowStepConfig}
            availableColumns={stepAnalysisResult?.column_names || []}
            onChange={(newConfig) => handleUpdateStepConfig(step.id, newConfig)}
          />
        );
      case "drop_high_null_columns":
        return (
          <DropHighNullColumnsStep
            config={step.config as DropHighNullColumnsStepConfig}
            analysisResult={stepAnalysisResult}
            onChange={(newConfig) => handleUpdateStepConfig(step.id, newConfig)}
          />
        );
      case "change_dtype":
        return (
          <ChangeDtypeStep
            config={step.config as ChangeDtypeStepConfig}
            availableColumns={stepAnalysisResult?.column_names || []}
            onChange={(newConfig) => handleUpdateStepConfig(step.id, newConfig)}
          />
        );
      default:
        if (isMovedStepType(step.type)) {
          return (
            <p className="text-xs text-muted-foreground">
              {step.enabled
                ? "Read-only here. Its saved code is kept and still runs - see the Code tab."
                : "Switched off - its saved code is kept but doesn't run. Switch it on to run it again."}
            </p>
          );
        }
        return null;
    }
  };

  // One notice per moved step type in the node, in step order.
  const movedStepNotices = Array.from(
    new Set(
      config.steps
        .map((step) => step.type)
        .filter(isMovedStepType)
        .map(getMovedStepNotice)
    )
  );

  const stepTypes: PreprocessingStepType[] = [
    "column_filter",
    "remove_duplicates",
    "drop_column_or_row",
    "drop_high_null_columns",
    "change_dtype",
  ];

  return (
    <>
      <NodeConfigPanel
        isOpen={isOpen}
        onClose={onClose}
        className="w-[95vw] h-[95vh] max-w-[95vw] max-h-[95vh]"
        footer={
          <>
            <Button variant="outline" onClick={onClose}>
              Cancel
            </Button>
            {/* Saving mid-analysis would store results that are about to change */}
            <Button onClick={handleSave} disabled={isAnalyzing}>
              <Save className="h-4 w-4 mr-2" />
              Save Changes
            </Button>
          </>
        }
        {...props}
        onSave={handleSave}
        data={{
          ...data,
          name,
          pythonCode,
          fileUrl,
          // Included so a change to the steps alone also counts as unsaved.
          // Unchanged steps keep the stored value, so an older node (steps
          // read from its code, nothing stored yet) isn't dirty just by opening.
          preprocessingConfig:
            config === loadedConfigRef.current ? data.preprocessingConfig : config,
        }}
      >
        <div className="space-y-4 overflow-y-auto max-h-[calc(95vh-200px)]">
          {/* Node Name */}
          <div className="space-y-2">
            <Label htmlFor="name">Node Name</Label>
            <RichInput
              id="name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Enter the name of this node"
              className="w-full"
            />
          </div>

          {/* File URL */}
          <div className="space-y-2" data-field="fileUrl">
            <div className="flex items-end gap-2">
              <div className="flex-1">
                <DraggableInput
                  id="fileUrl"
                  label="File URL"
                  value={fileUrl}
                  onChange={(e) => setFileUrl(e.target.value)}
                  placeholder="Enter file URL or drag variable"
                  className="w-full"
                />
              </div>
              <Button
                type="button"
                variant="outline"
                onClick={handleAnalyzeCSV}
                disabled={isAnalyzing || !fileUrl.trim()}
                className="mb-0"
              >
                <Search className="h-4 w-4 mr-2" />
                {isAnalyzing ? "Analyzing..." : "Analyze"}
              </Button>
            </div>
            {analysisResults.initial && (
              <CSVAnalysisDisplay analysisResult={analysisResults.initial} />
            )}
          </div>

          {movedStepNotices.length > 0 && (
            // Steps from before PR #1076 that now belong in Train Model. Their
            // code is kept as is and still runs; they just can't be edited here.
            <div
              role="status"
              className="space-y-1 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-700 dark:bg-amber-950/40"
            >
              {movedStepNotices.map((notice) => (
                <p key={notice} className="font-medium">
                  {notice}
                </p>
              ))}
              <p className="text-xs text-muted-foreground">
                This node still runs the saved code for{" "}
                {movedStepNotices.length === 1 ? "this step" : "these steps"}, and saving keeps it
                unchanged. To change it, delete the step here and set it up in the Train Model node.
                {movedStepNotices.length > 1 &&
                  " These steps were set up together, so deleting one can change what the others do - check the Code tab, or move them all."}
              </p>
            </div>
          )}

          {/* Mode Toggle */}
          <div className="space-y-2">
            <Label>Configuration Mode</Label>
            <Tabs
              value={mode}
              onValueChange={(v) => handleModeChange(v as "configure" | "code")}
            >
              <TabsList className="grid w-full grid-cols-2">
                <TabsTrigger
                  value="configure"
                  className="flex items-center gap-2"
                >
                  <Settings className="h-4 w-4" />
                  Configure
                </TabsTrigger>
                <TabsTrigger value="code" className="flex items-center gap-2">
                  <Code className="h-4 w-4" />
                  Code
                </TabsTrigger>
              </TabsList>
            </Tabs>
          </div>

          {isDiscardEditsDialogOpen && (
            // Shown inside the panel rather than as a separate dialog: the
            // node panel closes on any interaction outside it, so answering a
            // pop-up dialog closed the whole panel.
            <div
              role="alertdialog"
              aria-labelledby="replace-hand-edits-title"
              className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-3 dark:border-amber-700 dark:bg-amber-950/40"
            >
              <p id="replace-hand-edits-title" className="text-sm font-medium">
                Replace hand edits?
              </p>
              <p className="text-xs text-muted-foreground">
                The generated <code>autogenerated_preprocessing_function</code> was edited by
                hand. Configure mode regenerates it from the configured steps, which replaces
                those edits. Your code outside that function is kept.
              </p>
              <div className="flex justify-end gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => setIsDiscardEditsDialogOpen(false)}
                >
                  Keep editing code
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="destructive"
                  onClick={discardHandEditsAndConfigure}
                >
                  Replace with steps
                </Button>
              </div>
            </div>
          )}

          {mode === "code" && hasHandEdits && !isDiscardEditsDialogOpen && (
            <p className="text-xs text-amber-700 dark:text-amber-400">
              The generated <code>autogenerated_preprocessing_function</code> was edited by hand.
              Switching to Configure regenerates it from the steps and replaces those edits
              (you'll be asked first). Code outside that function is never changed.
            </p>
          )}

          {/* Code Mode */}
          {mode === "code" && (
            <div className="space-y-2">
              <div className="flex justify-between items-center">
                <Label>Python Code *</Label>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-6 text-xs"
                    onClick={() => setIsPromptDialogOpen(true)}
                    disabled={loading}
                  >
                    <Sparkles className="h-3 w-3 mr-1" />
                    Generate Template
                  </Button>
                </div>
              </div>
              <DraggableAceEditor
                id="python-editor"
                name="python-editor"
                mode="python"
                theme="twilight"
                value={pythonCode}
                onChange={(value: string) => setPythonCode(value)}
                width="100%"
                height="100%"
                setOptions={{
                  showLineNumbers: true,
                  tabSize: 4,
                  useWorker: false,
                  enableBasicAutocompletion: true,
                  enableLiveAutocompletion: true,
                  enableSnippets: true,
                  showPrintMargin: false,
                  fontSize: 14,
                  wrap: true,
                }}
              />
              <div className="text-xs text-muted-foreground">
                <ul className="list-disc list-inside space-y-1">
                  <li className="break-words">
                    Use{" "}
                    <code className="bg-muted px-1 rounded">
                      params["df"]
                    </code>{" "}
                    to access the input dataframe from previous node
                  </li>
                  <li className="break-words">
                    Store your processed dataframe in{" "}
                    <code className="bg-muted px-1 rounded">df</code>{" "}
                    variable and return it
                  </li>
                  <li className="break-words">
                    Available libraries: pandas, numpy, sklearn, scipy
                  </li>
                  <li className="break-words">
                    Code runs in a sandboxed environment with limited resources
                  </li>
                  <li className="break-words">
                    Maximum execution time: 10 minutes
                  </li>
                </ul>
              </div>
            </div>
          )}

          {/* Configure Mode */}
          {mode === "configure" && (
            <div className="space-y-4">
              <div className="text-sm text-muted-foreground bg-blue-50 dark:bg-blue-500/15 p-3 rounded-lg border border-blue-200 dark:border-blue-500/30">
                <p className="font-medium mb-1">Visual Configuration</p>
                <p className="text-xs">
                  Add preprocessing steps below. Steps are executed in order.
                  You can add multiple steps of the same type.
                </p>
                <p className="text-xs mt-1">
                  Each step is labelled &quot;Repeated at prediction&quot; or &quot;Training
                  only&quot;. Repeating steps at prediction isn&apos;t on yet, so for now prepare
                  the data you predict on yourself.
                </p>
              </div>

              {/* Steps List */}
              <div className="space-y-3">
                {config.steps.length === 0 ? (
                  <div className="text-center py-8 text-muted-foreground border border-dashed rounded-lg">
                    <p className="text-sm">No preprocessing steps added yet.</p>
                    <p className="text-xs mt-1">
                      Click the + button below to add your first step.
                    </p>
                  </div>
                ) : (
                  config.steps.map((step, index) => (
                    <div
                      key={step.id}
                      className="border rounded-lg p-4 space-y-3 bg-card"
                    >
                      {/* Step Header */}
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2 flex-1">
                          <GripVertical className="h-4 w-4 text-muted-foreground" />
                          <span className="text-xs font-medium text-muted-foreground">
                            Step {index + 1}
                          </span>
                          <span className="text-sm font-semibold">
                            {getStepTypeDisplayName(step.type)}
                          </span>
                          <PredictionLabelBadge step={step} pythonCode={pythonCode} />
                        </div>
                        <div className="flex items-center gap-2">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-7 px-2 text-xs"
                            onClick={() => handleRunStep(step.id)}
                            disabled={runningStepId !== null || !fileUrl.trim()}
                            title="Run this step"
                          >
                            <Play className="h-3 w-3 mr-1" />
                            {runningStepId === step.id ? "Running..." : "Run"}
                          </Button>
                          <div className="flex items-center gap-2">
                            <Label className="text-xs">Enabled</Label>
                            <Switch
                              checked={step.enabled}
                              onCheckedChange={(checked) =>
                                handleToggleStep(step.id, checked)
                              }
                            />
                          </div>
                          <div className="flex items-center gap-1">
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              className="h-7 w-7 p-0"
                              onClick={() => handleMoveStep(step.id, "up")}
                              disabled={index === 0}
                              title="Move step up"
                            >
                              ↑
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              className="h-7 w-7 p-0"
                              onClick={() => handleMoveStep(step.id, "down")}
                              disabled={index === config.steps.length - 1}
                              title="Move step down"
                            >
                              ↓
                            </Button>
                          </div>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            className="h-7 w-7 p-0 text-red-600 dark:text-red-400 hover:text-red-700"
                            onClick={() => handleRemoveStep(step.id)}
                            title="Delete step"
                          >
                            <X className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>

                      {/* Step Configuration */}
                      {/* A moved step's note shows even when it is switched off. */}
                      {(step.enabled || isMovedStepType(step.type)) && (
                        <div className="pl-6 border-l-2 border-border">
                          {renderStepConfig(step, index)}
                        </div>
                      )}

                      {/* Show analysis result for this step if available */}
                      {analysisResults[step.id] && (
                        <div className="pl-6 border-l-2 border-border mt-3">
                          <div className="text-xs font-medium text-muted-foreground mb-2">
                            Result after this step:
                          </div>
                          <StepReportMessages
                            reports={(analysisResults[step.id].step_reports ?? []).filter(
                              (report) => report.stepId === step.id
                            )}
                          />
                          <CSVAnalysisDisplay
                            analysisResult={analysisResults[step.id]}
                          />
                        </div>
                      )}
                    </div>
                  ))
                )}

                {/* Add Step Button - appears after last step */}
                <div className="flex items-center justify-center py-2">
                  <div className="relative inline-block">
                    <Select
                      value=""
                      onValueChange={(value) => {
                        if (value) {
                          handleAddStep(value as PreprocessingStepType);
                        }
                      }}
                    >
                      <SelectTrigger className="h-9 p-2 border rounded-md">
                        <div className="flex items-center gap-2 pr-2">
                          ADD
                          {/* <Plus className="h-4 w-4" /> */}
                        </div>
                      </SelectTrigger>
                      <SelectContent className="z-[1002]" position="popper">
                        {stepTypes.map((type) => (
                          <SelectItem key={type} value={type}>
                            {getStepTypeDisplayName(type)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </NodeConfigPanel>

      {/* Prompt Dialog for Template Generation */}
      <Dialog open={isPromptDialogOpen} onOpenChange={setIsPromptDialogOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Include a prompt?</DialogTitle>
            <DialogDescription>
              Would you like to include a prompt for template generation?
              (Optional)
            </DialogDescription>
          </DialogHeader>
          <Textarea
            size="body"
            className="mt-2"
            placeholder="Enter a prompt (optional)"
            value={templatePrompt}
            onChange={(e) => setTemplatePrompt(e.target.value)}
          />
          <DialogFooter className="mt-4">
            <Button
              variant="outline"
              onClick={() => {
                setIsPromptDialogOpen(false);
                setTemplatePrompt("");
              }}
            >
              Cancel
            </Button>
            <Button
              onClick={() => {
                setIsPromptDialogOpen(false);
                handleGenerateTemplate(templatePrompt);
                setTemplatePrompt("");
              }}
              disabled={loading}
            >
              <Sparkles className="h-4 w-4 mr-2" />
              Generate
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
};
