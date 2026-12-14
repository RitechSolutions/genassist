import { apiRequest, getApiUrl } from "@/config/api";
import { BackendTranscript } from "@/interfaces/transcript.interface";
import { GuardrailEvent } from "@/interfaces/guardrails.interface";
import { UserProfile } from "@/interfaces/user.interface";
import { getAccessToken } from "@/services/auth";

const fetchCurrentUserId = async (): Promise<string | null> => {
  try {
    const userProfile = await apiRequest<UserProfile>("GET", "auth/me", undefined);
    return userProfile?.id;
  } catch (error) {
    return null;
  }
};

const MAX_BACKEND_LIMIT = 100;

export type FetchTranscriptsResult = {
  items: BackendTranscript[];
  total: number;
  page: number;
  page_size: number;
  has_more: boolean;
};

interface PaginatedConversationsResponse {
  items: BackendTranscript[];
  total: number;
  page: number;
  page_size: number;
  has_more: boolean;
}

export interface FetchTranscriptsParams {
  limit?: number;
  skip?: number;
  sentiment?: string;
  hostility_neutral_max?: number;
  hostility_positive_max?: number;
  include_feedback?: boolean;
  conversation_status?: string[];
  conversation_topics?: string[];
  conversation_subtopics?: string[];
  order_by?: string;
  sort_direction?: string;
  agent_id?: string;
  operator_id?: string;
  workflow_id?: string;
  customer_satisfaction_min?: number;
  customer_satisfaction_max?: number;
  quality_of_service_min?: number;
  quality_of_service_max?: number;
  resolution_rate_min?: number;
  resolution_rate_max?: number;
  efficiency_min?: number;
  efficiency_max?: number;
  id_suffix?: string;
  custom_attributes?: Record<string, string>;
  search?: string;
}

export const fetchTranscripts = async (
  params: FetchTranscriptsParams & {
    scoreFilters?: Record<string, number | undefined>;
    from_date?: string;
    to_date?: string;
    exclude_empty?: boolean;
    replyFilters?: Record<string, string | null>;
  } = {},
): Promise<FetchTranscriptsResult> => {
  try {
    const {
      limit, skip, sentiment, hostility_neutral_max, hostility_positive_max,
      include_feedback, conversation_status, conversation_topics, conversation_subtopics, order_by, sort_direction,
      agent_id, operator_id, workflow_id, scoreFilters, from_date, to_date, exclude_empty, id_suffix,
      custom_attributes, search, replyFilters,
    } = params;

    let url = "conversations/";

    // Clamp limit to backend maximum
    const safeLimit =
      typeof limit === "number" && limit > 0
        ? Math.min(limit, MAX_BACKEND_LIMIT)
        : 20;

    const queryParams = new URLSearchParams();
    if (skip) queryParams.append("skip", String(skip));
    queryParams.append("limit", String(safeLimit));
    if (sentiment && sentiment !== "all") queryParams.append("sentiment", sentiment);
    if (hostility_neutral_max !== undefined)
      queryParams.append("hostility_neutral_max", String(hostility_neutral_max));
    if (hostility_positive_max !== undefined)
      queryParams.append("hostility_positive_max", String(hostility_positive_max));
    if (typeof include_feedback === "boolean")
      queryParams.append("include_feedback", String(include_feedback));
    if (conversation_status && conversation_status.length > 0) {
      conversation_status.forEach((status) => {
        queryParams.append("conversation_status", status);
      });
    }
    conversation_topics?.forEach((topic) => queryParams.append("conversation_topics", topic));
    conversation_subtopics?.forEach((subtopic) =>
      queryParams.append("conversation_subtopics", subtopic),
    );
    if (order_by) queryParams.append("order_by", order_by);
    if (sort_direction) queryParams.append("sort_direction", sort_direction);
    if (agent_id) queryParams.append("agent_id", agent_id);
    if (operator_id) queryParams.append("operator_id", operator_id);
    if (workflow_id) queryParams.append("workflow_id", workflow_id);
    if (from_date) queryParams.append("from_date", from_date);
    if (to_date) queryParams.append("to_date", to_date);
    if (exclude_empty) queryParams.append("exclude_empty", "true");
    if (id_suffix) queryParams.append("id_suffix", id_suffix);
    if (search) queryParams.append("search", search);
    if (scoreFilters) {
      Object.entries(scoreFilters).forEach(([key, val]) => {
        if (val !== undefined) queryParams.append(key, String(val));
      });
    }
    if (replyFilters) {
      Object.entries(replyFilters).forEach(([key, val]) => {
        if (val !== null) queryParams.append(key, val);
      });
    }
    if (custom_attributes && Object.keys(custom_attributes).length > 0) {
      queryParams.append("custom_attributes", JSON.stringify(custom_attributes));
    }

    if (queryParams.toString()) {
      url += `?${queryParams.toString()}`;
    }

    const response = await apiRequest<PaginatedConversationsResponse>(
      "GET",
      url,
      undefined
    );

    if (!response) {
      return { items: [], total: 0, page: 1, page_size: safeLimit, has_more: false };
    }

    return {
      items: response.items || [],
      total: response.total || 0,
      page: response.page || 1,
      page_size: response.page_size || safeLimit,
      has_more: response.has_more || false,
    };
  } catch (error) {
    return { items: [], total: 0, page: 1, page_size: 20, has_more: false };
  }
};

export const fetchConversationById = async (
  id: string
): Promise<BackendTranscript | null> => {
  try {
    const data = await apiRequest<BackendTranscript>(
      "GET",
      `conversations/${id}?include_messages=true`,
      undefined
    );
    return data ?? null;
  } catch {
    return null;
  }
};

export const fetchTranscript = async (
  id: string
): Promise<BackendTranscript | null> => {
  try {
    const data = await apiRequest<BackendTranscript>(
      "GET",
      `audio/recordings/${id}`,
      undefined
    );
    if (!data) return null;

    return data;
  } catch (error) {
    return null;
  }
};

export const getAudioUrl = async (recordingId: string): Promise<string> => {
  const baseURL = await getApiUrl();
  const url     = `${baseURL}audio/files/${recordingId}`;
  const token   = getAccessToken();

  if (!token) {
    throw new Error("Not authenticated—no access token found");
  }

  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
  };

  const tenantId = localStorage.getItem("tenant_id");
  if (tenantId) {
    headers["x-tenant-id"] = tenantId;
  }

  const res = await fetch(url, { headers });

  if (!res.ok) {
    throw new Error(`Audio fetch failed (${res.status})`);
  }

  const blob = await res.blob();
  return URL.createObjectURL(blob);
};

export const getMessageAudioUrl = async (
  conversationId: string,
  messageId: string
): Promise<string> => {
  const baseURL = await getApiUrl();
  const url = `${baseURL}conversations/${conversationId}/messages/${messageId}/audio`;
  const token = getAccessToken();

  if (!token) {
    throw new Error("Not authenticated—no access token found");
  }

  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
  };

  const tenantId = localStorage.getItem("tenant_id");
  if (tenantId) {
    headers["x-tenant-id"] = tenantId;
  }

  const res = await fetch(url, { headers });

  if (!res.ok) {
    throw new Error(`Audio fetch failed (${res.status})`);
  }

  const blob = await res.blob();
  return URL.createObjectURL(blob);
};

export interface ConversationFeedback {
  feedback: "good" | "bad";
  feedback_message: string;
  feedback_user_id: string;
  feedback_timestamp: string;
}

export const submitMessageFeedback = async (
  messageId: string,
  feedback?: "good" | "bad",
  feedbackMessage?: string
): Promise<boolean> => {
  try {
    // Omit `feedback` for comment-only updates (keep the existing rating), and
    // omit `feedback_message` for rating-only updates (keep the existing comment).
    const payload: Record<string, unknown> = {
      message_id: messageId,
    };
    if (feedback) payload.feedback = feedback;
    if (feedbackMessage !== undefined) payload.feedback_message = feedbackMessage;

    await apiRequest(
      "PATCH",
      `/conversations/message/add-feedback/${messageId}`,
      payload
    );
    return true;
  } catch (e) {
    return false;
  }
};

export const submitConversationFeedback = async (
  conversationId: string,
  feedback: "good" | "bad",
  feedbackMessage: string
): Promise<boolean> => {
  try {
    const userId = await fetchCurrentUserId();
    if (!userId) {
      throw new Error("Unable to get current user ID");
    }

    const feedbackEntry = {
      feedback,
      feedback_message: feedbackMessage,
      feedback_user_id: userId,
      feedback_timestamp: new Date().toISOString(),
    };

    await apiRequest(
      "PATCH",
      `/conversations/feedback/${conversationId}`,
      feedbackEntry
    );

    return true;
  } catch (error) {
    return false;
  }
};

export interface AgentResponseLog
  extends Pick<
    AgentResponseLogSummary,
    "input_tokens" | "output_tokens" | "total_tokens" | "cost_usd" | "status" | "failed_steps" | "tool_calls"
  > {
  id: string;
  conversation_id: string;
  transcript_message_id: string;
  raw_response: string;
  logged_at: string | null;
}

export const fetchAgentResponseLog = async (
  messageId: string
): Promise<AgentResponseLog | null> => {
  try {
    const data = await apiRequest<AgentResponseLog>(
      "GET",
      `/conversations/message/agent-response-log/${messageId}`,
      undefined
    );
    if (!data) {
      return null;
    }
    return data;
  } catch (error) {
    return null;
  }
};

export interface AgentResponseLogSummary {
  transcript_message_id: string;
  input_tokens: number | null;
  output_tokens: number | null;
  total_tokens: number | null;
  cost_usd: number | null;
  status: string | null;
  response_time_ms: number | null;
  step_count: number | null;
  slowest_step: { name: string; ms: number } | null;
  failed_steps: string[] | null;
  tool_calls: { name: string; status: string | null }[] | null;
  knowledge_articles: number | null;
}

export const fetchAgentResponseLogsByConversation = async (
  conversationId: string
): Promise<AgentResponseLogSummary[]> => {
  const data = await apiRequest<AgentResponseLogSummary[]>(
    "GET",
    `/conversations/${conversationId}/agent-response-logs`,
    undefined
  );
  if (!Array.isArray(data)) throw new Error("Couldn't load reply details");
  return data;
};

export const fetchGuardrailEventsByConversation = async (
  conversationId: string
): Promise<GuardrailEvent[]> => {
  try {
    const data = await apiRequest<GuardrailEvent[]>(
      "GET",
      `/conversations/${conversationId}/guardrail-events`,
      undefined
    );
    return data ?? [];
  } catch (error) {
    return [];
  }
};
