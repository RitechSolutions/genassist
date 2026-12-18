import axios from "axios";
import {
  ChatMessage,
  AgentInfoResponse,
  AgentChatLocalesResponse,
  AgentChatLocaleContent,
  FormNodeLocale,
  StartConversationResponse,
  Attachment,
  AgentThinkingConfig,
  AgentWelcomeData,
  FileUploadResponse,
  InProgressPollResponse,
  InProgressPollMessage,
  ReadReceiptState,
  ConversationAvailability,
  StreamEvent,
} from "../types";
import {
  createWebSocket,
  createWebSocketConversationUrl,
  createWebSocketDiagnostic,
} from "../utils/websocket";
import { redactPci } from "../utils/pciRedaction";
import { isGuestTokenExpired } from "../utils/guestToken";
import { measureClockOffsetMs } from "../utils/serverClock";
import {
  ConversationGoneError,
  isConversationFinalizedError,
  isConversationUnavailableError,
  isExpiredPassError,
  markUnreachable,
} from "../utils/conversationErrors";
import { removeStoredConversationData } from "../utils/conversationStorage";
import { createSseParser } from "../utils/sse";

const FINALIZED_CONVERSATION_STATUS = "finalized";
const AVAILABILITY_CHECK_TIMEOUT_MS = 5000;

/** Server times come as ISO strings or epoch seconds; the chat keeps seconds. */
const toEpochSeconds = (value: unknown): number => {
  const time = typeof value === "number" ? value : value ? +new Date(value as string) : Math.floor(Date.now() / 1000);
  return time >= 1e12 ? Math.round(time / 1000) : time;
};

const httpError = (status: number, data: any) =>
  Object.assign(new Error(typeof data?.error === "string" ? data.error : `Request failed with status code ${status}`), {
    response: { status, data },
  });

async function readBody(res: Response): Promise<any> {
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export const GENASSIST_AGENT_METADATA_UPDATED = "genassist_agent_metadata_updated";

export class ChatService {
  private baseUrl: string;
  private websocketUrl: string | undefined;
  private apiKey: string;
  private metadata: Record<string, any> | undefined;
  private conversationId: string | null = null;
  private conversationCreateTime: number | null = null; // Track conversation start time
  private guestToken: string | null = null; // Guest token for authorization
  private clockOffsetMs = 0; // How far the server clock is ahead of this device
  private isFinalized: boolean = false;
  private webSocket: WebSocket | null = null;
  private messageHandler: ((message: ChatMessage) => void) | null = null;
  private streamHandler: ((event: StreamEvent) => void) | null = null;
  private takeoverHandler: (() => void) | null = null;
  private finalizedHandler: (() => void) | null = null;
  private conversationGoneHandler:
    | ((conversationId: string | null, availability: ConversationAvailability) => void)
    | null = null;
  private readStateHandler: ((state: ReadReceiptState) => void) | null = null;
  private messageMetaHandler:
    | ((meta: { client_id?: string; message_id?: string; sequence_number?: number }) => void)
    | null = null;
  private connectionStateHandler:
    | ((state: "connecting" | "connected" | "disconnected") => void)
    | null = null;
  private welcomeDataHandler: ((data: AgentWelcomeData) => void) | null = null;
  private storageKeyBase = "genassist_conversation";
  private possibleQueries: string[] = [];
  private welcomeData: AgentWelcomeData = {};
  private thinkingConfig: AgentThinkingConfig = { phrases: [], delayMs: 1000 };
  private chatInputMetadata: Record<string, unknown> = {};
  // Set from the start response: when true, a Human In The Loop node with "show_on_start"
  // is wired directly after Start, so the widget auto-runs the workflow as the chat opens.
  private triggerStartForm: boolean = false;
  private welcomeObjectUrl: string | null = null; // to revoke on reset
  private tenant: string | undefined;
  private agentId: string | undefined;
  private availableLanguages: string[] | null = null;
  private agentChatLocales: Record<string, AgentChatLocaleContent> | null =
    null;
  private language: string | undefined;
  private useWs: boolean;
  private serverUnavailableMessage: string | undefined;
  private serverUnavailableContactUrl: string | undefined;
  private serverUnavailableContactLabel: string | undefined;
  private usePoll: boolean = false;

  constructor(
    baseUrl: string,
    websocketUrl: string | undefined,
    apiKey: string,
    metadata?: Record<string, any>,
    tenant?: string,
    language?: string,
    useWs: boolean = true,
    usePoll: boolean = false
  ) {
    this.baseUrl = baseUrl.endsWith("/") ? baseUrl.slice(0, -1) : baseUrl;
    this.websocketUrl = websocketUrl;
    this.apiKey = apiKey;
    this.metadata = metadata;
    this.tenant = tenant;
    this.language = language;
    this.useWs = useWs;
    this.usePoll = usePoll;
    // Try to load a saved conversation for this apiKey from localStorage
    this.loadSavedConversation();
  }

  private getStorageKey(): string {
    // Pointer to current conversation metadata for this apiKey
    return `${this.storageKeyBase}:${this.apiKey}`;
  }

  /**
   * Handle conversation finalized: emit special message, call finalized handler, persist state.
   */
  public handleConversationFinalized(): void {
    if (this.messageHandler) {
      const now = Date.now() / 1000;
      const finalizedMessage: ChatMessage = {
        create_time: now,
        start_time: this.conversationCreateTime
          ? now - this.conversationCreateTime
          : 0,
        end_time: this.conversationCreateTime
          ? now - this.conversationCreateTime + 0.01
          : 0.01,
        speaker: "special",
        text: "Conversation Finalized",
        type: "finalized",
      };
      this.messageHandler(finalizedMessage);
    }
    if (this.finalizedHandler) {
      this.finalizedHandler();
    }
    this.isFinalized = true;
    this.saveConversation();
  }

  /**
   * Persist agent_chat_input_metadata to localStorage and dispatch a global event.
   * Any consumer (e.g. config panel) can listen for GENASSIST_AGENT_METADATA_UPDATED
   * or read from localStorage on mount; no need to pass callbacks into the chat.
   */
  private persistAndEmitAgentMetadata(metadata: Record<string, unknown>): void {
    try {
      const key = `genassist_agent_chat_input_metadata:${this.apiKey}`;
      localStorage.setItem(key, JSON.stringify(metadata));
      if (typeof window !== "undefined" && window.dispatchEvent) {
        window.dispatchEvent(
          new CustomEvent(GENASSIST_AGENT_METADATA_UPDATED, {
            detail: { apiKey: this.apiKey, metadata: { ...metadata } },
          })
        );
      }
    } catch {
      // ignore
    }
  }

  /**
   * Set the language for Accept-Language header
   */
  setLanguage(language: string | undefined): void {
    this.language = language;
  }

  /**
   * Update metadata (useful for updating language or other dynamic metadata)
   */
  setMetadata(metadata: Record<string, any> | undefined): void {
    this.metadata = metadata;
  }

  /**
   * Format language code for Accept-Language header
   * Converts simple language codes (e.g., "en", "es") to proper format (e.g., "en-US,en;q=0.9")
   * Follows HTTP Accept-Language header standards
   */
  private formatAcceptLanguage(langCode: string): string {
    if (!langCode) return '';

    // Normalize language code (lowercase, handle common formats)
    const normalized = langCode.toLowerCase().trim();

    // Map common language codes to their full locale format
    const languageMap: Record<string, string> = {
      'en': 'en-US',
      'es': 'es-ES',
      'fr': 'fr-FR',
      'de': 'de-DE',
      'it': 'it-IT',
      'pt': 'pt-PT',
      'ar': 'ar-SA',
      'sq': 'sq-AL',
      'zh': 'zh-CN',
    };

    // Check if the code already has a region (e.g., "en-US", "es-ES")
    const hasRegion = normalized.includes('-');

    // Get the full locale or use the provided code if it already has a region
    const fullLocale = hasRegion ? normalized : (languageMap[normalized] || normalized);

    // Extract base language from the full locale (e.g., "en" from "en-US")
    const fullBaseLang = fullLocale.split('-')[0].toLowerCase();

    // Build Accept-Language header: primary locale, base language with quality, English fallback
    // Format: "locale,base-lang;q=0.9,en;q=0.8"
    const parts: string[] = [fullLocale];

    // fallback
    parts.push(`${fullBaseLang};q=0.9`);

    // Add English as fallback if not already the primary language
    if (fullBaseLang !== 'en') {
      parts.push('en;q=0.8');
    }

    return parts.join(', ');
  }

  /** Headers for conversation requests, using the guest token when there is one. */
  private getHeaders(contentType: string = "application/json"): Record<string, string> {
    return this.buildHeaders(contentType, this.guestToken);
  }

  /** Headers for agent-level lookups, always authorised by the widget key. */
  private getAgentHeaders(): Record<string, string> {
    return this.buildHeaders("application/json", null);
  }

  private buildHeaders(contentType: string, guestToken: string | null): Record<string, string> {
    const headers: Record<string, string> = {
      "Content-Type": contentType,
    };

    // Prefer guest JWT for session calls; omit shared API key once scoped token exists.
    if (guestToken) {
      headers["Authorization"] = `Bearer ${guestToken}`;
    } else {
      headers["x-api-key"] = this.apiKey;
    }

    // Add tenant header if provided
    if (this.tenant) {
      headers["x-tenant-id"] = this.tenant;
    }

    // Add Accept-Language header if language is set
    if (this.language) {
      const acceptLanguage = this.formatAcceptLanguage(this.language);
      if (acceptLanguage) {
        headers["Accept-Language"] = acceptLanguage;
      }
    }

    return headers;
  }

  setMessageHandler(handler: (message: ChatMessage) => void) {
    this.messageHandler = handler;
  }

  setStreamHandler(handler: ((event: StreamEvent) => void) | null) {
    this.streamHandler = handler;
  }

  setTakeoverHandler(handler: () => void) {
    this.takeoverHandler = handler;
  }

  setFinalizedHandler(handler: () => void) {
    this.finalizedHandler = handler;
  }

  /** Called when a request shows the conversation can no longer be continued, so the UI can reset too. */
  setConversationGoneHandler(
    handler: ((conversationId: string | null, availability: ConversationAvailability) => void) | null
  ) {
    this.conversationGoneHandler = handler;
  }

  private handleConversationGone(availability: ConversationAvailability): void {
    const goneConversationId = this.conversationId;
    this.resetChatConversation();
    this.conversationGoneHandler?.(goneConversationId, availability);
  }

  /** Stops a conversation request before it is sent with an expired guest token. */
  private assertGuestTokenUsable(): void {
    if (!this.hasExpiredGuestToken()) return;
    this.handleConversationGone("unavailable");
    throw new ConversationGoneError();
  }

  private handleRefusedConversationRequest(error: unknown, requestConversationId: string | null): void {
    const isForCurrentConversation = requestConversationId === this.conversationId;
    if (!isForCurrentConversation || !isConversationUnavailableError(error)) return;
    this.handleConversationGone(isConversationFinalizedError(error) ? "finalized" : "unavailable");
  }

  /** Send paths restart the chat themselves, so only clear local state when the refusal is for the current chat */
  private resetIfRefusedForCurrent(error: unknown, requestConversationId: string | null): void {
    const isForCurrentConversation = requestConversationId === this.conversationId;
    if (isForCurrentConversation && isConversationUnavailableError(error)) this.resetChatConversation();
  }

  setReadStateHandler(handler: ((state: ReadReceiptState) => void) | null) {
    this.readStateHandler = handler;
  }

  setMessageMetaHandler(
    handler:
      | ((meta: { client_id?: string; message_id?: string; sequence_number?: number }) => void)
      | null
  ) {
    this.messageMetaHandler = handler;
  }

  setConnectionStateHandler(
    handler: (state: "connecting" | "connected" | "disconnected") => void
  ) {
    this.connectionStateHandler = handler;
  }

  setWelcomeDataHandler(handler: ((data: AgentWelcomeData) => void) | null) {
    this.welcomeDataHandler = handler;
  }

  setServerUnavailableConfig(
    message?: string,
    contactUrl?: string,
    contactLabel?: string
  ): void {
    this.serverUnavailableMessage = message;
    this.serverUnavailableContactUrl = contactUrl;
    this.serverUnavailableContactLabel = contactLabel;
  }

  getPossibleQueries(): string[] {
    return this.possibleQueries;
  }

  getWelcomeData(): AgentWelcomeData {
    return this.welcomeData;
  }

  getThinkingConfig(): AgentThinkingConfig {
    return this.thinkingConfig;
  }

  /**
   * Metadata keys/defaults from the workflow's Chat Input node (returned when conversation starts).
   * Used to show workflow-defined metadata in the config panel.
   */
  getChatInputMetadata(): Record<string, unknown> {
    return { ...this.chatInputMetadata };
  }

  /**
   * Whether the widget should auto-run the workflow as the conversation opens to surface
   * a Human In The Loop form wired directly after Start (its "show_on_start" is enabled).
   */
  shouldTriggerStartForm(): boolean {
    return this.triggerStartForm;
  }

  /**
   * Supported languages for the current agent (if provided by the server).
   */
  getAvailableLanguages(): string[] | null {
    return this.availableLanguages ? [...this.availableLanguages] : null;
  }

  /**
   * Fetch agent metadata (e.g. supported languages) without starting a conversation.
   */
  async fetchAgentInfo(): Promise<AgentInfoResponse | null> {
    try {
      const response = await axios.get<AgentInfoResponse>(
        `${this.baseUrl}/api/conversations/in-progress/agent-info`,
        { headers: this.getAgentHeaders() }
      );
      const data = response.data || {};
      const agentId =
        typeof data.agent_id === "string" ? data.agent_id : undefined;
      const rawLanguages = Array.isArray(data.agent_available_languages)
        ? data.agent_available_languages
        : undefined;
      const availableLanguages = rawLanguages
        ? rawLanguages
            .filter((lang) => typeof lang === "string" && lang.trim().length > 0)
            .map((lang) => lang.toLowerCase())
        : undefined;

      if (agentId) {
        this.agentId = agentId;
      }

      if (availableLanguages) {
        this.availableLanguages = availableLanguages;
      }

      return {
        agent_id: agentId,
        agent_available_languages: availableLanguages,
        live_voice_enabled: data.live_voice_enabled === true,
        live_voice_ready: data.live_voice_ready === true,
        greet_on_start: data.greet_on_start === true,
      };
    } catch (_error) {
      return null;
    }
  }

  /**
   * Fetch resolved welcome / FAQ / thinking strings for all agent locales (no conversation required).
   * Request headers include `Accept-Language` from the current {@link setLanguage} value.
   */
  async fetchAgentChatLocales(): Promise<AgentChatLocalesResponse | null> {
    try {
      const response = await axios.get<AgentChatLocalesResponse>(
        `${this.baseUrl}/api/conversations/in-progress/agent-chat-locales`,
        { headers: this.getAgentHeaders() }
      );
      const data = response.data;
      if (data?.locales && typeof data.locales === "object") {
        this.agentChatLocales = data.locales;
      }
      if (Array.isArray(data.agent_available_languages)) {
        this.availableLanguages = data.agent_available_languages
          .filter((lang) => typeof lang === "string" && lang.trim().length > 0)
          .map((lang) => lang.toLowerCase());
      }
      if (typeof data.agent_id === "string") {
        this.agentId = data.agent_id;
      }
      if (
        typeof data.agent_thinking_phrase_delay === "number" &&
        data.agent_thinking_phrase_delay >= 0
      ) {
        this.thinkingConfig.delayMs = Math.max(
          250,
          Math.round(data.agent_thinking_phrase_delay * 1000)
        );
      }
      if (
        data.agent_chat_input_metadata != null &&
        typeof data.agent_chat_input_metadata === "object" &&
        !Array.isArray(data.agent_chat_input_metadata) &&
        Object.keys(this.chatInputMetadata).length === 0
      ) {
        this.chatInputMetadata = { ...data.agent_chat_input_metadata };
        this.persistAndEmitAgentMetadata(this.chatInputMetadata);
      }
      return data;
    } catch (_error) {
      return null;
    }
  }

  /**
   * Apply pre-fetched locale strings for the widget UI without restarting the conversation.
   * Returns current thinking config when a locale bundle was applied, so React state can sync.
   */
  applyLanguageFromLocales(lang: string): {
    thinkingPhrases: string[];
    thinkingDelayMs: number;
  } | null {
    if (!this.agentChatLocales || !lang) {
      return null;
    }
    const code = lang.toLowerCase().split("-")[0];
    const bundle = this.agentChatLocales;
    const slice =
      bundle[code] || bundle["en"] || Object.values(bundle)[0];
    if (!slice) {
      return null;
    }

    if (Array.isArray(slice.possible_queries)) {
      this.possibleQueries = slice.possible_queries.filter(
        (query) => typeof query === "string" && query.trim().length > 0
      );
    }

    this.welcomeData = {
      ...this.welcomeData,
      title: slice.welcome_title ?? this.welcomeData.title ?? null,
      message: slice.welcome_message ?? this.welcomeData.message ?? null,
      inputDisclaimerHtml:
        slice.input_disclaimer_html ?? this.welcomeData.inputDisclaimerHtml ?? null,
      possibleQueries:
        this.possibleQueries.length > 0
          ? this.possibleQueries
          : this.welcomeData.possibleQueries,
    };

    if (Array.isArray(slice.thinking_phrases)) {
      const phrases = slice.thinking_phrases.filter(
        (p) => typeof p === "string" && p.trim().length > 0
      );
      if (phrases.length > 0) {
        this.thinkingConfig = {
          ...this.thinkingConfig,
          phrases,
        };
      }
    }

    if (this.welcomeDataHandler) {
      this.welcomeDataHandler({
        title: this.welcomeData.title ?? null,
        message: this.welcomeData.message ?? null,
        imageUrl: this.welcomeData.imageUrl ?? null,
        possibleQueries: this.possibleQueries,
        inputDisclaimerHtml: this.welcomeData.inputDisclaimerHtml ?? null,
      });
    }

    this.saveConversation();
    return {
      thinkingPhrases: [...this.thinkingConfig.phrases],
      thinkingDelayMs: this.thinkingConfig.delayMs,
    };
  }

  /** HITL form strings from the locale bundle, as `{ lang: { nodeId: slice } }`. */
  getFormNodeLocales(): Record<string, Record<string, FormNodeLocale>> {
    const out: Record<string, Record<string, FormNodeLocale>> = {};
    for (const [code, slice] of Object.entries(this.agentChatLocales || {})) {
      if (slice && slice.nodes && Object.keys(slice.nodes).length > 0) {
        out[code.toLowerCase()] = slice.nodes;
      }
    }
    return out;
  }

  /**
   * Load a saved conversation ID from localStorage
   */
  private loadSavedConversation(): void {
    try {
      let savedConversation = localStorage.getItem(this.getStorageKey());
      // Backward-compat: check old unscoped key if scoped one missing
      if (!savedConversation) {
        savedConversation = localStorage.getItem(this.storageKeyBase);
      }
      if (savedConversation) {
        const {
          conversationId,
          createTime,
          isFinalized,
          possibleQueries,
          welcomeData,
          thinkingConfig,
          agentId,
          guestToken,
          availableLanguages,
          clockOffsetMs,
        } = JSON.parse(savedConversation);
        this.clockOffsetMs = typeof clockOffsetMs === "number" ? clockOffsetMs : 0;
        if (this.isSavedConversationUnusable(guestToken, isFinalized)) {
          this.discardSavedConversation(conversationId);
          return;
        }
        this.conversationId = conversationId;
        this.conversationCreateTime = createTime;
        this.isFinalized = isFinalized || false;
        this.guestToken = guestToken || null;
        this.possibleQueries = Array.isArray(possibleQueries)
          ? possibleQueries
          : [];
        this.welcomeData = welcomeData || {};
        if (!this.welcomeData.possibleQueries) {
          this.welcomeData.possibleQueries = this.possibleQueries;
        }
        this.thinkingConfig = {
          phrases: (thinkingConfig && thinkingConfig.phrases) || [],
          delayMs:
            thinkingConfig && typeof thinkingConfig.delayMs === "number"
              ? thinkingConfig.delayMs
              : 1000,
        };
        this.agentId = agentId;
        if (Array.isArray(availableLanguages)) {
          this.availableLanguages = availableLanguages;
        }
        if (!this.welcomeData.imageUrl && this.agentId) {
          this.fetchWelcomeImage(this.agentId);
        }
        if (this.welcomeDataHandler) {
          this.welcomeDataHandler(this.welcomeData);
        }
      }
    } catch (error) {
      // ignore
    }
  }

  /** A saved conversation that is finalized or whose guest token has expired cannot be continued. */
  private isSavedConversationUnusable(
    guestToken: string | null | undefined,
    isFinalized: boolean | undefined,
  ): boolean {
    const hasExpiredGuestToken =
      Boolean(guestToken) && isGuestTokenExpired(guestToken as string, this.serverNowMs());
    return hasExpiredGuestToken || Boolean(isFinalized);
  }

  private discardSavedConversation(conversationId: string | null): void {
    removeStoredConversationData(this.apiKey, conversationId);
    this.resetChatConversation();
    try {
      localStorage.removeItem(this.storageKeyBase);
    } catch {
      // Storage may be unavailable (privacy mode)
    }
  }

  /**
   * Save the current conversation ID to localStorage
   */
  private saveConversation(): void {
    try {
      if (this.conversationId && this.conversationCreateTime) {
        const conversationData = {
          conversationId: this.conversationId,
          createTime: this.conversationCreateTime,
          isFinalized: this.isFinalized,
          possibleQueries: this.possibleQueries,
          welcomeData: {
            ...this.welcomeData,
            imageUrl:
              this.welcomeObjectUrl &&
              this.welcomeData.imageUrl &&
              this.welcomeData.imageUrl.startsWith("blob:")
                ? null
                : this.welcomeData.imageUrl || null,
          },
          thinkingConfig: this.thinkingConfig,
          agentId: this.agentId,
          guestToken: this.guestToken,
          clockOffsetMs: this.clockOffsetMs,
          availableLanguages: this.availableLanguages,
        };
        localStorage.setItem(this.getStorageKey(), JSON.stringify(conversationData));
      }
    } catch (error) {
      // ignore
    }
  }

  /**
   * Internal handler for takeover events: emits a special message and invokes takeoverHandler.
   * Runs only once per conversation (idempotent).
   */
  private handleTakeover(now?: number): void {
    const t = now ?? Date.now() / 1000;
    if (this.messageHandler) {
      const takeoverMessage: ChatMessage = {
        create_time: t,
        start_time: this.conversationCreateTime ? t - this.conversationCreateTime : 0,
        end_time: this.conversationCreateTime ? t - this.conversationCreateTime + 0.01 : 0.01,
        speaker: "special",
        text: "Supervisor took over",
        type: "takeover",
      };

      this.messageHandler(takeoverMessage);
    }
    if (this.takeoverHandler) {
      this.takeoverHandler();
    }
  }

  /**
   * Reset the current conversation by clearing the ID and websocket
   */
  resetChatConversation(): void {
    // Clear the conversation ID
    this.conversationId = null;
    this.conversationCreateTime = null;
    this.guestToken = null;
    this.clockOffsetMs = 0;
    this.isFinalized = false;

    // Clear possible queries and workflow metadata
    this.possibleQueries = [];
    this.welcomeData = {};
    this.thinkingConfig = { phrases: [], delayMs: 1000 };
    this.chatInputMetadata = {};
    this.triggerStartForm = false;
    if (this.welcomeObjectUrl) {
      try {
        URL.revokeObjectURL(this.welcomeObjectUrl);
      } catch {}
      this.welcomeObjectUrl = null;
    }
    this.agentId = undefined;

    // Remove from local storage
    try {
      localStorage.removeItem(this.getStorageKey());
    } catch (error) {
      // ignore
    }
  }

  /**
   * Check if there's a current conversation
   */
  hasActiveConversation(): boolean {
    return !!this.conversationId;
  }

  /**
   * Get the current conversation ID
   */
  getConversationId(): string | null {
    return this.conversationId;
  }

  getConversationCreateTime(): number | null {
    return this.conversationCreateTime;
  }

  isConversationFinalized(): boolean {
    return this.isFinalized;
  }

  hasExpiredGuestToken(): boolean {
    return this.guestToken !== null && isGuestTokenExpired(this.guestToken, this.serverNowMs());
  }

  /** The current time by the server's clock, so a wrong device clock does not expire a valid pass. */
  private serverNowMs(): number {
    return Date.now() + this.clockOffsetMs;
  }

  /** Whether the conversation can still be continued; asks the server unless the answer is known locally. */
  async checkConversationAvailability(): Promise<ConversationAvailability> {
    const isKnownUnavailable = this.isFinalized || this.hasExpiredGuestToken();
    if (isKnownUnavailable) return "unavailable";
    try {
      const { status } = await this.pollInProgressConversation({
        timeoutMs: AVAILABILITY_CHECK_TIMEOUT_MS,
      });
      return status === FINALIZED_CONVERSATION_STATUS ? "finalized" : "available";
    } catch (error) {
      if (isConversationFinalizedError(error)) return "finalized";
      return isConversationUnavailableError(error) ? "unavailable" : "unknown";
    }
  }

  async startConversation(reCaptchaToken?: string | undefined): Promise<string> {
    try {
      const requestBody: any = {
        messages: [],
        recorded_at: new Date().toISOString(),
        data_source_id: "00000000-0000-0000-0000-000000000000",
      };

      if (reCaptchaToken) {
        requestBody.recaptcha_token = reCaptchaToken;
      }

      if (this.metadata) {
        requestBody.metadata = this.metadata;
      }

      const response = await axios.post<StartConversationResponse>(
        `${this.baseUrl}/api/conversations/in-progress/start`,
        requestBody,
        {
          headers: this.getHeaders(),
        }
      );

      this.conversationId = response.data.conversation_id;
      // Store conversation create time (use from response if available, otherwise current time)
      this.conversationCreateTime = response.data.create_time
        ? response.data.create_time / 1000
        : Date.now() / 1000;
      // Store guest token if provided
      this.guestToken = response.data.guest_token || null;
      this.clockOffsetMs = measureClockOffsetMs(response.data.conversation_id);
      this.isFinalized = false;

      // Store possible queries if available
      if (
        response.data.agent_possible_queries &&
        response.data.agent_possible_queries.length > 0
      ) {
        this.possibleQueries = response.data.agent_possible_queries.filter(
          (query) => typeof query === "string" && query.trim().length > 0
        );
      }

      const anyData: any = response.data as any;
      const agentId: string | undefined = anyData.agent_id;
      this.agentId = agentId;
      const rawLanguages = Array.isArray(anyData.agent_available_languages)
        ? anyData.agent_available_languages
        : undefined;
      if (rawLanguages) {
        this.availableLanguages = rawLanguages
          .filter((lang: any) => typeof lang === "string" && lang.trim().length > 0)
          .map((lang: string) => lang.toLowerCase());
      }
      const rawMeta = anyData.agent_chat_input_metadata;
      if (
        rawMeta != null &&
        typeof rawMeta === 'object' &&
        !Array.isArray(rawMeta)
      ) {
        this.chatInputMetadata = { ...rawMeta };
      } else {
        this.chatInputMetadata = {};
      }
      this.triggerStartForm = anyData.agent_trigger_start_form === true;
      this.persistAndEmitAgentMetadata(this.chatInputMetadata);
      const welcomeTitle: string | undefined = anyData.agent_welcome_title;
      const welcomeImageUrl: string | undefined =
        anyData.agent_welcome_image_url;
      const thinkingPhrases: string[] | undefined =
        anyData.agent_thinking_phrases;
      const thinkingDelaySec: number | undefined =
        anyData.agent_thinking_phrase_delay;
      const inputDisclaimerHtml: string | undefined = anyData.agent_input_disclaimer_html;

      this.welcomeData = {
        title: welcomeTitle || null,
        message: null,
        imageUrl: welcomeImageUrl || null,
        possibleQueries: this.possibleQueries,
        inputDisclaimerHtml: inputDisclaimerHtml ?? null,
      };

      if (Array.isArray(thinkingPhrases) && thinkingPhrases.length > 0) {
        this.thinkingConfig.phrases = thinkingPhrases;
      }
      if (typeof thinkingDelaySec === "number" && thinkingDelaySec >= 0) {
        this.thinkingConfig.delayMs = Math.max(
          250,
          Math.round(thinkingDelaySec * 1000)
        );
      }

      if (!this.welcomeData.imageUrl && agentId) {
        await this.fetchWelcomeImage(agentId);
      }

      // Process agent welcome message if available
      if (response.data.agent_welcome_message && this.messageHandler) {
        const now = Date.now() / 1000;
        const welcomeMessage: ChatMessage = {
          create_time: now,
          start_time: now - this.conversationCreateTime, // Relative to conversation start
          end_time: now - this.conversationCreateTime + 0.01, // Relative to conversation start
          speaker: "agent",
          text: response.data.agent_welcome_message,
        };
        this.welcomeData.message = response.data.agent_welcome_message;
        this.messageHandler(welcomeMessage);
      }

      if (this.welcomeDataHandler) {
        this.welcomeDataHandler(this.welcomeData);
      }

      this.saveConversation();
      return response.data.conversation_id;
    } catch (error: any) {
      if (isExpiredPassError(error)) {
        this.resetChatConversation();
      }
      throw error;
    }
  }

  /**
    * Sends one chat turn and requests an SSE stream. Activity frames go to the stream handler;
    * the saved conversation comes from the `done` frame, or from the JSON body if the backend doesn't stream.
  */
  private async updateConversation(requestBody: unknown): Promise<any> {
    // Browsers that can't read a body as it arrives ask for the plain JSON reply instead.
    const canReadStream = "body" in Response.prototype;
    let res: Response;
    try {
      res = await fetch(`${this.baseUrl}/api/conversations/in-progress/update/${this.conversationId}`, {
        method: "PATCH",
        headers: canReadStream ? { ...this.getHeaders(), Accept: "text/event-stream" } : this.getHeaders(),
        body: JSON.stringify(requestBody),
      });
    } catch (error) {
      // No response at all: offline, DNS, CORS or the server is down.
      throw markUnreachable(error);
    }
    if (!res.ok) throw httpError(res.status, await readBody(res));
    if (!res.body || !(res.headers.get("content-type") || "").includes("text/event-stream")) return readBody(res);

    const reader = res.body.getReader();
    const parse = createSseParser();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      for (const frame of parse(value)) {
        const data = JSON.parse(frame.data);
        if (frame.event === "activity" || frame.event === "delta" || frame.event === "step") {
          this.streamHandler?.({ type: frame.event, ...data });
        }
        else if (frame.event === "error") throw httpError(typeof data.error_code === "number" ? data.error_code : 500, data);
        else if (frame.event === "done") return data.conversation;
      }
    }
    throw new Error("Stream ended before done");
  }

  async sendMessage(
    message: string,
    attachments?: Attachment[],
    extraMetadata?: Record<string, any>,
    reCaptchaToken?: string,
    opts?: { silent?: boolean }
  ): Promise<void> {
    if (!this.conversationId || !this.conversationCreateTime) {
      throw new Error("Conversation not started");
    }
    this.assertGuestTokenUsable();
    const requestConversationId = this.conversationId;

    // Scrub any payment card numbers (PCI) client-side before the text is
    // echoed into the user's bubble or put on the wire. The same redacted
    // value feeds both the optimistic message and the outgoing request body.
    const safeMessage = redactPci(message);

    const now = Date.now() / 1000;
    const chatMessage: ChatMessage = {
      create_time: now,
      start_time: now - this.conversationCreateTime, // Relative to conversation start
      end_time: now - this.conversationCreateTime + 0.01, // Relative to conversation start
      speaker: "customer",
      text: safeMessage,
      attachments: attachments,
      // Correlation id so the server-assigned sequence_number/message_id can be
      // attached to this optimistic bubble once the send round-trips (read receipts).
      client_id: `c_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`,
    };

    // `silent` suppresses the optimistic user bubble — used by the invisible start-form
    // trigger, which must run the workflow without showing or storing a user message.
    if (this.messageHandler && !opts?.silent) {
      this.messageHandler(chatMessage);
    }

    try {
      const requestBody: any = {
        messages: [chatMessage],
        recorded_at: new Date().toISOString(),
      };

      if (reCaptchaToken) {
        requestBody.recaptcha_token = reCaptchaToken;
      }

      // Include metadata
      const mergedMetadata = {
        ...(this.metadata || {}),
        ...(extraMetadata || {}),
      };
      if (Object.keys(mergedMetadata).length > 0) {
        requestBody.metadata = mergedMetadata;
      }

      const responseBody = await this.updateConversation(requestBody);

      // Anchor this optimistic visitor bubble to its server-assigned sequence_number
      // and message_id (the saved copy is the newest 'customer' message in the
      // response). This confirms "Delivered" and gives the sequence the read-receipt
      // logic compares against the supervisor's last-read marker for "Seen".
      if (!opts?.silent && this.messageMetaHandler) {
        try {
          const respMessages = responseBody?.messages;
          if (Array.isArray(respMessages)) {
            let newest: any = null;
            for (const m of respMessages) {
              if (
                m &&
                m.speaker === "customer" &&
                typeof m.sequence_number === "number" &&
                (!newest || m.sequence_number > newest.sequence_number)
              ) {
                newest = m;
              }
            }
            if (newest) {
              this.messageMetaHandler({
                client_id: chatMessage.client_id,
                message_id: newest.id || newest.message_id,
                sequence_number: newest.sequence_number,
              });
            }
          }
        } catch {
          // ignore — receipts are best-effort
        }
      }

      this.showReplyFromResponse(responseBody, requestConversationId);
    } catch (error: any) {
      if (isConversationUnavailableError(error)) {
        this.resetIfRefusedForCurrent(error, requestConversationId);
        throw error;
      }

      // A visitor's own message: the caller marks its bubble as not delivered (with a
      // retry) and shows the right notice, so tag the error with the bubble's id.
      if (!opts?.silent) {
        if (error && typeof error === "object") error.clientId = chatMessage.client_id;
        throw error;
      }

      // Check if this is the agent inactive error
      if (
        error.response &&
        error.response.data &&
        error.response.data.error_key === "AGENT_INACTIVE"
      ) {
        // Create a custom message for the agent inactive error
        if (this.messageHandler) {
          const errorMessage: ChatMessage = {
            create_time: now,
            start_time: now - this.conversationCreateTime,
            end_time: now - this.conversationCreateTime + 0.01,
            speaker: "special",
            text: this.serverUnavailableMessage ?? "The agent is currently offline, please check back later. Thank you!",
            ...(this.serverUnavailableContactUrl && {
              linkUrl: this.serverUnavailableContactUrl,
              linkLabel: this.serverUnavailableContactLabel ?? "Contact support",
            }),
          };
          this.messageHandler(errorMessage);
        }
        // Don't throw the error since we handled it with a message
        return;
      }

      throw error;
    }
  }

  /** A socket only gets the frames sent after it joins its room, so the reply is read from the response as well. */
  private showReplyFromResponse(responseBody: any, requestConversationId: string | null): void {
    // The visitor may have started a new conversation while this one answered
    if (!this.messageHandler || requestConversationId !== this.conversationId) return;
    try {
      const responseData = responseBody || {};

      if (responseData.messages && Array.isArray(responseData.messages)) {
        const newestCustomerSequence = responseData.messages.reduce(
          (newest: number, m: any) =>
            m?.speaker === "customer" && typeof m.sequence_number === "number"
              ? Math.max(newest, m.sequence_number)
              : newest,
          -Infinity,
        );

        // Look for the latest agent message in the response
        for (let i = responseData.messages.length - 1; i >= 0; i--) {
          const messageData = responseData.messages[i];

          if (
            messageData.speaker === "agent" &&
            messageData.text &&
            messageData.create_time !== undefined &&
            messageData.start_time !== undefined &&
            messageData.end_time !== undefined
          ) {
            // Only this turn's reply: a turn the agent did not answer shows nothing
            if (messageData.sequence_number < newestCustomerSequence) break;
            const agentMessage: ChatMessage = {
              create_time: toEpochSeconds(messageData.create_time),
              start_time: this.conversationCreateTime
                ? messageData.start_time - this.conversationCreateTime
                : messageData.start_time,
              end_time: this.conversationCreateTime
                ? messageData.end_time - this.conversationCreateTime
                : messageData.end_time,
              speaker: "agent",
              text: messageData.text,
              message_id: messageData.message_id || messageData.id,
              sequence_number: messageData.sequence_number,
              type: messageData.type,
            };

            // Only process if this is a new message we haven't seen before
            // We can't easily check here, so we'll let the handler manage duplicates
            this.messageHandler(agentMessage);
            break;
          }
        }
      }
    } catch (parseError) {
      console.error("Failed to parse update conversation response:", parseError);
    }
  }

  /**
   * Run the workflow as the conversation opens to surface a Human In The Loop form wired
   * directly after Start (its "show_on_start" is enabled). Sends an empty, invisible
   * trigger message flagged so the backend runs the workflow but neither shows nor stores
   * it — only the resulting form comes back through the normal response/WS path.
   */
  async sendStartFormTrigger(reCaptchaToken?: string): Promise<void> {
    await this.sendMessage(
      "",
      [],
      { start_form_trigger: true },
      reCaptchaToken,
      { silent: true }
    );
  }

  async sendAudioMessage(
    audioBlob: Blob,
    audioFormat: string,
    extraMetadata?: Record<string, any>,
  ): Promise<void> {
    if (!this.conversationId) {
      throw new Error("Conversation not started");
    }
    this.assertGuestTokenUsable();
    const requestConversationId = this.conversationId;

    const now = Date.now() / 1000;
    const chatMessage: ChatMessage = {
      create_time: now,
      start_time: this.conversationCreateTime ? now - this.conversationCreateTime : 0,
      end_time: this.conversationCreateTime ? now - this.conversationCreateTime + 0.01 : 0.01,
      speaker: "customer",
      text: "[Voice message]",
      type: "audio",
      audioObjectUrl: URL.createObjectURL(audioBlob),
      client_id: `c_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`,
    };

    // Show user message in UI immediately
    if (this.messageHandler) {
      this.messageHandler(chatMessage);
    }

    const mergedMetadata = {
      ...(this.metadata || {}),
      ...(extraMetadata || {}),
    };

    const model = {
      messages: [chatMessage],
      metadata: Object.keys(mergedMetadata).length > 0 ? mergedMetadata : {},
    };

    const formData = new FormData();
    formData.append("model", JSON.stringify(model));
    formData.append(
      "audio_file",
      audioBlob,
      `recording.${audioFormat}`,
    );
    formData.append("audio_format", audioFormat);

    try {
      const response = await axios.patch(
        `${this.baseUrl}/api/conversations/in-progress/update/${this.conversationId}`,
        formData,
        {
          headers: this.getHeaders("multipart/form-data"),
        },
      );

      // Anchor the visitor's voice bubble to its server sequence_number for receipts
      // (same as sendMessage — the saved copy is the newest 'customer' message).
      if (this.messageMetaHandler) {
        try {
          const respMessages = (response?.data as any)?.messages;
          if (Array.isArray(respMessages)) {
            let newest: any = null;
            for (const m of respMessages) {
              if (
                m &&
                m.speaker === "customer" &&
                typeof m.sequence_number === "number" &&
                (!newest || m.sequence_number > newest.sequence_number)
              ) {
                newest = m;
              }
            }
            if (newest) {
              this.messageMetaHandler({
                client_id: chatMessage.client_id,
                message_id: newest.id || newest.message_id,
                sequence_number: newest.sequence_number,
              });
            }
          }
        } catch {
          // ignore — receipts are best-effort
        }
      }

      this.showReplyFromResponse(response?.data, requestConversationId);
    } catch (error: any) {
      this.resetIfRefusedForCurrent(error, requestConversationId);
      if (error && typeof error === "object") error.clientId = chatMessage.client_id;
      throw error;
    }
  }

  async uploadFile(chatId: string, file: File): Promise<FileUploadResponse | null> {
    if (!this.conversationId) {
      throw new Error("Conversation not started");
    }
    this.assertGuestTokenUsable();
    const requestConversationId = this.conversationId;

    const formData = new FormData();
    formData.append("chat_id", chatId);
    formData.append("file", file);

    try {
      const response = await axios.post<FileUploadResponse>(
        `${this.baseUrl}/api/genagent/knowledge/upload-chat-file`,
        formData,
        {
          headers: this.getHeaders("multipart/form-data"),
        }
      );

      return response.data as FileUploadResponse;
    } catch (error: any) {
      this.handleRefusedConversationRequest(error, requestConversationId);
      throw error;
    }
  }

  /**
   * Process raw WebSocket message data. Called from useChatWebSocket hook.
   * Handles message, takeover, and finalize events. Ping/pong is handled by the hook.
   */
  processWebSocketMessage(data: Record<string, unknown>): void {
    if (data.type === "ping") return; // Handled by useChatWebSocket (keep-alive)

    if (data.type === "message" && this.messageHandler) {
      const payload = data.payload;
      if (Array.isArray(payload)) {
        const messages = payload as ChatMessage[];
        const adjustedMessages = messages
          .map((msg) => {
            const adjusted = this.adjustMessageTimestamps(msg);
            if (!adjusted.message_id && (msg as any).id) {
              adjusted.message_id = (msg as any).id;
            }
            return adjusted;
          })
          .filter((msg) => msg.speaker !== "customer");
        adjustedMessages.forEach((m) => this.messageHandler!(m));
      } else if (payload && typeof payload === "object") {
        const adjustedMessage = this.adjustMessageTimestamps(
          payload as ChatMessage
        );
        if (!adjustedMessage.message_id && (payload as any).id) {
          adjustedMessage.message_id = (payload as any).id;
        }
        if ((payload as any).audio_format) {
          adjustedMessage.audio_format = (payload as any).audio_format;
        }
        if (adjustedMessage.speaker !== "customer") {
          this.messageHandler(adjustedMessage);
        }
      }
    } else if (data.type === "takeover") {
      this.handleTakeover();
    } else if (data.type === "finalize") {
      this.handleConversationFinalized();
    } else if (data.type === "read") {
      this.handleReadEvent(data.payload);
    }
  }

  /**
   * Handle an inbound "read" event: the other party (a human supervisor, or the
   * visitor as echoed to the dashboard) advanced their read marker. The payload
   * carries the full aggregate read_state, which the UI uses to show Seen.
   */
  private handleReadEvent(payload: unknown): void {
    if (!this.readStateHandler || !payload || typeof payload !== "object") return;
    const readState = (payload as { read_state?: ReadReceiptState }).read_state;
    if (readState && typeof readState === "object") {
      this.readStateHandler(readState);
    }
  }

  /**
   * Report that the visitor has read the conversation up to a message sequence.
   * The backend clamps the sequence to the conversation's true latest message, so
   * a "read everything up to now" sentinel is sufficient even for WS-delivered
   * messages (which omit sequence_number). Best-effort — receipts are non-critical.
   */
  async markRead(lastReadSequence: number): Promise<void> {
    if (!this.conversationId) return;
    if (this.hasExpiredGuestToken()) {
      this.handleConversationGone("unavailable");
      return;
    }
    const requestConversationId = this.conversationId;
    try {
      await axios.patch(
        `${this.baseUrl}/api/conversations/in-progress/mark-read/${this.conversationId}`,
        { last_read_sequence: lastReadSequence },
        { headers: this.getHeaders() }
      );
    } catch (error: any) {
      this.handleRefusedConversationRequest(error, requestConversationId);
      // Swallow otherwise — a failed receipt must never disrupt the chat.
    }
  }

  getGuestToken(): string | null {
    return this.guestToken;
  }

  /** @deprecated WebSocket is now managed by useChatWebSocket hook. No-op. */
  connectWebSocket(): void {
    if (!this.useWs && !this.websocketUrl) {
      console.warn("WebSocket is disabled or URL is not set");
      return;
    }

    if (this.webSocket && this.webSocket instanceof WebSocket) {
      this.webSocket?.close();
    }

    if (!this.conversationId) {
      throw new Error("Conversation ID is required for WebSocket connection");
    }

    if (this.connectionStateHandler) this.connectionStateHandler("connecting");


    // Use guest_token if available, otherwise fall back to api_key
    const authParam = this.guestToken
      ? `access_token=${encodeURIComponent(this.guestToken)}`
      : `api_key=${encodeURIComponent(this.apiKey)}`;

    // Build WebSocket URL with proper authentication
    const wsUrl = createWebSocketConversationUrl(
      this.baseUrl,
      this.websocketUrl,
      this.conversationId,
      authParam,
      this.tenant,
      this.language || "en",
    );

    // Use native browser WebSocket factory
    this.webSocket = createWebSocket(wsUrl);


    this.webSocket.onopen = () => {
      if (this.connectionStateHandler) this.connectionStateHandler("connected");
    };

    this.webSocket.onmessage = (event: MessageEvent) => {
      try {
        const data = JSON.parse(event.data as string);

        // Respond to server-side heartbeat pings
        if (data.type === "ping") {
          if (this.webSocket) {
            this.webSocket.send(JSON.stringify({ type: "pong" }));
            return;
          }
        }

        if (data.type === "message" && this.messageHandler) {
          if (Array.isArray(data.payload)) {
            const messages = data.payload as ChatMessage[];
            // Adjust timestamps to be relative to conversation start
            // Also normalize message_id field (backend might send 'id' instead of 'message_id')
            const adjustedMessages = messages
              .map((msg) => {
                const adjusted = this.adjustMessageTimestamps(msg);
                // Normalize: if backend sends 'id', use it as 'message_id'
                if (!adjusted.message_id && (msg as any).id) {
                  adjusted.message_id = (msg as any).id;
                }
                return adjusted;
              })
              .filter((msg) => msg.speaker !== "customer");
            adjustedMessages.forEach(this.messageHandler);
          } else {
            const adjustedMessage = this.adjustMessageTimestamps(
              data.payload as ChatMessage
            );
            // Normalize: if backend sends 'id', use it as 'message_id'
            if (!adjustedMessage.message_id && (data.payload as any).id) {
              adjustedMessage.message_id = (data.payload as any).id;
            }
            if (adjustedMessage.speaker !== "customer") {
              this.messageHandler(adjustedMessage);
            }
          }
        } else if (data.type === "takeover") {
          this.handleTakeover();
        } else if (data.type === "finalize") {
          this.handleConversationFinalized();
        }
      } catch (error) {
        // ignore
      }
    };

    this.webSocket.onerror = (error: Event) => {
      if (this.connectionStateHandler)
        this.connectionStateHandler("disconnected");

      // Log diagnostic
      const diagnostic = createWebSocketDiagnostic(error, wsUrl);
      console.error(`[GenAssist Chat] ${diagnostic}`);
    };

    this.webSocket.onclose = (event: CloseEvent) => {
      if (this.connectionStateHandler)
        this.connectionStateHandler("disconnected");

      // Log diagnostic
      if (!event.wasClean) {
        const diagnostic = createWebSocketDiagnostic(event, wsUrl);
        console.warn(`[GenAssist Chat] ${diagnostic}`);
      }
    };
  }

  disconnect(): void {
    if (this.webSocket) {
      this.webSocket.close();
      this.webSocket = null;
    }
  }

  private async fetchWelcomeImage(agentId: string): Promise<void> {
    try {
      const imageResponse = await axios.get(
        `${this.baseUrl}/api/genagent/agents/configs/${agentId}/welcome-image`,
        {
          headers: this.getAgentHeaders(),
          responseType: "blob",
        }
      );
      const blobUrl = URL.createObjectURL(imageResponse.data);
      this.welcomeObjectUrl = blobUrl;
      this.welcomeData.imageUrl = blobUrl;
      if (this.welcomeDataHandler) {
        this.welcomeDataHandler(this.welcomeData);
      }
    } catch {
      // The welcome image is optional
    }
  }

  // Add feedback to a specific agent message in the conversation
  async addFeedback(
    messageId: string,
    feedback: "good" | "bad",
    feedback_message?: string
  ): Promise<void> {
    if (!messageId) {
      throw new Error("Message ID is required for feedback");
    }
    this.assertGuestTokenUsable();
    const requestConversationId = this.conversationId;

    try {
      // Use message ID in the URL path, not conversation ID
      const url = `${this.baseUrl}/api/conversations/message/add-feedback/${messageId}`;
      // Body should only contain feedback and feedback_message (no message_id)
      const payload: {
        feedback: "good" | "bad";
        feedback_message?: string;
      } = {
        feedback,
      };

      if (feedback_message) {
        payload.feedback_message = feedback_message;
      }

      await axios.patch(url, payload, {
        headers: this.getHeaders(),
      });

    } catch (error: any) {
      this.handleRefusedConversationRequest(error, requestConversationId);
      console.error('Feedback API call failed:', {
        message: error.message,
        response: error.response?.data,
        status: error.response?.status,
      });
      throw error;
    }
  }

  // Helper method to adjust message timestamps relative to conversation start
  private adjustMessageTimestamps(message: ChatMessage): ChatMessage {
    if (!this.conversationCreateTime) {
      return message;
    }

    return {
      ...message,
      start_time: message.start_time - this.conversationCreateTime,
      end_time: message.end_time - this.conversationCreateTime,
    };
  }

  /** The agent's saved messages, for a socket that may have joined after some of them were sent. */
  async fetchAgentMessages(): Promise<ChatMessage[]> {
    const { pollMessages } = await this.pollInProgressConversation();
    return pollMessages
      .filter((m) => m.speaker === "agent")
      .map((m): ChatMessage => ({
        message_id: m.id,
        create_time: Number(m.create_time),
        start_time: m.start_time,
        end_time: m.end_time,
        speaker: "agent",
        text: m.text,
        type: m.type,
        sequence_number: m.sequence_number,
        feedback: m.feedback,
      }));
  }

  /************ Heartbeat polling ************/
  /**
   * Poll in-progress conversation (heartbeat when WebSocket is disabled).
   * Returns status and messages normalized to ChatMessage[].
   */
  async pollInProgressConversation(options: { timeoutMs?: number } = {}): Promise<{
    status: string;
    pollMessages: InProgressPollMessage[];
    readState: ReadReceiptState | null;
  }> {
    if (!this.conversationId || !this.conversationCreateTime) {
      throw new Error("Conversation not started");
    }
    this.assertGuestTokenUsable();

    const response = await axios.get<InProgressPollResponse>(
      `${this.baseUrl}/api/conversations/in-progress/poll/${this.conversationId}`,
      { headers: this.getHeaders(), timeout: options.timeoutMs }
    );

    const pollMessages = (response.data.messages || []).map((m) =>
      this.normalizePollMessageToChatMessage(m)
    );

    return {
      status: response.data.status,
      pollMessages,
      readState: response.data.read_state ?? null,
    };
  }

  private normalizePollMessageToChatMessage(m: InProgressPollMessage): InProgressPollMessage {
    const createTime = toEpochSeconds(m.create_time);
    const startTime =
      this.conversationCreateTime != null
        ? createTime - this.conversationCreateTime
        : m.start_time;
    const endTime =
      this.conversationCreateTime != null
        ? startTime + (m.end_time - m.start_time) || 0.01
        : m.end_time;
    return {
      id: m.id,
      create_time: createTime,
      start_time: startTime,
      end_time: endTime,
      speaker: m.speaker as "customer" | "agent" | "special",
      text: m.text,
      type: m.type,
      sequence_number: m.sequence_number,
      feedback: m.feedback,
    };
  }

  async notifyTakeoverFromPoll(): Promise<void> {
    // Poll already adds the "Supervisor took over" message from the message list.
    // Only run the handler so UI state updates; do not call handleTakeover() or we duplicate the message.
    if (this.takeoverHandler) {
      this.takeoverHandler();
    }
  }

  async notifyFinalizedFromPoll(): Promise<void> {
    // Poll already adds the "Conversation Finalized" message from the message list.
    // Only update state and run the handler; do not call handleConversationFinalized() or we duplicate the message.
    if (this.finalizedHandler) {
      this.finalizedHandler();
    }
    this.isFinalized = true;
    this.saveConversation();
  }

  /****** End of Heartbeat polling ************/
}
