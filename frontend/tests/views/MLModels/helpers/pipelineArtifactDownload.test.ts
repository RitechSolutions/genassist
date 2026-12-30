import { beforeEach, describe, expect, it, vi } from "vitest";

const request = vi.fn();
const downloadBlob = vi.fn();

vi.mock("@/config/api", () => ({
  api: { request: (...args: unknown[]) => request(...args) },
  apiRequest: vi.fn(),
  getApiUrl: async () => "http://api/",
}));
vi.mock("@/helpers/utils", async (original) => ({
  ...(await original<object>()),
  downloadBlob: (...args: unknown[]) => downloadBlob(...args),
}));

import { downloadPipelineArtifact } from "@/services/mlModelPipelines";

describe("downloadPipelineArtifact", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    request.mockResolvedValue({ data: "blob" });
  });

  it("downloads the file as it is", async () => {
    await downloadPipelineArtifact("m", "r", "a", "data.parquet");
    expect(request.mock.calls[0][0].params).toBeUndefined();
    expect(downloadBlob).toHaveBeenCalledWith("blob", "data.parquet");
  });

  it("asks for a CSV and names it so", async () => {
    await downloadPipelineArtifact("m", "r", "a", "data.PARQUET", true);
    expect(request.mock.calls[0][0].params).toEqual({ as_csv: true });
    expect(downloadBlob).toHaveBeenCalledWith("blob", "data.csv");
  });
});
