import React, { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "react-hot-toast";
import { isCancel } from "axios";
import { v4 as uuidv4 } from "uuid";
import { Brain, ChevronLeft, FileCode, Pencil, Trash2 } from "lucide-react";

import { PageLayout } from "@/components/PageLayout";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/label";
import { Switch } from "@/components/switch";
import { Progress } from "@/components/progress";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ListEmptyState } from "@/components/ListEmptyState";
import { ListErrorState } from "@/components/ListErrorState";
import { PageListSkeleton } from "@/components/skeletons";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/dialog";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import { extractErrorMessage } from "@/helpers/apiError";

import { MLModel } from "@/interfaces/ml-model.interface";
import {
  createMLModel,
  deleteMLModel,
  discardModelUpload,
  getAllMLModels,
  getMLModel,
  updateMLModel,
  UploadedModelDetails,
  uploadModelFile,
} from "@/services/mlModels";
import { modelEvaluationsQuery, modelListStatus } from "../helpers/modelListStatus";
import { MLModelType, MODEL_TYPE_OPTIONS, modelTypeLabel } from "../helpers/modelTypes";
import {
  defaultFieldError,
  defaultFieldTexts,
  enteredText,
  FeatureDefault,
  readDefaultFields,
} from "../helpers/featureDefaults";
import { targetToSave } from "../helpers/targetVariable";
import { useModelFileUpload } from "../helpers/useModelFileUpload";
import { FeatureDefaultFields } from "./FeatureDefaultFields";
import { ModelFilePicker } from "./ModelFilePicker";
import { ModelFileReadStatus } from "./ModelFileReadStatus";
import { ModelListDetails } from "./ModelListDetails";
import { inUse, isUsed, usedByQuery } from "../helpers/usedBy";
import { UsedByList } from "./UsedBy";
import {
  buildInferenceParams,
  inferenceParamsUpdate,
  usesTrainingFills,
  isRejectedRequest,
  latestInferenceParams,
  mlModelSaveErrorMessage,
  featureListError,
  featuresText,
  formFeatures,
} from "./mlModelForm";

const ALL_TYPES = "all";
const MODELS_QUERY_KEY = ["ml-models"];

interface FormValues {
  name: string;
  description: string;
  model_type: MLModelType;
  target_variable: string;
  /** Raw text of the Features box; formFeatures turns it into the ordered list. */
  features: string;
  featureDefaultsJson: string;
  /** The same defaults as one text per feature, for the ML redesign's form. */
  featureDefaultTexts: Record<string, string>;
  useTrainingFills: boolean;
  pkl_file: string | null;
  pkl_file_id: string | null;
  pendingFile: File | null;
}

type FormErrors = Partial<Record<keyof FormValues, string>>;

const parseFeatureDefaults = (
  rawValue: string,
  features: string[]
): Record<string, FeatureDefault> => {
  if (!rawValue.trim()) return {};

  let parsed: unknown;
  try {
    parsed = JSON.parse(rawValue);
  } catch {
    throw new Error("Enter a valid JSON object.");
  }

  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Feature defaults must be a JSON object.");
  }

  const featureSet = new Set(features);
  const defaults: Record<string, FeatureDefault> = {};
  for (const [name, value] of Object.entries(parsed)) {
    if (!featureSet.has(name)) {
      throw new Error(`Default '${name}' is not one of the model features.`);
    }
    if (
      value === null ||
      !["string", "number", "boolean"].includes(typeof value)
    ) {
      throw new Error(`Default '${name}' must be a non-null JSON scalar.`);
    }
    defaults[name] = value as FeatureDefault;
  }
  return defaults;
};

const emptyForm = (): FormValues => ({
  name: "",
  description: "",
  model_type: "xgboost",
  target_variable: "",
  features: "",
  featureDefaultsJson: "",
  featureDefaultTexts: {},
  useTrainingFills: false,
  pkl_file: null,
  pkl_file_id: null,
  pendingFile: null,
});

const formFromModel = (model: MLModel): FormValues => ({
  name: model.name ?? "",
  description: model.description ?? "",
  model_type: model.model_type,
  target_variable: model.target_variable ?? "",
  features: featuresText(model.features),
  featureDefaultsJson:
    Object.keys(model.inference_params?.featureDefaults ?? {}).length > 0
      ? JSON.stringify(model.inference_params?.featureDefaults, null, 2)
      : "",
  featureDefaultTexts: defaultFieldTexts(model.inference_params?.featureDefaults),
  useTrainingFills: usesTrainingFills(model.inference_params),
  pkl_file: model.pkl_file ?? null,
  pkl_file_id: model.pkl_file_id ?? null,
  pendingFile: null,
});

/** Left-hand caption column of a form section (title + explanation). */
const SectionIntro: React.FC<{ title: string; children: React.ReactNode }> = ({
  title,
  children,
}) => (
  <div>
    <h3 className="text-lg font-semibold">{title}</h3>
    <p className="mt-1 text-sm text-muted-foreground">{children}</p>
  </div>
);

const MLModelsManager: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();

  const [searchQuery, setSearchQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState<string>(ALL_TYPES);

  const [showForm, setShowForm] = useState(false);
  const [editingItem, setEditingItem] = useState<MLModel | null>(null);
  const [values, setValues] = useState<FormValues>(emptyForm);
  // The ML redesign's form: a chosen file is uploaded and read at once, and fills in
  // what it says about itself. Those details can't be edited, as they must match it.
  const redesign = useFeatureFlagVisible(FeatureFlags.WORKFLOW.ML_REDESIGN);
  const { upload, start: startUpload, clear: clearUpload, hold: holdUpload } = useModelFileUpload();
  const fileDetails = upload?.status === "ready" ? upload.details : undefined;
  const fileIsBusy = upload?.status === "uploading" || upload?.status === "reading";
  const features = useMemo(
    () => fileDetails?.features ?? formFeatures(values.features, editingItem?.features),
    [fileDetails, values.features, editingItem]
  );
  // Set when the form was opened from a model's detail page, so leaving the form
  // (via the back arrow or after saving) returns there instead of to the list.
  const [returnTo, setReturnTo] = useState<string | null>(null);
  const [errors, setErrors] = useState<FormErrors>({});
  const [isSaving, setIsSaving] = useState(false);
  // Percent of the model file sent while Save uploads it; null when no upload is running.
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  // Why the last Save failed; stays in the form until the user changes something.
  const [saveError, setSaveError] = useState<string | null>(null);

  const [modelToDelete, setModelToDelete] = useState<MLModel | null>(null);
  const [isDeleteDialogOpen, setIsDeleteDialogOpen] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  // Behind the ML redesign switch the workflows that use the model are shown before
  // the delete; the server refuses the delete either way.
  const showUsedBy = useFeatureFlagVisible(FeatureFlags.WORKFLOW.ML_REDESIGN);
  const usedByResult = useQuery({
    ...usedByQuery(modelToDelete?.id),
    enabled: showUsedBy && isDeleteDialogOpen && modelToDelete !== null,
    retry: false,
    gcTime: 0,
  });
  const checkingUse = showUsedBy && usedByResult.isPending;
  const usedByInUse = usedByResult.data ? inUse(usedByResult.data) : null;
  const blocksDelete = showUsedBy && usedByInUse !== null && isUsed(usedByInUse);

  const {
    data: models = [],
    isPending,
    isError,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: getAllMLModels,
  });

  // How each model is doing, on its row in the redesigned list.
  const evaluationsResult = useQuery({ ...modelEvaluationsQuery, enabled: redesign });
  const listStatuses = useMemo(
    () => new Map(evaluationsResult.data?.map((e) => [e.model_id, modelListStatus(e)])),
    [evaluationsResult.data]
  );
  // A model that was just created has no status until the next answer.
  const listStatus = (modelId: string) =>
    listStatuses.get(modelId) ?? (evaluationsResult.isFetching ? undefined : null);
  const refreshList = () => {
    void refetch();
    if (redesign) void evaluationsResult.refetch();
  };

  const filteredItems = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return models.filter((model) => {
      const matchesType = typeFilter === ALL_TYPES || model.model_type === typeFilter;
      const matchesQuery =
        !query ||
        model.name?.toLowerCase().includes(query) ||
        model.description?.toLowerCase().includes(query);
      return matchesType && matchesQuery;
    });
  }, [models, searchQuery, typeFilter]);

  // A save goes on when the page is left; it must not navigate afterwards.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const setField = <K extends keyof FormValues>(key: K, value: FormValues[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => (prev[key] ? { ...prev, [key]: undefined } : prev));
    setSaveError(null);
  };

  // What a chosen file says is filled in; what it doesn't say goes back to the stored
  // value or empty, never to what an earlier file said or to a default type.
  const applyFileDetails = (details: UploadedModelDetails) => {
    setValues((prev) => ({
      ...prev,
      features: featuresText(details.features),
      target_variable: details.target_variable ?? editingItem?.target_variable ?? "",
      model_type: details.model_type ?? editingItem?.model_type ?? ("" as MLModelType),
    }));
    setErrors({});
  };

  const selectFile = (file: File | null) => {
    if (redesign && isSaving) return;
    setSaveError(null);
    if (fileDetails) {
      // They came from the file being replaced or removed.
      const stored = editingItem ? formFromModel(editingItem) : emptyForm();
      const { features, target_variable, model_type } = stored;
      setValues((prev) => ({ ...prev, features, target_variable, model_type }));
    }
    if (!redesign) setField("pendingFile", file);
    else if (file) void startUpload(file, editingItem?.id, applyFileDetails);
    else clearUpload();
  };

  const openCreateForm = () => {
    setReturnTo(null);
    setEditingItem(null);
    setValues(emptyForm());
    setErrors({});
    setSaveError(null);
    setUploadProgress(null);
    setShowForm(true);
  };

  const openEditForm = (model: MLModel, from?: string) => {
    setReturnTo(from ?? null);
    setEditingItem(model);
    setValues(formFromModel(model));
    setErrors({});
    setSaveError(null);
    setUploadProgress(null);
    setShowForm(true);
  };

  // The detail page's "Edit" action routes back here with the model to edit, so
  // editing always happens on this full page rather than in a second surface.
  const editModelId = (location.state as { editModelId?: string } | null)?.editModelId;
  useEffect(() => {
    if (!editModelId || models.length === 0) return;
    // A promote on the detail page changed the model; wait for the list to catch up.
    if (redesign && isFetching) return;
    const target = models.find((model) => model.id === editModelId);
    if (target) openEditForm(target, `/ml-models/${target.id}`);
    navigate(location.pathname, { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editModelId, models, redesign, isFetching]);

  const closeForm = () => {
    const origin = returnTo;
    clearUpload();
    setShowForm(false);
    setEditingItem(null);
    setValues(emptyForm());
    setErrors({});
    setSaveError(null);
    setUploadProgress(null);
    setReturnTo(null);
    if (origin) navigate(origin);
  };

  const validate = (): boolean => {
    const next: FormErrors = {};
    if (!values.name.trim()) next.name = "Name is required.";
    if (!values.description.trim()) next.description = "Description is required.";
    if (!values.model_type) next.model_type = "Model type is required.";
    if (!values.target_variable.trim())
      next.target_variable = "Target variable is required.";
    const featuresError = featureListError(values.features);
    if (featuresError) next.features = featuresError;
    else if (features.length === 0) next.features = "Add at least one feature.";
    try {
      if (!redesign) parseFeatureDefaults(values.featureDefaultsJson, features);
    } catch (error) {
      next.featureDefaultsJson =
        error instanceof Error ? error.message : "Enter a valid JSON object.";
    }
    if (redesign && features.some((name) => defaultFieldError(enteredText(values.featureDefaultTexts, name))))
      next.featureDefaultTexts = "Correct the marked default values.";
    setErrors(next);
    return Object.keys(next).length === 0;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (fileIsBusy) return;
    if (upload?.status === "refused") {
      setSaveError("The chosen model file can't be used. Remove it or choose another one.");
      return;
    }
    if (!validate()) return;

    // The file is uploaded before the model is saved; if the save is then rejected,
    // this upload is removed again so it doesn't stay behind in File Manager.
    let uploadedFileId: string | null = null;
    // Lets the upload be removed again when nothing was saved with it.
    let releaseUpload = () => {};
    let saveSent = false;
    let saved = false;
    setSaveError(null);
    try {
      setIsSaving(true);
      releaseUpload = holdUpload();

      let pklFile = values.pkl_file;
      let pklFileId = values.pkl_file_id;
      if (values.pendingFile) {
        setUploadProgress(0);
        const uploaded = await uploadModelFile(values.pendingFile, setUploadProgress);
        setUploadProgress(null);
        if (!uploaded?.file_id && !uploaded?.file_path) throw new Error("File upload failed.");
        uploadedFileId = uploaded.file_id ?? null;
        pklFile = uploaded.file_path ?? null;
        pklFileId = uploaded.file_id ?? null;
      }
      if (fileDetails && upload?.fileId) {
        pklFile = upload.filePath ?? null;
        pklFileId = upload.fileId;
      }

      const fileUnchanged =
        redesign &&
        !!editingItem &&
        pklFile === (editingItem.pkl_file ?? null) &&
        pklFileId === (editingItem.pkl_file_id ?? null);

      const featureDefaults = redesign
        ? readDefaultFields(features, values.featureDefaultTexts)
        : parseFeatureDefaults(values.featureDefaultsJson, features);
      const payload = {
        name: values.name.trim(),
        description: values.description.trim(),
        model_type: values.model_type,
        target_variable: targetToSave(values.target_variable, fileDetails?.target_variable, editingItem?.target_variable),
        features,
        // An unchanged file isn't sent: this copy of the model may be older than its last promote.
        ...(fileUnchanged ? {} : { pkl_file: pklFile, pkl_file_id: pklFileId }),
      };
      let payloadWithInferenceParams: typeof payload & {
        inference_params?: MLModel["inference_params"];
      } = payload;
      if (!editingItem) {
        payloadWithInferenceParams = {
          ...payload,
          inference_params: buildInferenceParams(
            null,
            featureDefaults,
            values.useTrainingFills
          ),
        };
      } else {
        const changed = inferenceParamsUpdate(editingItem.inference_params, {
          featureDefaults,
          useTrainingFills: values.useTrainingFills,
        });
        if (changed) {
          // Apply only the changed settings on top of the latest stored ones.
          const latestModel = await getMLModel(editingItem.id);
          payloadWithInferenceParams = {
            ...payload,
            inference_params: buildInferenceParams(
              latestInferenceParams(latestModel, editingItem.inference_params),
              changed.featureDefaults,
              changed.useTrainingFills
            ),
          };
        }
      }

      saveSent = true;
      let savedModel: MLModel;
      if (editingItem) {
        savedModel = await updateMLModel(editingItem.id, payloadWithInferenceParams);
        saved = true;
        void queryClient.invalidateQueries({ queryKey: ["ml-model", editingItem.id] });
        // The save may have made a new Active version.
        void queryClient.invalidateQueries({ queryKey: ["ml-model-versions", editingItem.id] });
        toast.success(`ML model "${payload.name}" updated.`);
      } else {
        savedModel = await createMLModel({ ...payloadWithInferenceParams, id: uuidv4() });
        saved = true;
        toast.success(`ML model "${payload.name}" created.`);
      }
      // What the model-file check changed or could not check, such as the feature
      // order or a target the file does not record.
      for (const notice of savedModel?.registration_notices ?? []) {
        toast(notice, { icon: "ℹ️", duration: 8000 });
      }

      refreshList();
      if (!mounted.current) return;
      closeForm();
      // The new version waits to be promoted, which is done on the model's page.
      if (fileDetails) navigate(`/ml-models/${savedModel?.id ?? editingItem?.id ?? ""}`);
    } catch (err) {
      // After a timeout or a network/5xx error the server may still save the model,
      // so the upload is kept unless the save never left or the server refused it.
      if (uploadedFileId && !saved && (!saveSent || isRejectedRequest(err))) {
        void discardModelUpload(uploadedFileId);
      }
      if (!saved && (!saveSent || isRejectedRequest(err))) releaseUpload();
      // A cancelled request (the session ended and the app is leaving for the login
      // page) needs no message.
      if (isCancel(err)) return;
      const message = mlModelSaveErrorMessage(err, editingItem ? "update" : "create");
      setSaveError(message);
      toast.error(message);
    } finally {
      setUploadProgress(null);
      setIsSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!modelToDelete) return;
    try {
      setIsDeleting(true);
      await deleteMLModel(modelToDelete.id);
      toast.success("ML model deleted successfully.");
      refreshList();
    } catch (error) {
      // A model in use is refused with the workflows that use it.
      toast.error(extractErrorMessage(error, "Failed to delete ML model."), { duration: 8000 });
    } finally {
      setIsDeleting(false);
      setIsDeleteDialogOpen(false);
      setModelToDelete(null);
    }
  };

  if (showForm) {
    return (
      <PageLayout>
        <div className="flex items-center">
          <Button variant="ghost" size="icon" onClick={closeForm} disabled={redesign && isSaving} className="mr-2">
            <ChevronLeft className="h-5 w-5" />
          </Button>
          <h1 className="text-2xl font-bold tracking-tight">
            {editingItem ? "Edit ML Model" : "New ML Model"}
          </h1>
        </div>

        <form onSubmit={handleSubmit} className="space-y-6">
          <div className="divide-y rounded-lg border bg-card dark:bg-zinc-900">
            {/* Basic information */}
            <div className="grid grid-cols-1 gap-6 p-6 md:grid-cols-3">
              <SectionIntro title="Basic Information">
                What this model is and what it predicts.
              </SectionIntro>

              <div className="space-y-6 md:col-span-2">
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <FormField id="name" label="Name" error={errors.name}>
                    <Input
                      id="name"
                      value={values.name}
                      onChange={(e) => setField("name", e.target.value)}
                      placeholder="Name for this ML model"
                    />
                  </FormField>

                  <FormField id="model_type" label="Model Type" error={errors.model_type}>
                    <Select
                      value={values.model_type}
                      disabled={!!fileDetails?.model_type}
                      onValueChange={(value) => setField("model_type", value as MLModelType)}
                    >
                      <SelectTrigger id="model_type">
                        <SelectValue placeholder="Select model type" />
                      </SelectTrigger>
                      <SelectContent>
                        {MODEL_TYPE_OPTIONS.map((option) => (
                          <SelectItem key={option.value} value={option.value}>
                            {option.label}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </FormField>
                </div>

                <FormField id="description" label="Description" error={errors.description}>
                  <Textarea
                    id="description"
                    value={values.description}
                    onChange={(e) => setField("description", e.target.value)}
                    placeholder="Brief description of this ML model"
                    size="hint"
                  />
                </FormField>

                <FormField
                  id="target_variable"
                  label="Target Variable"
                  error={errors.target_variable}
                >
                  <Input
                    id="target_variable"
                    value={values.target_variable}
                    onChange={(e) => setField("target_variable", e.target.value)}
                    placeholder="e.g., price, category, churn"
                    disabled={!!fileDetails?.target_variable}
                  />
                </FormField>

                <div>
                  <Label className="text-sm font-medium">Model File (.pkl)</Label>
                  <div className="mt-1.5">
                    <ModelFilePicker
                      pendingFile={upload ? upload.file : values.pendingFile}
                      existingPath={values.pkl_file}
                      existingFileId={values.pkl_file_id}
                      modelName={values.name}
                      onSelect={selectFile}
                      onRemoveExisting={() => {
                        setValues((prev) => ({ ...prev, pkl_file: null, pkl_file_id: null }));
                        setSaveError(null);
                      }}
                    />
                    {upload && <ModelFileReadStatus upload={upload} />}
                    {uploadProgress !== null && (
                      <div className="mt-2 space-y-1">
                        <Progress
                          value={uploadProgress}
                          className="h-2"
                          aria-label="Model file upload"
                        />
                        <p className="text-xs text-muted-foreground">
                          {uploadProgress < 100
                            ? `Uploading model file… ${uploadProgress}%`
                            : "Upload sent. Storing the model file…"}
                        </p>
                      </div>
                    )}
                    {/* Always mounted, so screen readers hear each change; once per state, not per percent */}
                    <span className="sr-only" aria-live="polite">
                      {uploadProgress === null
                        ? ""
                        : uploadProgress < 100
                          ? "Uploading model file"
                          : "Upload sent. Storing the model file"}
                    </span>
                  </div>
                </div>
              </div>
            </div>

            {/* Features */}
            <div className="grid grid-cols-1 gap-6 p-6 md:grid-cols-3">
              <SectionIntro title="Features">
                The input columns the model expects, in the order it was trained on.
              </SectionIntro>

              <div className="md:col-span-2">
                <FormField id="features" label="Features" error={errors.features}>
                  <Input
                    id="features"
                    value={values.features}
                    disabled={!!fileDetails}
                    onChange={(event) => setField("features", event.target.value)}
                    // The tag input this replaced added a feature on Enter; don't let a
                    // habitual Enter submit the form with a half-typed list.
                    onKeyDown={(event) => {
                      if (event.key === "Enter") event.preventDefault();
                    }}
                    aria-describedby="features-help"
                  />
                  <p id="features-help" className="mt-1.5 text-xs text-muted-foreground">
                    {fileDetails
                      ? "Read from the model file."
                      : 'Enter feature names separated by commas, in training order. For names that contain a comma or quote, use a JSON list: ["a,b", "c"].'}
                    {features.length > 0 &&
                      ` ${features.length} feature${features.length !== 1 ? "s" : ""} defined.`}
                  </p>
                </FormField>

                {redesign ? (
                  <FeatureDefaultFields
                    className="mt-6"
                    error={errors.featureDefaultTexts}
                    features={features}
                    texts={values.featureDefaultTexts}
                    onChange={(name, text) =>
                      setField("featureDefaultTexts", { ...values.featureDefaultTexts, [name]: text })
                    }
                  />
                ) : (
                <FormField
                  id="feature_defaults"
                  label="Feature Defaults (JSON)"
                  error={errors.featureDefaultsJson}
                  className="mt-6"
                >
                  <Textarea
                    id="feature_defaults"
                    value={values.featureDefaultsJson}
                    onChange={(event) =>
                      setField("featureDefaultsJson", event.target.value)
                    }
                    placeholder={'{"is_weekend": 0, "region": "unknown"}'}
                    rows={5}
                  />
                  <p className="mt-1.5 text-xs text-muted-foreground">
                    Optional deliberate fallback values for missing inference inputs.
                    Keys must match the model features and values must be JSON scalars.
                    Enter numeric defaults as numbers without quotes.
                  </p>
                </FormField>
                )}

                <div className="mt-6 flex items-start justify-between gap-4">
                  <div className="space-y-1">
                    <Label htmlFor="use_training_fills">
                      Fill missing inputs with training values
                    </Label>
                    <p className="text-xs text-muted-foreground">
                      When on, an empty input uses the value saved at training time
                      (for example the median), for features that had missing values
                      in training. Feature Defaults above always apply and take
                      priority. Any other missing input, and a value a failed upstream
                      node did not produce, stops the run with an error.
                    </p>
                  </div>
                  <Switch
                    id="use_training_fills"
                    checked={values.useTrainingFills}
                    onCheckedChange={(checked) =>
                      setField("useTrainingFills", Boolean(checked))
                    }
                  />
                </div>
              </div>
            </div>
          </div>

          {saveError && (
            <p
              role="alert"
              className="rounded-md border border-destructive/50 bg-destructive/10 px-4 py-3 text-sm text-destructive"
            >
              {saveError}
            </p>
          )}

          <div className="flex justify-end gap-3">
            <Button type="button" variant="outline" onClick={closeForm} disabled={redesign && isSaving}>
              Cancel
            </Button>
            <Button type="submit" loading={isSaving} disabled={fileIsBusy}>
              {editingItem ? "Update ML Model" : "Create ML Model"}
            </Button>
          </div>
        </form>
      </PageLayout>
    );
  }

  return (
    <PageLayout>
      <PageHeader
        title="ML Models"
        subtitle="Model definitions your workflows can train and run inference against."
        filters={
          <Select value={typeFilter} onValueChange={setTypeFilter}>
            <SelectTrigger className="w-full bg-card sm:w-44" aria-label="Filter by model type">
              <SelectValue placeholder="All types" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL_TYPES}>All types</SelectItem>
              {MODEL_TYPE_OPTIONS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        }
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        searchPlaceholder="Search ML models..."
        actionButtonText="Add New"
        onActionClick={openCreateForm}
      />

      {redesign && evaluationsResult.isError && filteredItems.length > 0 && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-destructive">
          {evaluationsResult.data
            ? "Couldn't refresh how the models are doing. These details may be out of date."
            : "Couldn't load how the models are doing."}
          <Button variant="outline" size="sm" onClick={() => void evaluationsResult.refetch()}>
            Try again
          </Button>
        </div>
      )}

      <div className="overflow-hidden rounded-lg border bg-card dark:bg-zinc-900">
        {isPending ? (
          <PageListSkeleton variant="rich" bordered={false} />
        ) : isError ? (
          <ListErrorState
            title="Couldn't load ML models"
            message="Something went wrong while loading your ML models."
            onRetry={() => void refetch()}
          />
        ) : filteredItems.length === 0 ? (
          <ListEmptyState
            icon={<Brain className="h-12 w-12 text-muted-foreground" />}
            title={searchQuery ? "No ML models found" : "No ML models yet"}
            description={
              searchQuery
                ? "Try adjusting your search query or filters."
                : "ML models let you configure and run inference pipelines. Create your first ML model to get started."
            }
            action={
              !searchQuery ? (
                <Button onClick={openCreateForm} className="rounded-full">
                  Create your first ML model
                </Button>
              ) : undefined
            }
          />
        ) : (
          <div className="divide-y divide-border">
            {filteredItems.map((item) => (
              <div
                key={item.id}
                role="button"
                tabIndex={0}
                onClick={() => navigate(`/ml-models/${item.id}`)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    navigate(`/ml-models/${item.id}`);
                  }
                }}
                className="cursor-pointer px-4 py-4 transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-6"
              >
                <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
                  <div className="flex flex-1 flex-col space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <h4 className="break-words text-base font-semibold sm:text-lg">
                        {item.name}
                      </h4>
                      <span className="inline-flex items-center rounded-md bg-blue-100 px-2 py-0.5 text-xs font-bold text-blue-800 dark:bg-blue-500/20 dark:text-blue-400">
                        {modelTypeLabel(item.model_type)}
                      </span>
                    </div>
                    <p className="text-sm text-muted-foreground">{item.description}</p>
                    <div className="mt-1 flex flex-wrap gap-3 text-sm text-muted-foreground">
                      <span>
                        <strong>Target:</strong> {item.target_variable}
                      </span>
                      <span>
                        <strong>Features:</strong> {item.features?.length ?? 0}
                      </span>
                      {(item.pkl_file || !!item.pkl_file_id) && (
                        <span className="flex items-center gap-1">
                          <FileCode className="h-4 w-4" />
                          Model file uploaded
                        </span>
                      )}
                    </div>
                    {redesign && <ModelListDetails status={listStatus(item.id)} />}
                  </div>
                  <div
                    className="flex w-full justify-end gap-2 md:w-auto"
                    onClick={(e) => e.stopPropagation()}
                    onKeyDown={(e) => e.stopPropagation()}
                  >
                    <Button
                      variant="ghost"
                      size="icon"
                      className="h-8 w-8"
                      aria-label={`Edit ${item.name}`}
                      onClick={() => openEditForm(item)}
                    >
                      <Pencil className="h-4 w-4" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon"
                      className="h-8 w-8 text-red-500"
                      aria-label={`Delete ${item.name}`}
                      onClick={() => {
                        setModelToDelete(item);
                        setIsDeleteDialogOpen(true);
                      }}
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <Dialog open={isDeleteDialogOpen && blocksDelete} onOpenChange={setIsDeleteDialogOpen}>
        <DialogContent className="max-h-[85vh] max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle>"{modelToDelete?.name}" is in use</DialogTitle>
            <DialogDescription>
              Remove it from these workflows' ML Model Inference nodes before you delete it.
            </DialogDescription>
          </DialogHeader>
          {usedByInUse && <UsedByList usedBy={{ ...usedByInUse, pipelines: [] }} />}
          <DialogFooter className="mt-4">
            <Button type="button" variant="outline" onClick={() => setIsDeleteDialogOpen(false)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        isOpen={isDeleteDialogOpen && !checkingUse && !blocksDelete}
        onOpenChange={setIsDeleteDialogOpen}
        onConfirm={handleDelete}
        isInProgress={isDeleting}
        itemName={modelToDelete?.name || ""}
        description={`This action cannot be undone. This will permanently delete the ML model "${modelToDelete?.name}", along with its pipeline configurations and run history.`}
      />
    </PageLayout>
  );
};

export default MLModelsManager;
