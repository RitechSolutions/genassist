import { apiRequest } from "@/config/api";
import { buildQueryString } from "@/helpers/analyticsParams";

export interface ToolOptionsScope {
  agent_id?: string;
  from_date?: string;
  to_date?: string;
}

export const fetchToolOptions = async (
  scope: ToolOptionsScope = {},
): Promise<string[]> => {
  const response = await apiRequest<{ tools: string[] }>(
    "GET",
    `conversations/tool-options${buildQueryString(scope)}`,
  );
  return Array.isArray(response?.tools) ? response.tools : [];
};
