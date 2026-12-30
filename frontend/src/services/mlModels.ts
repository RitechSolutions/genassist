import { isCancel } from "axios";
import {
  api,
  apiRequest,
  formatUploadOrNetworkError,
  getApiUrl,
  API_PREPROCESSING_TIMEOUT_MS,
  API_UPLOAD_TIMEOUT_MS,
} from "@/config/api";
import { extractErrorMessage } from "@/helpers/apiError";
import { MLModel, MLModelFormData } from "@/interfaces/ml-model.interface";

const BASE = "ml-models";

export const getAllMLModels = async (): Promise<MLModel[]> => { 
  return await apiRequest<MLModel[]>("GET", `${BASE}`) ?? [];
};

/** One version of a model (ml_model_versions), as the API returns it. */
export interface MLModelVersion {
  id: string;
  model_id: string;
  version_number: number;
  stage: "active" | "candidate" | "retired";
  pkl_file_id?: string | null;
  pkl_file?: string | null;
  // The model file's name; null when it isn't known.
  file_name?: string | null;
  file_sha256?: string | null;
  model_type: string;
  // In the order the model was trained on.
  features: string[];
  target_variable: string;
  inference_params?: Record<string, unknown> | null;
  training_metrics?: Record<string, unknown> | null;
  // Whether the version has scores; migrated versions with none are "migrated".
  score_status?: "scored" | "not_scored" | "migrated";
  // How the scores were made when not by a validation split, or why there are none.
  score_note?: string | null;
  source: "migration" | "training" | "upload" | "edit";
  trained_by_workflow_id?: string | null;
  trained_by_workflow_version?: string | null;
  trained_by_node_id?: string | null;
  pipeline_run_id?: string | null;
  // How the version was trained (GEN-87); null when it wasn't trained or
  // was made before recipes were recorded.
  recipe?: Record<string, unknown> | null;
  created_at: string;
  // Who created the version and their username; null when not recorded.
  created_by?: string | null;
  created_by_name?: string | null;
  // Who last made this version Active, and when (GEN-85).
  promoted_by?: string | null;
  promoted_at?: string | null;
  // Whether it was ever Active: a retired version that was is rolled back to (GEN-85).
  has_been_active?: boolean;
  // For an edit: the version whose file and scores it keeps (GEN-85).
  based_on_version_number?: number | null;
}

/** One change of a model's Active version (GEN-85). */
export interface MLModelPromotion {
  id: string;
  model_id: string;
  action: "promote" | "roll_back" | "automatic" | "training" | "upload" | "edit";
  from_version_id?: string | null;
  from_version_number?: number | null;
  to_version_id: string;
  to_version_number: number;
  reason?: string | null;
  pipeline_run_id?: string | null;
  created_by?: string | null;
  created_at: string;
}

/**
 * Promote a candidate version or roll back to a retired one (GEN-85). Without
 * ``confirm``, a version whose inputs, target or model type differ from the
 * Active version's is refused with 409 ML_MODEL_VERSION_INPUTS_DIFFER. Errors,
 * a 403 included, are thrown so the caller can show them.
 */
export const changeActiveMLModelVersion = async (
  modelId: string,
  versionId: string,
  action: "promote" | "roll_back",
  options: { reason?: string; confirm?: boolean } = {}
): Promise<MLModelPromotion | null> => {
  const path = action === "promote" ? "promote" : "roll-back";
  const reason = options.reason?.trim();
  return apiRequest<MLModelPromotion>(
    "POST",
    `${BASE}/${modelId}/versions/${versionId}/${path}`,
    { ...(reason ? { reason } : {}), ...(options.confirm ? { confirm: true } : {}) },
    {},
    { rethrowForbidden: true }
  );
};

/** A saved workflow version whose Inference nodes use a model. */
export interface MLModelUsageWorkflow {
  workflow_id: string;
  name: string;
  version: string;
  agent_id?: string | null;
  agent_name?: string | null;
  // False for a saved version that nothing runs; only versions in use block a delete.
  in_use: boolean;
  // version_id: the version the node is pinned to; null when it follows Active.
  nodes: { id: string; name: string; version_id?: string | null }[];
}

/** Where a model is used. ``hidden`` counts the workflows this user can't see. */
export interface MLModelUsedBy {
  workflows: MLModelUsageWorkflow[];
  hidden: { in_use: boolean; version_ids: (string | null)[] }[];
  pipelines: { id: string; workflow_name?: string | null; workflow_version?: string | null; scheduled: boolean }[];
}

export const getMLModelUsedBy = async (modelId: string): Promise<MLModelUsedBy> => {
  const usedBy = await apiRequest<MLModelUsedBy>("GET", `${BASE}/${modelId}/used-by`);
  // An empty answer (a refused request) must not read as "nothing uses it".
  if (!usedBy) throw new Error("Couldn't load where this model is used.");
  return usedBy;
};

/** A model's versions, newest first. A 403 throws: as an empty list, a pinned version would look deleted. */
export const getMLModelVersions = async (modelId: string): Promise<MLModelVersion[]> =>
  (await apiRequest<MLModelVersion[]>("GET", `${BASE}/${modelId}/versions`, undefined, {}, {
    rethrowForbidden: true,
  })) ?? [];

/** A version that isn't live but could be made live (GEN-101). */
export interface MLModelOtherVersion {
  version_number: number;
  is_candidate: boolean;
  same_target: boolean;
  training_metrics: Record<string, unknown> | null;
}

/** How one model's live version is doing (GEN-101); null where not known. */
export interface MLModelEvaluation {
  model_id: string;
  live_version_number: number | null;
  // The live version's own scores, with its baseline when one was scored.
  training_metrics: Record<string, unknown> | null;
  trained_at: string | null;
  // When the live file was trained, or else uploaded.
  file_added_at: string | null;
  // trained_at, or else a date the live file is known to have existed by.
  file_known_since: string | null;
  // The newest finished pipeline run.
  last_run_status: "completed" | "failed" | null;
  last_run_ended_at: string | null;
  // The newest training of any version, live or not.
  last_trained_at: string | null;
  // Newest first: open candidates, and retired versions with scores.
  other_versions: MLModelOtherVersion[];
}

export const getMLModelEvaluations = async (): Promise<MLModelEvaluation[]> =>
  (await apiRequest<MLModelEvaluation[]>("GET", `${BASE}/evaluations`)) ?? [];

export const getMLModel = async (id: string): Promise<MLModel | null> => {
   return await apiRequest<MLModel>("GET", `${BASE}/${id}`) ?? null;
};

export const createMLModel = async (
  modelData: MLModelFormData,
): Promise<MLModel> => {
  try {
    return await apiRequest<MLModel>(
      "POST",
      `${BASE}`,
      modelData as unknown as Record<string, unknown>,
    ).catch((error) => {
      console.error("Error creating ML model:", error);
        throw error;
      });
  } catch (error) {
    console.error("Error creating ML model:", error);
    throw error;
  }
};

export const updateMLModel = async (
  id: string,
  modelData: Partial<MLModelFormData>,
): Promise<MLModel> => {
  try {
    // A 403 can be the promote permission refusing a new file (GEN-91): the
    // save has to fail, not come back empty as if it worked.
    return await apiRequest<MLModel>(
      "PUT",
      `${BASE}/${id}`,
      modelData as unknown as Record<string, unknown>,
      {},
      { rethrowForbidden: true },
    ).catch((error) => {
      console.error("Error updating ML model:", error);
      throw error;
    });
  } catch (error) {
    console.error("Error updating ML model:", error);
    throw error;
  }
};

export const deleteMLModel = async (id: string): Promise<void> => {
  try {
    return await apiRequest("DELETE", `${BASE}/${id}`);
  } catch (error) {
    console.error("Error deleting ML model:", error);
    throw error;
  }
};

/**
 * Remove a .pkl uploaded for a save that was then rejected, so it doesn't stay in
 * File Manager. Best effort: a failure here must not hide the save error.
 */
export const discardModelUpload = (fileId: string): Promise<void> =>
  discardUnusedUpload(`${BASE}/upload`, fileId, "model file");

/**
 * Remove a Train Data Source upload the dialog no longer uses (rejected, replaced,
 * removed or cancelled). The server keeps any file a workflow or model still uses.
 * Best effort: a failure here is only logged.
 */
export const discardTrainingUpload = (fileId: string): Promise<void> =>
  discardUnusedUpload(`${BASE}/training-data/upload`, fileId, "training file");

/** Best-effort DELETE of an unused upload; a failure is only logged. */
const discardUnusedUpload = async (path: string, fileId: string, label: string): Promise<void> => {
  try {
    await apiRequest("DELETE", `${path}/${encodeURIComponent(fileId)}`);
  } catch (error) {
    console.warn(`Could not remove the unused ${label} upload:`, error);
  }
};

export interface ModelFileUpload {
  file_path: string | null;
  original_filename: string;
  file_id?: string;
  file_url?: string;
}

/**
 * Upload a .pkl for a model and report progress from 0 to 100.
 *
 * Uses the shared API client, so the login is renewed before the upload is sent and
 * once more if the server refuses an expired token (a long upload can outlive it).
 * Not through apiRequest: a proxy timeout on this one long request must not mark the
 * whole server as down. A failure is rethrown with a plain message (never a proxy's
 * HTML error page); a cancelled request, such as an ended session, is rethrown as is.
 */
export const uploadModelFile = async (
  file: File,
  onProgress?: (percent: number) => void,
): Promise<ModelFileUpload> => {
  const formData = new FormData();
  formData.append("file", file);
  try {
    const { data } = await api.post<ModelFileUpload>(`${await getApiUrl()}${BASE}/upload`, formData, {
      timeout: API_UPLOAD_TIMEOUT_MS,
      onUploadProgress: (event) => {
        if (!onProgress) return;
        const total = event.total || file.size;
        if (total > 0) onProgress(Math.min(100, Math.round((event.loaded * 100) / total)));
      },
    });
    if (!data) throw new Error("The model file could not be uploaded.");
    return data;
  } catch (error) {
    if (isCancel(error)) throw error;
    const status = (error as { response?: { status?: number } }).response?.status;
    if (status === 502 || status === 503 || status === 504) {
      throw new Error(
        "The server took too long to accept the model file. Try again; if it keeps happening, ask an admin to check the upload time limit.",
      );
    }
    throw new Error(formatUploadOrNetworkError(error));
  }
};

/** What an uploaded model file says about itself (GET /ml-models/upload/{id}/details). */
export interface UploadedModelDetails {
  // In the order the model was trained on.
  features: string[];
  target_variable: string | null;
  model_type: MLModel["model_type"] | null;
  // The details the file doesn't say, for the person to enter.
  unreadable: ("target_variable" | "model_type")[];
}

/**
 * Reads a just-uploaded .pkl. A file no model could use is refused with the reason.
 * Pass the model it is for, so inputs that model already has keep their names.
 */
export const getUploadedModelDetails = async (
  fileId: string,
  modelId?: string,
): Promise<UploadedModelDetails> => {
  const details = await apiRequest<UploadedModelDetails>(
    "GET",
    `${BASE}/upload/${encodeURIComponent(fileId)}/details`,
    undefined,
    { params: { model_id: modelId } },
    { rethrowForbidden: true },
  );
  if (!details) throw new Error("The model file could not be read. Try again.");
  return details;
};

/** How much data a Data Preprocessing step removed (collect_step_reports in the backend). */
export interface PreprocessingStepReport {
  stepId: string;
  step: string;
  mode: string;
  axis: "rows" | "columns";
  removed: number;
  total: number;
  columns: string[];
  message: string; // e.g. "Remove Column/Row removed 120 of 300 rows (40%) ..."
  warning: boolean; // all, or a large share of data-dependent removal, or changed
  changed?: boolean; // High-Null: removed different columns than at its last Run
  expected?: string[]; // High-Null: the columns removed at its last Run
  thresholdPercent?: number; // High-Null: its missing-value threshold
}

export interface CSVAnalysisResult {
  // Set when preprocessing code ran first: what each removing step dropped.
  step_reports?: PreprocessingStepReport[];
  row_count: number;
  column_count: number;
  column_names: string[];
  sample_data: Record<string, unknown>[];
  columns_info: Array<{
    name: string;
    dtype: string;
    missing_count: number;
    type: "categorical" | "numeric";
    unique_count: number;
    category_count?: number;
    // Distinct values of a categorical column (up to 100), for ordering an
    // ordinal encoding; categories_truncated is set when there are more.
    categories?: string[];
    categories_truncated?: boolean;
    // Holds dates or times: offered as a time-based split's date column.
    is_date?: boolean;
    min?: number | null;
    max?: number | null;
  }>;
  // Training-file previews (analyze-file) read at most a fixed number of
  // rows; these say how much of the file the stats cover.
  rows_analyzed?: number;
  rows_truncated?: boolean;
  // Excel workbooks: every sheet, and the one previewed.
  sheet_names?: string[];
  sheet_name?: string;
  // A CSV previewed with reading settings: what they did to its columns.
  csv_reading?: CsvReadingReport;
}

export interface CsvReadingReport {
  encoding: string;
  encoding_detected: boolean;
  dates?: Array<{
    name: string;
    order: "day_first" | "month_first" | null;
    example: string | null;
    unclear: boolean;
  }>;
  numbers?: Array<{ name: string; sign: "comma" | "point"; example: string }>;
  unclear_numbers?: Array<{ name: string; example: string }>;
  left_as_text?: Array<{ name: string; kind: "date" | "number"; example: string }>;
}

/** How a CSV is read; missing ones keep the earlier reading (see csvReading.ts). */
export type CsvReadingRequest = {
  csv_encoding?: string;
  csv_date_order?: string;
  csv_decimal_sign?: string;
};

export interface AnalyzeTrainingFileRequest extends CsvReadingRequest {
  file_id?: string;
  file_url?: string;
  file_name?: string;
  sheet_name?: string;
}

// Preview an uploaded training file of any supported type (CSV, Parquet,
// Excel, JSON). Prefer file_id: it works with every storage provider.
/** Effective Train Data Source limits (GET /ml-models/training-data/limits). */
export interface TrainingDataLimits {
  max_upload_bytes: number;
  max_upload_label: string;
  json_max_bytes: number;
  max_rows: number;
  supported_extensions: string[];
}

export const getTrainingDataLimits = async (): Promise<TrainingDataLimits | null> => {
  try {
    return (await apiRequest<TrainingDataLimits>("GET", `${BASE}/training-data/limits`)) ?? null;
  } catch {
    // The server still enforces the limit; the UI just can't show it in advance.
    return null;
  }
};

export const analyzeTrainingFile = async (
  request: AnalyzeTrainingFileRequest,
): Promise<CSVAnalysisResult> => {
  try {
    const response = await apiRequest<CSVAnalysisResult>(
      "POST",
      `${BASE}/analyze-file`,
      { ...request },
      { timeout: API_PREPROCESSING_TIMEOUT_MS },
    );
    if (!response) throw new Error("Failed to preview the file");
    return response;
  } catch (error) {
    // The server explains what is wrong with the file (e.g. two columns
    // with the same name); show that instead of the HTTP status.
    throw await actionableApiError(
      error,
      "The file preview could not be generated. Please try again.",
    );
  }
};

/** One tunable parameter of a model (hyperparameter_spaces.py in the backend). */
export type ModelParameterSpec =
  | { type: "int"; low: number; high: number; nullable?: boolean }
  | { type: "float"; low: number; high: number; log?: boolean; nullable?: boolean }
  | { type: "categorical"; choices: (string | number | boolean | null)[] };

export interface SearchPlan {
  parameters: Record<string, ModelParameterSpec>;
  // How many models the search would train; null when no search runs.
  plan: { candidates: number; cv_folds: number; fits: number } | null;
  maxFits: number;
  // Why the search settings can't be planned (e.g. a value out of range).
  error?: string;
}

/** The model's parameter form and the size of the configured search. */
export const getSearchPlan = async (request: {
  modelType: string;
  modelParameters: Record<string, unknown>;
  hyperparameterOptimization: string;
  optimizationConfig: Record<string, unknown>;
}): Promise<SearchPlan> => {
  const response = await apiRequest<SearchPlan>("POST", `${BASE}/search-plan`, request);
  if (!response) throw new Error("Failed to load the model's parameters");
  return response;
};

export const analyzeCSV = async (
  fileUrl: string,
  pythonCode?: string,
  file?: { id?: string; name?: string },
): Promise<CSVAnalysisResult> => {
  try {
    const body: {
      file_url: string;
      file_id?: string;
      file_name?: string;
      python_code?: string;
    } = {
      file_url: fileUrl,
    };
    if (file?.id) body.file_id = file.id;
    if (file?.name) body.file_name = file.name;
    if (pythonCode) {
      body.python_code = pythonCode;
    }
    const response = await apiRequest<CSVAnalysisResult>(
      "POST",
      `${BASE}/analyze-csv`,
      body,
      { timeout: API_PREPROCESSING_TIMEOUT_MS },
    );
    if (!response) throw new Error("Failed to analyze CSV");
    return response;
  } catch (error) {
    console.error("Error analyzing CSV:", error);
    throw await actionableApiError(
      error,
      "The file preview could not be generated. Please try again.",
    );
  }
};

export type QueryPreviewRequest = {
  data_source_id: string;
  query: string;
};

type ApiResponseError = {
  message?: unknown;
  response?: {
    data?: unknown;
  };
};

function actionableMessage(error: unknown, fallback: string): string {
  const message = extractErrorMessage(error, fallback);
  return /^Request failed with status code \d+$/i.test(message)
    ? fallback
    : message;
}

async function actionableApiError(
  error: unknown,
  fallback: string,
): Promise<Error> {
  const responseError = error as ApiResponseError;
  const responseData = responseError.response?.data;

  if (typeof Blob !== "undefined" && responseData instanceof Blob) {
    try {
      const text = await responseData.text();
      const parsed = JSON.parse(text) as unknown;
      return new Error(
        actionableMessage(
          {
            ...responseError,
            response: { ...responseError.response, data: parsed },
          },
          fallback,
        ),
      );
    } catch {
      return new Error(fallback);
    }
  }

  return new Error(actionableMessage(error, fallback));
}

/** Returns a bounded preview for a read-only database query. */
export const previewQuery = async (
  request: QueryPreviewRequest,
): Promise<CSVAnalysisResult> => {
  try {
    const response = await apiRequest<CSVAnalysisResult>(
      "POST",
      `${BASE}/preview-query`,
      request,
      { timeout: API_PREPROCESSING_TIMEOUT_MS },
    );
    if (!response) throw new Error("Failed to preview query");
    return response;
  } catch (error) {
    throw await actionableApiError(
      error,
      "The query preview could not be generated. Please try again.",
    );
  }
};

export type ProfileDataRequest =
  | (CsvReadingRequest & {
      source_type: "csv";
      file_id?: string;
      file_url?: string;
      file_name?: string;
      sheet_name?: string;
    })
  | {
      source_type: "datasource";
      data_source_id: string;
      query: string;
    };

/** Profiles an uploaded CSV or SQL query result and downloads the HTML report. */
export const profileData = async (
  request: ProfileDataRequest,
  downloadFilename: string,
): Promise<void> => {
  let blob: Blob | null;
  try {
    blob = await apiRequest<Blob>(
      "POST",
      `${BASE}/profile-data`,
      request,
      { timeout: API_PREPROCESSING_TIMEOUT_MS, responseType: "blob" },
    );
    if (!blob) throw new Error("Failed to generate data profile");
  } catch (error) {
    throw await actionableApiError(
      error,
      "The data profile could not be generated. Please try again.",
    );
  }

  const objectUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objectUrl;
  a.download = downloadFilename;
  a.click();
  URL.revokeObjectURL(objectUrl);
};
