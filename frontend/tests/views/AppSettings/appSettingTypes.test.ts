import { describe, expect, it } from "vitest";
import { offeredSettingTypes } from "@/views/AppSettings/components/appSettingTypes";

describe("offeredSettingTypes (GEN-95)", () => {
  const all = ["Slack", "SMTP", "MLRunAlerts", "FileManagerSettings", "Security"];

  it("offers ML Run Alerts only with the ML redesign switch on", () => {
    expect(offeredSettingTypes(all, true)).toEqual(["Slack", "SMTP", "MLRunAlerts"]);
    expect(offeredSettingTypes(all, false)).toEqual(["Slack", "SMTP"]);
  });
});
