import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("@/config/api", () => ({
  apiRequest: vi.fn(),
  getApiUrl: vi.fn(async () => "http://localhost/api/"),
  getApiUrlString: "http://localhost/api/",
  formatUploadOrNetworkError: (e: unknown) => (e instanceof Error ? e.message : String(e)),
  API_DEFAULT_TIMEOUT_MS: 1000,
  API_UPLOAD_TIMEOUT_MS: 1000,
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), request: vi.fn() },
}));

import { apiRequest } from "@/config/api";
import { fetchToolOptions } from "@/services/toolOptions";

const mockApiRequest = vi.mocked(apiRequest);
beforeEach(() => vi.clearAllMocks());

describe("fetchToolOptions", () => {
  it("GETs the tools for the agent and date range and unwraps the list", async () => {
    mockApiRequest.mockResolvedValue({ tools: ["look_up_order", "refund_order"] } as never);

    const tools = await fetchToolOptions({ agent_id: "a1", from_date: "2026-12-03", to_date: "2026-12-10 23:59:59" });

    expect(tools).toEqual(["look_up_order", "refund_order"]);
    expect(mockApiRequest).toHaveBeenCalledWith(
      "GET",
      "conversations/tool-options?from_date=2026-12-03&to_date=2026-12-10+23%3A59%3A59&agent_id=a1",
    );
  });

  it("GETs without a query string when nothing scopes it", async () => {
    mockApiRequest.mockResolvedValue({ tools: [] } as never);

    await fetchToolOptions();

    expect(mockApiRequest).toHaveBeenCalledWith("GET", "conversations/tool-options");
  });

  it("returns [] when the response is null", async () => {
    mockApiRequest.mockResolvedValue(null as never);

    expect(await fetchToolOptions({})).toEqual([]);
  });

  it("lets a failed request reject", async () => {
    mockApiRequest.mockRejectedValue(new Error("Server error"));

    await expect(fetchToolOptions({})).rejects.toThrow("Server error");
  });
});
