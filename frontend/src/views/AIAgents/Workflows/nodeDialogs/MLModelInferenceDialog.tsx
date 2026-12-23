import React, { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { MLModelInferenceNodeData } from "../types/nodes";
import { Button } from "@/components/button";
import { Label } from "@/components/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { Save } from "lucide-react";
import { NodeConfigPanel } from "../components/NodeConfigPanel";
import { BaseNodeDialogProps } from "./base";
import { DraggableInput } from "../components/custom/DraggableInput";
import toast from "react-hot-toast";
import { getAllMLModels } from "@/services/mlModels";
import { MLModel } from "@/interfaces/ml-model.interface";
import { useNodeDialogState } from "./useNodeDialogState";
import { pruneInferenceInputs } from "./mlModelInferenceInputs";
import { usesTrainingFills } from "@/views/MLModels/components/mlModelForm";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import { modelVersionsQuery } from "@/views/MLModels/helpers/modelVersionsQuery";
import {
  FOLLOW_ACTIVE,
  canPin,
  followActiveLabel,
  modelForVersion,
  versionOptionLabel,
} from "./mlModelInferenceVersion";

export const MLModelInferenceDialog: React.FC<
  BaseNodeDialogProps<MLModelInferenceNodeData, MLModelInferenceNodeData>
> = (props) => {
  const { isOpen, onClose, data } = props;

  const [mlModels, setMlModels] = useState<MLModel[]>([]);
  const [chosenModel, setSelectedModel] = useState<MLModel | null>(null);
  const [loading, setLoading] = useState(false);
  // Choosing a version is part of the ML redesign. A node that is already
  // pinned shows its version with the switch off too, so the pin can be seen
  // and removed.
  const mlRedesign = useFeatureFlagVisible(FeatureFlags.WORKFLOW.ML_REDESIGN);
  const showVersions = mlRedesign || !!data.modelVersionId;

  const { values, setField, setValues, merged, handleSave: saveNode } =
    useNodeDialogState(
      props,
      () => ({
        modelId: data.modelId || "",
        modelVersionId: data.modelVersionId || "",
        modelVersionNumber: data.modelVersionNumber,
        inferenceInputs: data.inferenceInputs || {},
      }),
      (v) => ({
        modelId: v.modelId,
        modelName: chosenModel?.name,
        // Empty: the node follows the model's Active version.
        modelVersionId: v.modelVersionId || undefined,
        // Kept for the card, which shows it before the versions are loaded.
        modelVersionNumber: v.modelVersionId ? v.modelVersionNumber : undefined,
        inferenceInputs: v.inferenceInputs,
      }),
    );

  const { data: versions, isLoading: versionsLoading } = useQuery({
    ...modelVersionsQuery(values.modelId || undefined),
    enabled: isOpen && showVersions && !!values.modelId,
  });
  const pinnedVersion = versions?.find(
    (version) => version.id === values.modelVersionId
  );
  // The inputs and settings of the version the node will use.
  const selectedModel = useMemo(
    () => modelForVersion(chosenModel, pinnedVersion),
    [chosenModel, pinnedVersion]
  );

  // Fetch ML models on mount
  useEffect(() => {
    let cancelled = false;

    const fetchModels = async () => {
      try {
        setLoading(true);
        const models = await getAllMLModels();
        if (cancelled) return;
        setMlModels(models);

        // If there's a selected model ID, find and set it
        if (data.modelId) {
          const model = models.find((m) => m.id === data.modelId);
          if (model) {
            setSelectedModel(model);
          }
        }
      } catch (error) {
        if (!cancelled) toast.error("Failed to load ML models");
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    if (!isOpen) {
      setSelectedModel(null);
      setLoading(false);
      return;
    }

    fetchModels();
    return () => {
      cancelled = true;
    };
  }, [isOpen, data.modelId]);

  useEffect(() => {
    if (!isOpen) return;
    // Until a pinned version has loaded, selectedModel is the Active version:
    // pruning against it would drop inputs that only the pinned version has.
    if (values.modelVersionId && !pinnedVersion) return;

    const pruned = pruneInferenceInputs(
      values.inferenceInputs,
      values.modelId,
      selectedModel
    );
    if (pruned.removedInputs.length === 0) return;

    setField("inferenceInputs", pruned.inferenceInputs);
    toast.success(
      `Removed obsolete model input(s): ${pruned.removedInputs.join(", ")}`
    );
  }, [
    isOpen,
    pinnedVersion,
    selectedModel,
    setField,
    values.inferenceInputs,
    values.modelId,
    values.modelVersionId,
  ]);

  // Handle model selection change
  // Inference inputs for the model's (or pinned version's) features, plus any
  // extra inputs it needs beyond those (currently just the ratio-target
  // baseline column, if it was trained with one). Values already given are kept.
  const inputsFor = (model: Pick<MLModel, "features" | "inference_params">) => {
    const newInferenceInputs: Record<string, string> = {};
    if (model.features) {
      model.features.forEach((key) => {
        newInferenceInputs[key] = values.inferenceInputs[key] || "";
      });
    }
    const baselineColumn = model.inference_params?.ratioBaselineColumn;
    if (baselineColumn) {
      newInferenceInputs[baselineColumn] =
        values.inferenceInputs[baselineColumn] || "";
    }
    return newInferenceInputs;
  };

  const handleModelChange = (value: string) => {
    setField("modelId", value);
    // A version belongs to its model: a new model starts by following its Active version.
    setValues((prev) => ({ ...prev, modelVersionId: "", modelVersionNumber: undefined }));
    const model = mlModels.find((m) => m.id === value);
    setSelectedModel(model || null);

    if (model) {
      setField("inferenceInputs", inputsFor(model));
    }
  };

  const handleVersionChange = (value: string) => {
    const versionId = value === FOLLOW_ACTIVE ? "" : value;
    const version = versions?.find((v) => v.id === versionId);
    setValues((prev) => ({
      ...prev,
      modelVersionId: versionId,
      modelVersionNumber: version?.version_number ?? prev.modelVersionNumber,
    }));
    const model = modelForVersion(chosenModel, version);
    if (model) {
      setField("inferenceInputs", inputsFor(model));
    }
  };

  // Update inference input value
  const updateInferenceInput = (key: string, value: string) => {
    setValues((prev) => ({
      ...prev,
      inferenceInputs: {
        ...prev.inferenceInputs,
        [key]: value,
      },
    }));
  };

  // Handle save
  const handleSave = () => {
    if (!values.modelId) {
      toast.error("Please select an ML model");
      return;
    }

    saveNode();
  };

  return (
    <NodeConfigPanel
      footer={
        <>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={handleSave}>
            <Save className="h-4 w-4 mr-2" />
            Save Changes
          </Button>
        </>
      }
      {...props}
      data={merged}
    >
      <div className="space-y-4">
        {/* Model Selection */}
        <div className="space-y-2" data-field="modelId">
          <Label htmlFor="model">ML Model</Label>
          <Select
            value={values.modelId}
            onValueChange={handleModelChange}
            disabled={loading}
          >
            <SelectTrigger>
              <SelectValue
                placeholder={
                  loading ? "Loading models..." : "Select an ML model"
                }
              />
            </SelectTrigger>
            <SelectContent>
              {mlModels.map((model) => (
                <SelectItem key={model.id} value={model.id}>
                  <div className="flex items-center gap-2">
                    <span>{model.name}</span>
                    <span className="text-xs text-muted-foreground">
                      ({model.model_type})
                    </span>
                  </div>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {selectedModel && (
            <div className="text-xs text-muted-foreground">
              {selectedModel.description}
            </div>
          )}
        </div>

        {/* Version: follow the Active version, or pin one */}
        {showVersions && values.modelId && (
          <div className="space-y-2">
            <Label htmlFor="model-version">Version</Label>
            <Select
              value={values.modelVersionId || FOLLOW_ACTIVE}
              onValueChange={handleVersionChange}
              disabled={versionsLoading}
            >
              <SelectTrigger id="model-version">
                <SelectValue
                  placeholder={
                    versionsLoading ? "Loading versions..." : "Select a version"
                  }
                />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={FOLLOW_ACTIVE}>
                  {followActiveLabel(versions)}
                </SelectItem>
                {(versions ?? []).map((version) => (
                  <SelectItem
                    key={version.id}
                    value={version.id}
                    // Pinning can't put a version live that was never promoted.
                    disabled={!canPin(version) && version.id !== values.modelVersionId}
                  >
                    {versionOptionLabel(version)}
                  </SelectItem>
                ))}
                {values.modelVersionId && !pinnedVersion && (
                  <SelectItem value={values.modelVersionId}>
                    {data.modelVersionNumber !== undefined
                      ? `v${data.modelVersionNumber}`
                      : "Pinned version"}
                    {versions ? " · not found" : ""}
                  </SelectItem>
                )}
              </SelectContent>
            </Select>
            <div className="text-xs text-muted-foreground">
              {values.modelVersionId
                ? pinnedVersion?.stage === "retired"
                  ? "Pinned to a retired version. It still runs, with a warning in the output."
                  : versions && !pinnedVersion
                    ? "This version no longer exists, so the node will fail. Choose another version."
                    : "Pinned: this node keeps this version when another one is promoted."
                : "This node uses whichever version is Active, and changes with a promote or roll back."}
            </div>
          </div>
        )}

        {/* Inference Values */}
        {selectedModel &&
          selectedModel.features &&
          selectedModel.features.length > 0 && (
            <div className="space-y-2">
              <Label className="text-sm font-semibold">Inference Values</Label>
              <div className="space-y-3 pl-2 border-l-2 border-border">
                {selectedModel.features.map((key) => {
                  const featureDefaults =
                    selectedModel.inference_params?.featureDefaults;
                  const hasDefault = Object.prototype.hasOwnProperty.call(
                    featureDefaults ?? {},
                    key
                  );
                  const configuredDefault = featureDefaults?.[key];
                  const usesTrainingFill =
                    !hasDefault &&
                    usesTrainingFills(selectedModel.inference_params);

                  return (
                    <div key={key} className="space-y-1">
                      <Label
                        htmlFor={`param-${key}`}
                        className="text-xs text-muted-foreground"
                      >
                        {key}
                      </Label>
                      <DraggableInput
                        id={`param-${key}`}
                        value={values.inferenceInputs[key] || ""}
                        onChange={(e) =>
                          updateInferenceInput(key, e.target.value)
                        }
                        placeholder={
                          hasDefault
                            ? `Optional - default: ${JSON.stringify(configuredDefault)}`
                            : "Add value"
                        }
                        className="text-sm"
                      />
                      <div className="text-xs text-muted-foreground">
                        {hasDefault
                          ? `Leave empty to use the configured default (${JSON.stringify(configuredDefault)}), or use {{variable}} for a dynamic value (if that node fails, the run fails; the default is not used)`
                          : usesTrainingFill
                            ? `If left empty, the value saved at training time is used when this feature had one; otherwise the run fails. Use {{variable}} for dynamic values`
                            : `Required. Use {{variable}} for dynamic values`}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

        {/* Ratio-target baseline value - this model's predictions are a
            ratio (target / baseline) at training time, so the real-unit
            prediction can't be reconstructed without this column's raw
            value, even though it isn't one of the model's trained features. */}
        {selectedModel?.inference_params?.ratioBaselineColumn && (
          <div className="space-y-2">
            <Label className="text-sm font-semibold">
              Ratio Target Baseline
            </Label>
            <div className="space-y-1 pl-2 border-l-2 border-border">
              <Label
                htmlFor={`param-${selectedModel.inference_params.ratioBaselineColumn}`}
                className="text-xs text-muted-foreground"
              >
                {selectedModel.inference_params.ratioBaselineColumn}
              </Label>
              <DraggableInput
                id={`param-${selectedModel.inference_params.ratioBaselineColumn}`}
                value={
                  values.inferenceInputs[
                    selectedModel.inference_params.ratioBaselineColumn
                  ] || ""
                }
                onChange={(e) =>
                  updateInferenceInput(
                    selectedModel.inference_params!.ratioBaselineColumn!,
                    e.target.value
                  )
                }
                placeholder="Add value"
                className="text-sm"
              />
              <div className="text-xs text-muted-foreground">
                This model was trained on a ratio target. Required to convert
                the prediction back to a real-unit value - use{" "}
                {"{{variable}}"} for dynamic values.
              </div>
            </div>
          </div>
        )}

        {!selectedModel && !loading && (
          <div className="text-sm text-muted-foreground text-center py-4">
            Select an ML model to configure Inference Values
          </div>
        )}
      </div>
    </NodeConfigPanel>
  );
};
