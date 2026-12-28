import type { FieldValue } from './dynamicFormSchemas.interface';

export interface AppSetting {
  id: string;
  name: string;
  type:
    | "Zendesk"
    | "Salesforce"
    | "WhatsApp"
    | "Gmail"
    | "Microsoft"
    | "Slack"
    | "Jira"
    | "FileManagerSettings"
    | "Security"
    | "MLRunAlerts"
    | "ConversationAlerts"
    | "Other";
  values: Record<string, FieldValue>;
  description?: string;
  is_active: number;
  created_at?: string;
  updated_at?: string;
}
