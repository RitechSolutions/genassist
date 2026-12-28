import { CONVERSATION_ALERTS_TYPE } from "@/services/appSettings";

/** Setting types configured on their own pages, never in the generic dialog. */
const OWN_PAGE_TYPES = new Set(["FileManagerSettings", "Security", CONVERSATION_ALERTS_TYPE]);

/** Alerts for scheduled ML runs (GEN-95), offered with the ML redesign switch on. */
export const ML_RUN_ALERTS_TYPE = "MLRunAlerts";

/** The setting types the App Settings dialog offers. */
export function offeredSettingTypes(types: string[], mlRedesign: boolean): string[] {
  return types.filter(
    (type) => !OWN_PAGE_TYPES.has(type) && (mlRedesign || type !== ML_RUN_ALERTS_TYPE),
  );
}
