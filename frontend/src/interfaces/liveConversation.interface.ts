export type ActiveConversation = {
    id: string;
    type: "all" | "call" | "chat";
    status: "in-progress" | "takeover";
    transcript: string | import("./transcript.interface").TranscriptEntry[];
    sentiment: "positive" | "neutral" | "negative";
    timestamp: string;
    in_progress_hostility_score: number;
    duration?: number;
    word_count?: number;
    agent_ratio?: number;
    customer_ratio?: number;
    supervisor_id?: string | null;
    topic?: string;
    negative_reason?: string;
    agent_id?: string | null;
    agent_name?: string | null;
  };
  
  export type ActiveConversationsResponse = {
    total: number;
    conversations: ActiveConversation[];
  };
  
  export type ConversationTranscript = {
    id: string;
    audio: string;
    duration: string;
    metadata: {
      isCall: boolean;
      duration: string;
      title: string;
      topic: string;
    };
    transcript: Array<{
      speaker: string;
      text: string;
      start_time: number;
    }>;
    metrics: {
      sentiment: "positive" | "neutral" | "negative";
      customerSatisfaction: number;
      serviceQuality: number;
      resolutionRate: number;
      speakingRatio: {
        agent: number;
        customer: number;
      };
      tone: string[];
      wordCount: number;
    };
  };
  

/**
 * What the finalize endpoint may say besides the analysis: set when the conversation was
 * closed without an analysis, or when its agent was not found.
 */
export type FinalizeConversationNotes = {
  analysis_skipped?: boolean;
  agent_not_found?: boolean;
  message?: string;
};

export type FinalizeConversationResult = {
  analysisSkipped: boolean;
  agentNotFound: boolean;
  /** The server's note for the user; null when the finalize went as usual. */
  message: string | null;
};
