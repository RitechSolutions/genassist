import { describe, expect, it } from "vitest";
import {
  canSubmit,
  recipientError,
  rowStatus,
  testCovers,
  type AlertTest,
} from "@/views/Settings/helpers/chatAlerts";

const passed = (to: string): AlertTest => ({ to, state: "ok", message: "Connection successful." });

describe("canSubmit", () => {
  const connecting = { channel: "slack", connected: false, savedTo: "", to: "#alerts" } as const;
  const saved = { channel: "slack", connected: true, savedTo: "#alerts", to: "#alerts" } as const;

  it("lets a new channel connect only on its own passed test", () => {
    expect(canSubmit({ ...connecting, test: undefined })).toBe(false);
    expect(canSubmit({ ...connecting, test: { to: "#alerts", state: "running" } })).toBe(false);
    expect(canSubmit({ ...connecting, test: { to: "#alerts", state: "failed" } })).toBe(false);
    expect(canSubmit({ ...connecting, test: passed("#alerts") })).toBe(true);
    expect(canSubmit({ ...connecting, to: " #alerts ", test: passed("#alerts") })).toBe(true);
    expect(canSubmit({ ...connecting, to: "#other", test: passed("#alerts") })).toBe(false);
  });

  it("asks for a new test when a kept channel is connected again", () => {
    expect(canSubmit({ ...saved, connected: false, test: undefined })).toBe(false);
  });

  it("saves other changes whatever the test says, and a new Slack channel only once it passed", () => {
    expect(canSubmit({ ...saved, test: undefined })).toBe(true);
    expect(canSubmit({ ...saved, test: { to: "#alerts", state: "failed" } })).toBe(true);
    expect(canSubmit({ ...saved, to: "#other", test: passed("#alerts") })).toBe(false);
    expect(canSubmit({ ...saved, to: "#other", test: passed("#other") })).toBe(true);
  });

  it("keeps an email test when the recipients change", () => {
    const email = { channel: "email", savedTo: "a@example.com", to: "b@example.com" } as const;
    expect(canSubmit({ ...email, connected: true, test: undefined })).toBe(true);
    expect(canSubmit({ ...email, connected: false, test: passed("a@example.com") })).toBe(true);
    expect(canSubmit({ ...email, connected: false, test: undefined })).toBe(false);
  });
});

it("shows a Slack answer only beside the channel it was asked about", () => {
  expect(testCovers("slack", passed("#alerts"), " #alerts ")).toBe(true);
  expect(testCovers("slack", passed("#alerts"), "#other")).toBe(false);
  expect(testCovers("email", passed("a@example.com"), "b@example.com")).toBe(true);
  expect(testCovers("email", undefined, "a@example.com")).toBe(false);
});

it("names the recipient that is not an address", () => {
  expect(recipientError("lead@example.com; lead at example")).toBe('"lead at example" is not a valid email address.');
  expect(recipientError(" , ")).toBe("Add at least one email address.");
  expect(recipientError("lead@example.com, support@example.com")).toBeUndefined();
});

it("never calls a row with a deleted agent connected", () => {
  expect(rowStatus({ agentGone: true, check: passed("#alerts") })).toBe("attention");
  expect(rowStatus({ agentGone: false, check: { to: "#alerts", state: "failed" } })).toBe("attention");
  expect(rowStatus({ agentGone: false, check: { to: "#alerts", state: "running" } })).toBe("checking");
  expect(rowStatus({ agentGone: false, check: passed("#alerts") })).toBe("connected");
});
