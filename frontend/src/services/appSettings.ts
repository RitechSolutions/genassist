import { apiRequest } from "@/config/api";
import { AppSetting } from "@/interfaces/app-setting.interface";
import { DynamicFormSchema } from "@/interfaces/dynamicFormSchemas.interface";
import { FileManagerSettings } from "./fileManager";
import { hasPermission } from "./auth";

export const getAllAppSettings = async (): Promise<AppSetting[]> => {
  if (!hasPermission("read:app_settings")) return [];
  try {
    const data = await apiRequest<AppSetting[]>("GET", "app-settings/");
    if (!data) {
      return [];
    }

    if (!Array.isArray(data)) {
      return [];
    }

    return data;
  } catch (error) {
    throw error;
  }
};

export const getAppSetting = async (id: string): Promise<AppSetting | null> => {
  try {
    const data = await apiRequest<AppSetting>("GET", `app-settings/${id}`);
    if (!data) {
      return null;
    }
    return data;
  } catch (error) {
    throw error;
  }
};

export const createAppSetting = async (appSettingData: Partial<AppSetting>): Promise<AppSetting> => {
  try {
    const requestData = {
      name: appSettingData.name,
      type: appSettingData.type,
      values: appSettingData.values,
      description: appSettingData.description,
      is_active: appSettingData.is_active,
    };

    const response = await apiRequest<AppSetting>("POST", "app-settings", requestData);
    if (!response) throw new Error("Failed to create app setting");
    return response;
  } catch (error) {
    throw error;
  }
};

export const updateAppSetting = async (id: string, appSettingData: Partial<AppSetting>): Promise<AppSetting> => {
  try {
    const requestData: Record<string, unknown> = {};

    if (appSettingData.name !== undefined) requestData.name = appSettingData.name;
    if (appSettingData.type !== undefined) requestData.type = appSettingData.type;
    if (appSettingData.values !== undefined) requestData.values = appSettingData.values;
    if (appSettingData.description !== undefined) requestData.description = appSettingData.description;
    if (appSettingData.is_active !== undefined) requestData.is_active = appSettingData.is_active;

    const response = await apiRequest<AppSetting>("PATCH", `app-settings/${id}`, requestData);
    if (!response) {
      throw new Error("Failed to update app setting");
    }
    return response;
  } catch (error) {
    throw error;
  }
};

export const deleteAppSetting = async (id: string): Promise<void> => {
  try {
    await apiRequest("DELETE", `app-settings/${id}`);
  } catch (error) {
    throw error;
  }
};

export interface TestConnectionResult {
  success: boolean;
  message: string;
}

export const testAppSettingConnection = async (
  type: AppSetting["type"],
  values: Record<string, unknown>
): Promise<TestConnectionResult> => {
  return await apiRequest<TestConnectionResult>("POST", "app-settings/test-connection", {
    type,
    values,
  });
};

export const getAppSettingsFormSchemas = async (): Promise<DynamicFormSchema> => {
  try {
    return await apiRequest<DynamicFormSchema>("GET", "/app-settings/form_schemas");
  } catch (error) {
    throw error;
  }
};

export interface SecuritySettings {
  id?: string;
  name: string;
  description?: string;
  type: "Security";
  values: {
    data_residency: string[];
  };
  is_active: number;
}

export const getSecuritySettings = async (): Promise<SecuritySettings | null> => {
  try {
    const all = await getAllAppSettings();
    const row = all.find((s) => s.type === "Security" && s.is_active === 1) ?? all.find((s) => s.type === "Security");
    return row ? (row as unknown as SecuritySettings) : null;
  } catch {
    return null;
  }
};

export const updateSecuritySettings = async (settings: SecuritySettings): Promise<void> => {
  const payload = {
    name: settings.name,
    type: settings.type,
    values: settings.values,
    description: settings.description || "Data residency and security policy settings",
    is_active: settings.is_active,
  };

  if (settings.id) {
    await updateAppSetting(settings.id, payload as unknown as Partial<AppSetting>);
  } else {
    await createAppSetting(payload as unknown as Partial<AppSetting>);
  }
};

export const CONVERSATION_ALERTS_TYPE = "ConversationAlerts";

export type AlertChannel = "slack" | "email";

export interface ConversationAlertSetting {
  id: string;
  is_active: number;
  values: {
    channel: AlertChannel;
    agent_id: string;
    hostility_limit?: number;
    slack_channel?: string;
    email_recipients?: string;
  };
}

export type ConversationAlertSettings = Partial<Record<AlertChannel, ConversationAlertSetting>>;

const newestSetting = (rows: AppSetting[]): AppSetting | undefined =>
  rows.reduce<AppSetting | undefined>(
    (newest, row) => (newest && (newest.updated_at ?? "") >= (row.updated_at ?? "") ? newest : row),
    undefined,
  );

export const getConversationAlertSettings = async (): Promise<ConversationAlertSettings> => {
  const alerts = (await getAllAppSettings()).filter((s) => s.type === CONVERSATION_ALERTS_TYPE);
  const savedFor = (channel: AlertChannel) => {
    const rows = alerts.filter((s) => s.values.channel === channel);
    const row = newestSetting(rows.filter((s) => s.is_active === 1)) ?? newestSetting(rows);
    return row as unknown as ConversationAlertSetting | undefined;
  };
  return { slack: savedFor("slack"), email: savedFor("email") };
};

export const saveConversationAlertSetting = async (
  channel: AlertChannel,
  id: string | undefined,
  alert: Omit<ConversationAlertSetting["values"], "channel">,
): Promise<ConversationAlertSetting> => {
  const values = { ...alert, channel, app_link: window.location.origin };
  const saved = id
    ? await updateAppSetting(id, { values, is_active: 1 })
    : await createAppSetting({
        name: `Hostile chat alerts: ${channel === "slack" ? "Slack" : "Email"}`,
        type: CONVERSATION_ALERTS_TYPE,
        values,
        description: "Alerts for hostile chats",
        is_active: 1,
      });
  return saved as unknown as ConversationAlertSetting;
};

export const disconnectConversationAlert = async (id: string): Promise<ConversationAlertSetting> =>
  (await updateAppSetting(id, { is_active: 0 })) as unknown as ConversationAlertSetting;

export const testConversationAlertConnection = async (
  channel: AlertChannel,
  target: string,
): Promise<TestConnectionResult | null> =>
  apiRequest<TestConnectionResult>("POST", "app-settings/conversation-alerts/test-connection", { channel, target });

export const updateFileManagerSettings = async (settings: FileManagerSettings): Promise<void> => {
  const requestData = {
    name: settings.name,
    type: settings.type,
    values: settings.values,
    description: settings.description || 'File manager settings for the application',
    is_active: settings.is_active,
    id: settings.id,
  };

  if (settings.id) {
    await updateAppSetting(settings.id, requestData as unknown as Partial<AppSetting>);
  } else {
    await createAppSetting(requestData as unknown as Partial<AppSetting>);
  }
};