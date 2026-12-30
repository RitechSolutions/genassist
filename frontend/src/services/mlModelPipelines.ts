import { apiRequest, api, getApiUrl } from "@/config/api";
import { downloadBlob } from "@/helpers/utils";
import {
  TrainingPipelineConfig,
  PipelineRun,
  PipelineArtifact,
  PipelineRunCreatePayload,
  PipelineRunPromoteResult,
  TrainingPipelineConfigCreatePayload,
  TrainingPipelineConfigUpdatePayload,
} from "@/interfaces/ml-model-pipeline.interface";

const BASE = "ml-models";
const CSV_DOWNLOAD_TIMEOUT_MS = 30 * 60 * 1000;

// Training Pipeline Configuration
export const getModelPipelineConfigs = async (modelId: string): Promise<TrainingPipelineConfig[]> => {
  try {
    const data = await apiRequest<TrainingPipelineConfig[]>("GET", `${BASE}/${modelId}/pipeline-configs`);
    return data || [];
  } catch (error) {
    console.error("Error fetching pipeline configs:", error);
    throw error;
  }
};

export const getPipelineConfig = async (modelId: string, configId: string): Promise<TrainingPipelineConfig | null> => {
  try {
    const data = await apiRequest<TrainingPipelineConfig>("GET", `${BASE}/${modelId}/pipeline-configs/${configId}`);
    return data ?? null;
  } catch (error) {
    console.error("Error fetching pipeline config:", error);
    throw error;
  }
};

export const createPipelineConfig = async (
  modelId: string,
  config: TrainingPipelineConfigCreatePayload
): Promise<TrainingPipelineConfig> => {
  try {
    const response = await apiRequest<TrainingPipelineConfig>(
      "POST",
      `${BASE}/${modelId}/pipeline-configs`,
      config as unknown as Record<string, unknown>
    );
    if (!response) throw new Error("Failed to create pipeline config");
    return response;
  } catch (error) {
    console.error("Error creating pipeline config:", error);
    throw error;
  }
};

export const updatePipelineConfig = async (
  modelId: string,
  configId: string,
  config: TrainingPipelineConfigUpdatePayload
): Promise<TrainingPipelineConfig> => {
  try {
    const response = await apiRequest<TrainingPipelineConfig>(
      "PUT",
      `${BASE}/${modelId}/pipeline-configs/${configId}`,
      config as unknown as Record<string, unknown>
    );
    if (!response) throw new Error("Failed to update pipeline config");
    return response;
  } catch (error) {
    console.error("Error updating pipeline config:", error);
    throw error;
  }
};

export const deletePipelineConfig = async (modelId: string, configId: string): Promise<void> => {
  try {
    await apiRequest("DELETE", `${BASE}/${modelId}/pipeline-configs/${configId}`);
  } catch (error) {
    console.error("Error deleting pipeline config:", error);
    throw error;
  }
};

// Pipeline Runs
export const getModelPipelineRuns = async (modelId: string): Promise<PipelineRun[]> => {
  try {
    const data = await apiRequest<PipelineRun[]>("GET", `${BASE}/${modelId}/pipeline-runs`);
    return data || [];
  } catch (error) {
    console.error("Error fetching pipeline runs:", error);
    throw error;
  }
};

export const getPipelineRun = async (modelId: string, runId: string): Promise<PipelineRun | null> => {
  try {
    const data = await apiRequest<PipelineRun>("GET", `${BASE}/${modelId}/pipeline-runs/${runId}`);
    return data ?? null;
  } catch (error) {
    console.error("Error fetching pipeline run:", error);
    throw error;
  }
};

export const createPipelineRun = async (
  modelId: string,
  run: PipelineRunCreatePayload
): Promise<PipelineRun> => {
  try {
    const response = await apiRequest<PipelineRun>(
      "POST",
      `${BASE}/${modelId}/pipeline-runs`,
      run as unknown as Record<string, unknown>
    );
    if (!response) throw new Error("Failed to create pipeline run");
    return response;
  } catch (error) {
    console.error("Error creating pipeline run:", error);
    throw error;
  }
};

/** Whether the signed-in user may put a model live by hand (GEN-91). */
export interface PromoteAccessResult {
  allowed: boolean;
  /** The permission it takes: promote:ml_model, or update:ml_model with the switch off. */
  requires: string;
}

export const getPromoteAccess = async (): Promise<PromoteAccessResult | null> =>
  apiRequest<PromoteAccessResult>("GET", `${BASE}/permissions/promote`);

export const promotePipelineRun = async (
  modelId: string,
  runId: string,
  // Make the run's version Active even though its inputs differ from the
  // Active version's; without it the server answers 409 with the differences.
  confirm = false
): Promise<PipelineRunPromoteResult | null> => {
  try {
    // A refused promote (GEN-91) must show as an error, not as success.
    return await apiRequest<PipelineRunPromoteResult>(
      "POST",
      `${BASE}/${modelId}/pipeline-runs/${runId}/promote`,
      confirm ? { confirm: true } : undefined,
      {},
      { rethrowForbidden: true }
    );
  } catch (error) {
    console.error("Error promoting pipeline run:", error);
    throw error;
  }
};

// Pipeline Artifacts
/**
 * A run's files. scanMissing (GEN-88): a finished run with none recorded - one
 * from before the run files fix - has its folders scanned and its files
 * recorded first.
 */
export const getPipelineRunArtifacts = async (
  modelId: string,
  runId: string,
  scanMissing = false
): Promise<PipelineArtifact[]> => {
  try {
    const query = scanMissing ? "?scan_missing=true" : "";
    const data = await apiRequest<PipelineArtifact[]>(
      "GET",
      `${BASE}/${modelId}/pipeline-runs/${runId}/artifacts${query}`
    );
    return data || [];
  } catch (error) {
    console.error("Error fetching pipeline artifacts:", error);
    throw error;
  }
};

/**
 * Streams an artifact from the pipeline-run download endpoint and hands it to
 * the browser. Goes through the authenticated axios client (a bare <a download>
 * link would hit the endpoint without the auth/tenant headers).
 */
export const downloadPipelineArtifact = async (
  modelId: string,
  runId: string,
  artifactId: string,
  filename: string,
  asCsv = false,
): Promise<void> => {
  const baseURL = await getApiUrl();
  const response = await api.request<Blob>({
    method: "GET",
    url: `${baseURL}${BASE}/${modelId}/pipeline-runs/${runId}/artifacts/${artifactId}/download`,
    params: asCsv ? { as_csv: true } : undefined,
    // The server converts the whole file before it sends the first byte.
    ...(asCsv ? { timeout: CSV_DOWNLOAD_TIMEOUT_MS } : {}),
    responseType: "blob",
  });
  downloadBlob(response.data, asCsv ? filename.replace(/\.parquet$/i, ".csv") : filename);
};
