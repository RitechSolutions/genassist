import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("@/config/api", () => ({
  apiRequest: vi.fn(),
}));

vi.mock("@/services/appSettings", () => ({
  getAllAppSettings: vi.fn(),
}));

import { apiRequest } from "@/config/api";
import {
  buildGoogleDriveOAuthUrl,
  createTempGoogleDriveDataSource,
  saveGoogleDriveConfiguration,
} from "@/services/dataSources";
import { DataSource } from "@/interfaces/dataSource.interface";
import {
  acceptsSignIn,
  googleSignInSourceType,
  isOAuthSource,
  isOwnPendingSource,
  isSignInComplete,
  oauthSourceLabel,
  rememberGoogleSignIn,
  signedInAccount,
} from "@/views/DataSources/oauthSources";
import { offeredSourceTypes } from "@/views/DataSources/offeredSourceTypes";

const mockApiRequest = vi.mocked(apiRequest);

const useBrowserSession = () => {
  const stored = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value),
  });
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("window", { location: { origin: "https://app.example.com" } });
  useBrowserSession();
});

describe("createTempGoogleDriveDataSource", () => {
  it("creates an inactive Google Drive data source and returns its id", async () => {
    mockApiRequest.mockResolvedValue({ id: "drive-1" } as never);

    const id = await createTempGoogleDriveDataSource("Team files", "app1");

    expect(mockApiRequest).toHaveBeenCalledWith("POST", "datasources/", {
      name: "Team files",
      source_type: "google_drive",
      connection_data: { app_settings_id: "app1" },
      is_active: 0,
    });
    expect(id).toBe("drive-1");
  });
});

describe("saveGoogleDriveConfiguration", () => {
  it("points the data source at the newly picked configuration", async () => {
    mockApiRequest.mockResolvedValue({ id: "drive-1" } as never);

    await saveGoogleDriveConfiguration(
      "drive-1",
      { app_settings_id: "app1" },
      "app2",
    );

    expect(mockApiRequest).toHaveBeenCalledWith("PUT", "datasources/drive-1", {
      connection_data: { app_settings_id: "app2" },
    });
  });
});

describe("a finished sign-in", () => {
  const dataSource = (
    sourceType: string,
    connectionData: DataSource["connection_data"],
  ): DataSource => ({
    name: "Team files",
    source_type: sourceType,
    connection_data: connectionData,
    is_active: 1,
  });

  it("counts a Google Drive data source with a signed-in account as connected", () => {
    const connected = dataSource("google_drive", {
      user_email: "user@example.com",
    });

    expect(signedInAccount(connected)).toBe("user@example.com");
    expect(isSignInComplete(connected, "google_drive")).toBe(true);
  });

  it("counts a Google Drive data source without an account as not connected", () => {
    const pending = dataSource("google_drive", { app_settings_id: "app1" });

    expect(signedInAccount(pending)).toBeUndefined();
    expect(isSignInComplete(pending, "google_drive")).toBe(false);
  });

  it("leaves the check for Gmail as it was", () => {
    const gmail = dataSource("gmail", { user_email: "user@example.com" });

    expect(isSignInComplete(gmail, "gmail")).toBe(false);
    expect(
      isSignInComplete({ ...gmail, oauth_status: "connected" }, "gmail"),
    ).toBe(true);
  });

  it("does not count a Google Drive sign-in for another selected type", () => {
    const connected = dataSource("google_drive", {
      user_email: "user@example.com",
    });

    expect(isSignInComplete(connected, "gmail")).toBe(false);
  });

  it("accepts a Drive sign-in on a new data source or a Google Drive one", () => {
    const stored = { ...dataSource("google_drive", {}), id: "drive-1" };

    expect(acceptsSignIn(undefined, "google_drive")).toBe(true);
    expect(acceptsSignIn(dataSource("google_drive", {}), "google_drive")).toBe(true);
    expect(acceptsSignIn(stored, "google_drive")).toBe(true);
  });

  it("reuses a half-created data source only when the Drive panel created it", () => {
    expect(isOwnPendingSource("drive-1", "drive-1")).toBe(true);
    expect(isOwnPendingSource("gmail-1", "drive-1")).toBe(false);
    expect(isOwnPendingSource("gmail-1", undefined)).toBe(false);
    expect(isOwnPendingSource(undefined, undefined)).toBe(false);
  });

  it("refuses a Drive sign-in on a stored data source of another type", () => {
    const stored = { ...dataSource("s3", { bucket_name: "files" }), id: "s3-1" };

    expect(acceptsSignIn(stored, "google_drive")).toBe(false);
  });
});

describe("buildGoogleDriveOAuthUrl", () => {
  const signInLink = () =>
    new URL(buildGoogleDriveOAuthUrl("client-1", "drive-1"));

  it("asks Google only for per-file Drive access and the account email", () => {
    expect(signInLink().searchParams.get("scope")).toBe(
      "https://www.googleapis.com/auth/drive.file https://www.googleapis.com/auth/userinfo.email",
    );
  });

  it("does not pull in permissions granted to other connections", () => {
    expect(signInLink().searchParams.has("include_granted_scopes")).toBe(false);
  });

  it("asks for a sign-in that can be renewed without the user", () => {
    const params = signInLink().searchParams;

    expect(params.get("access_type")).toBe("offline");
    expect(params.get("prompt")).toBe("consent");
    expect(params.get("response_type")).toBe("code");
  });

  it("returns to the shared Google return page with the data source id", () => {
    const params = signInLink().searchParams;

    expect(params.get("client_id")).toBe("client-1");
    expect(params.get("state")).toBe("drive-1");
    expect(params.get("redirect_uri")).toBe(
      "https://app.example.com/gauth/callback",
    );
  });
});

describe("sign-in data source types", () => {
  it("treats Gmail, Office 365 and Google Drive as sign-in types", () => {
    expect(isOAuthSource("gmail")).toBe(true);
    expect(isOAuthSource("o365")).toBe(true);
    expect(isOAuthSource("google_drive")).toBe(true);
  });

  it("treats form-based types and a missing type as not sign-in types", () => {
    expect(isOAuthSource("s3")).toBe(false);
    expect(isOAuthSource("toString")).toBe(false);
    expect(isOAuthSource(undefined)).toBe(false);
  });

  it("names each sign-in type", () => {
    expect(oauthSourceLabel("gmail")).toBe("Gmail");
    expect(oauthSourceLabel("o365")).toBe("Office 365");
    expect(oauthSourceLabel("google_drive")).toBe("Google Drive");
  });
});

describe("offeredSourceTypes", () => {
  const all = ["s3", "gmail", "google_drive", "o365"];

  it("offers Google Drive only with its switch on", () => {
    expect(offeredSourceTypes(all, true)).toEqual(all);
    expect(offeredSourceTypes(all, false)).toEqual(["s3", "gmail", "o365"]);
  });
});

describe("the Google sign-in return page", () => {
  it("names Google Drive for a data source that started a Drive sign-in", () => {
    rememberGoogleSignIn("drive-1", "google_drive");

    expect(googleSignInSourceType("drive-1")).toBe("google_drive");
  });

  it("keeps naming Gmail for a data source with no noted sign-in", () => {
    rememberGoogleSignIn("drive-1", "google_drive");

    expect(googleSignInSourceType("gmail-1")).toBe("gmail");
    expect(googleSignInSourceType(null)).toBe("gmail");
  });
});
