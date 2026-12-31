import { beforeEach, describe, expect, it, vi } from "vitest";
import { AxiosError, type InternalAxiosRequestConfig } from "axios";

vi.mock("@sentry/react", () => ({ captureException: vi.fn() }));

vi.stubEnv("VITE_PUBLIC_API_URL", "http://localhost/api/");

class MemoryStorage {
  private items = new Map<string, string>();
  getItem(key: string): string | null {
    return this.items.has(key) ? (this.items.get(key) as string) : null;
  }
  setItem(key: string, value: string): void {
    this.items.set(key, String(value));
  }
  removeItem(key: string): void {
    this.items.delete(key);
  }
}

vi.stubGlobal("localStorage", new MemoryStorage());

const { apiRequest } = await import("@/config/api");

const ACCESS_TOKEN = "acme-access-token";
const PASSWORD = "acme-database-password";
const NEW_DATA_SOURCE = { name: "Acme database", connection_data: { password: PASSWORD } };

const sentRequests: InternalAxiosRequestConfig[] = [];

const refuseRequest = async (config: InternalAxiosRequestConfig): Promise<never> => {
  sentRequests.push(config);
  const response = { status: 400, data: { detail: "Invalid connection settings" } };
  throw new AxiosError("Request failed with status code 400", "ERR_BAD_REQUEST", config, undefined, response as never);
};

const failToCreateDataSource = (): Promise<unknown> =>
  apiRequest("POST", "datasources/", NEW_DATA_SOURCE, { adapter: refuseRequest }).catch((error: unknown) => error);

beforeEach(() => {
  sentRequests.length = 0;
  localStorage.setItem("access_token", ACCESS_TOKEN);
});

describe("failed API request", () => {
  it("keeps the request body and the login token out of the serialized error", async () => {
    const failure = await failToCreateDataSource();

    const serialized = JSON.stringify(failure);

    expect(failure).toBeInstanceOf(AxiosError);
    expect(serialized).not.toContain(PASSWORD);
    expect(serialized).not.toContain(ACCESS_TOKEN);
  });

  it("still sends the body and the login token with the request", async () => {
    await failToCreateDataSource();

    const [sent] = sentRequests;

    expect(String(sent.data)).toContain(PASSWORD);
    expect(String(sent.headers.Authorization)).toContain(ACCESS_TOKEN);
  });
});
