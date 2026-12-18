import { useState, useEffect, useCallback, useRef, useMemo } from "react";
import { ChatService } from "../services/chatService";
import { useChatWebSocket, type ConnectionState } from "./useChatWebSocket";
import { useVisibilityReturn } from "./useVisibilityReturn";
import {
  ChatMessage,
  Attachment,
  MessageFeedback,
  InProgressPollMessage,
  FormNodeLocale,
  ReadReceiptState,
  SendMessageOutcome,
  ConversationAvailability,
  StreamEvent,
  StreamingReply,
} from "../types";
import {
  ConversationGoneError,
  classifySendFailure,
  isConversationFinalizedError,
  isConversationUnavailableError,
} from "../utils/conversationErrors";
import { canRetrySend, markSendFailed, withoutFailedSend } from "../utils/sendFailure";
import { createSingleFlight } from "../utils/singleFlight";
import {
  buildMessagesStorageKey,
  buildReadStateStorageKey,
  removeStoredConversationData,
} from "../utils/conversationStorage";
import { readUuidV7TimeMs } from "../utils/serverClock";

/**
 * Merge two read-state snapshots, keeping the furthest (monotonic) marker per role
 * so an out-of-order WS/poll update can never move a reader's "Seen" backwards.
 */
export function mergeReadState(
  prev: ReadReceiptState | null,
  next: ReadReceiptState | null | undefined
): ReadReceiptState | null {
  if (!next) return prev;
  if (!prev) return next;
  const higher = (a?: number | null, b?: number | null): number | null => {
    if (a == null) return b ?? null;
    if (b == null) return a;
    return Math.max(a, b);
  };
  const atFor = (
    prevSeq?: number | null,
    prevAt?: string | null,
    nextSeq?: number | null,
    nextAt?: string | null
  ): string | null => {
    if (nextSeq == null) return prevAt ?? null;
    if (prevSeq == null) return nextAt ?? null;
    return nextSeq >= prevSeq ? (nextAt ?? prevAt ?? null) : (prevAt ?? null);
  };
  const supervisorNextWins =
    (next.supervisor_last_read_sequence ?? -1) >=
    (prev.supervisor_last_read_sequence ?? -1);
  return {
    customer_last_read_sequence: higher(
      prev.customer_last_read_sequence,
      next.customer_last_read_sequence
    ),
    customer_last_read_at: atFor(
      prev.customer_last_read_sequence,
      prev.customer_last_read_at,
      next.customer_last_read_sequence,
      next.customer_last_read_at
    ),
    supervisor_last_read_sequence: higher(
      prev.supervisor_last_read_sequence,
      next.supervisor_last_read_sequence
    ),
    supervisor_last_read_at: atFor(
      prev.supervisor_last_read_sequence,
      prev.supervisor_last_read_at,
      next.supervisor_last_read_sequence,
      next.supervisor_last_read_at
    ),
    supervisor_user_id: supervisorNextWins
      ? next.supervisor_user_id ?? prev.supervisor_user_id ?? null
      : prev.supervisor_user_id ?? null,
  };
}

export const HEARTBEAT_INITIAL_INTERVAL_MS = 2000;
export const HEARTBEAT_INTERVAL_STEP_MS = 5000;
export const HEARTBEAT_MAX_INTERVAL_MS = 30000;

/**
 * Next heartbeat poll interval after a successful poll: ramps up by
 * HEARTBEAT_INTERVAL_STEP_MS each time, capped at HEARTBEAT_MAX_INTERVAL_MS, so an
 * idle open tab backs off instead of polling (and logging) at a flat cadence forever.
 */
export function getNextHeartbeatInterval(currentIntervalMs: number | undefined): number {
  return Math.min(
    (currentIntervalMs || HEARTBEAT_INITIAL_INTERVAL_MS) + HEARTBEAT_INTERVAL_STEP_MS,
    HEARTBEAT_MAX_INTERVAL_MS,
  );
}

/** Minimum time between availability checks triggered by the visitor returning to the chat. */
export const RETURN_CHECK_MIN_INTERVAL_MS = 60 * 1000;
/** A message sent after this long without confirmed activity first checks the conversation is still open. */
export const QUIET_CONVERSATION_RECHECK_MS = 5 * 60 * 1000;

/** Stored history of a restored conversation plus messages sent while it was being checked. */
export function mergeRestoredMessages(stored: ChatMessage[], current: ChatMessage[]): ChatMessage[] {
  const isAlreadyStored = (message: ChatMessage) =>
    stored.some(
      (storedMessage) =>
        (Boolean(message.message_id) && storedMessage.message_id === message.message_id) ||
        (Boolean(message.client_id) && storedMessage.client_id === message.client_id),
    );
  return [...stored, ...current.filter((message) => !isAlreadyStored(message))];
}

/** When the server created a message: the time in its id, else its time on this device moved to the server clock. */
const serverTimeMs = (message: ChatMessage, clockOffsetMs: number): number =>
  (message.message_id ? readUuidV7TimeMs(message.message_id) : null) ?? message.create_time * 1000 + clockOffsetMs;

/** Appends the saved messages that are newer than every message the chat shows. */
export function mergeMissingMessages(shown: ChatMessage[], saved: ChatMessage[], clockOffsetMs = 0): ChatMessage[] {
  const newestShownMs = shown.reduce((newest, message) => {
    const time = serverTimeMs(message, clockOffsetMs);
    return Number.isFinite(time) ? Math.max(newest, time) : newest;
  }, -Infinity);
  // Nothing to compare with, as when the stored history is lost
  if (newestShownMs === -Infinity) return shown;
  const shownIds = new Set(shown.map((message) => message.message_id).filter(Boolean));
  // Older ones are left out: without the stored history they would show without the visitor's messages
  const missing = saved.filter(
    (message) =>
      message.message_id &&
      !shownIds.has(message.message_id) &&
      serverTimeMs(message, clockOffsetMs) > newestShownMs,
  );
  return missing.length > 0 ? [...shown, ...missing] : shown;
}

/**
 * Adds a stream frame to the reply. A tool `start` clears the text so far,
 * since text before a tool call is scratch, not the answer.
 */
export function applyStreamEvent(
  prev: StreamingReply | null,
  event: StreamEvent,
  nowSeconds: number = Date.now() / 1000,
): StreamingReply {
  const base = prev ?? { text: "", callId: null, running: [], createTime: nowSeconds };
  if (event.type === "delta") {
    const sameCall = base.callId === event.call_id;
    return { ...base, callId: event.call_id, text: (sameCall ? base.text : "") + event.text };
  }
  // Narrated steps are for hosts that render them (the workflow builder); the widget keeps its activity view.
  if (event.type !== "activity") return base;
  if (event.phase === "start") return { ...base, text: "", callId: null, running: [...base.running, event.kind] };
  const index = base.running.lastIndexOf(event.kind);
  return index < 0 ? base : { ...base, running: base.running.filter((_, i) => i !== index) };
}

/** True when the availability check says the conversation can no longer be continued. */
export function isConversationGone(availability: ConversationAvailability): boolean {
  return availability === "finalized" || availability === "unavailable";
}

/** Reports an error to the host unless the chat service already recovered by resetting a gone conversation. */
export function reportUnlessConversationGone(error: unknown, onError?: (error: Error) => void): void {
  if (isConversationUnavailableError(error)) return;
  onError?.(error as Error);
}

/** True when at least `thresholdMs` has passed since the conversation was last confirmed open. */
export function hasBeenQuietFor(
  lastConfirmedOpenAtMs: number,
  thresholdMs: number,
  nowMs: number = Date.now(),
): boolean {
  return nowMs - lastConfirmedOpenAtMs >= thresholdMs;
}

export interface UseChatProps {
  baseUrl: string;
  websocketUrl?: string;
  apiKey: string;
  tenant?: string | undefined;
  metadata?: Record<string, any>;
  // If false, the chat runs in HTTP-only mode (no WebSocket connection).
  useWs?: boolean;
  usePoll?: boolean;
  language?: string;
  onError?: (error: Error) => void;
  onTakeover?: () => void;
  onFinalize?: () => void;
  serverUnavailableMessage?: string; // Custom message when server is down
  serverUnavailableContactUrl?: string; // Optional URL for contact/support
  serverUnavailableContactLabel?: string; // Label for the contact link
  onConfigLoaded?: (props: { chatInputMetadata?: Record<string, any> }) => void; // Callback for when the chat input metadata is loaded
}

const DEFAULT_SERVER_UNAVAILABLE_MESSAGE =
  "The service is temporarily unavailable. Please try again later.";
const DEFAULT_SERVER_UNAVAILABLE_CONTACT_LABEL = "Contact support";
const DEFAULT_AGENT_INACTIVE_MESSAGE =
  "The agent is currently offline, please check back later. Thank you!";
/** English fallback; the chat shows the translated `sendFailure.replyFailed` text. */
const DEFAULT_REPLY_FAILED_MESSAGE =
  "Something went wrong while answering your message. Please try again.";

function isNetworkOrServerError(error: any): boolean {
  // No response = network error
  if (!error.response) {
    const code = error?.code;
    if (
      code === "ERR_NETWORK" ||
      code === "ECONNREFUSED" ||
      code === "ETIMEDOUT" ||
      code === "ERR_CONNECTION_REFUSED"
    )
      return true;
    return true; // any request error without response is treated as server/network issue
  }
  const status = error.response?.status;
  return typeof status === "number" && status >= 500;
}

export const useChat = ({
  baseUrl,
  websocketUrl,
  apiKey,
  tenant,
  metadata,
  useWs = true,
  usePoll = false,
  language,
  onError,
  onTakeover,
  onFinalize,
  serverUnavailableMessage,
  serverUnavailableContactUrl,
  serverUnavailableContactLabel,
  onConfigLoaded,
}: UseChatProps) => {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const messagesRef = useRef<ChatMessage[]>(messages);
  messagesRef.current = messages;
  // Recordings of voice messages that failed to send, so Retry can resend them. In
  // memory only: after a reload a failed voice message has nothing to resend.
  const failedRecordingsRef = useRef(new Map<string, { blob: Blob; format: string }>());
  // The files of a failed text send, by client id: Retry resends their uploads, but when the
  // conversation has to be restarted first those uploads belong to the old conversation and
  // the files must go back in the composer to be uploaded again.
  const failedSendFilesRef = useRef(new Map<string, File[]>());
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [preloadedAttachments, setPreloadedAttachments] = useState<
    Attachment[]
  >([]);
  const [connectionState, setConnectionState] = useState<
    "connecting" | "connected" | "disconnected"
  >("disconnected");
  const [isAgentTyping, setIsAgentTyping] = useState<boolean>(false);
  const [streaming, setStreaming] = useState<StreamingReply | null>(null);
  const chatServiceRef = useRef<ChatService | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [guestToken, setGuestToken] = useState<string | null>(null);
  const [possibleQueries, setPossibleQueries] = useState<string[]>([]);
  const [welcomeTitle, setWelcomeTitle] = useState<string | null>(null);
  const [welcomeImageUrl, setWelcomeImageUrl] = useState<string | null>(null);
  const [welcomeMessage, setWelcomeMessage] = useState<string | null>(null);
  const [inputDisclaimerHtml, setInputDisclaimerHtml] = useState<string | null>(null);
  const [thinkingPhrases, setThinkingPhrases] = useState<string[]>([]);
  const [thinkingDelayMs, setThinkingDelayMs] = useState<number>(1000);
  // HITL form strings per locale ({ lang: { nodeId: slice } }) for live form re-localization.
  const [formNodeLocales, setFormNodeLocales] = useState<
    Record<string, Record<string, FormNodeLocale>>
  >({});
  const [agentId, setAgentId] = useState<string | null>(null);
  const [agentLiveVoiceEnabled, setAgentLiveVoiceEnabled] = useState<boolean>(false);
  const [agentLiveVoiceReady, setAgentLiveVoiceReady] = useState<boolean>(false);
  const [agentGreetOnStart, setAgentGreetOnStart] = useState<boolean>(false);
  const [availableLanguages, setAvailableLanguages] = useState<string[] | null>(
    null,
  );
  const [chatInputMetadata, setChatInputMetadata] = useState<
    Record<string, unknown>
  >({});
  const [shouldTriggerStartForm, setShouldTriggerStartForm] = useState<boolean>(false);
  const [isTakenOver, setIsTakenOver] = useState<boolean>(false);
  const [isFinalized, setIsFinalized] = useState<boolean>(false);
  const [readState, setReadState] = useState<ReadReceiptState | null>(null);
  // True while a saved conversation is being checked with the server before it is shown.
  const [isRestoringConversation, setIsRestoringConversation] = useState<boolean>(false);
  const isRestoringRef = useRef<boolean>(false);
  const restoreInFlightRef = useRef<Promise<void> | null>(null);
  const justRestoredConversationIdRef = useRef<string | null>(null);
  const runOpenCheckOnce = useRef(createSingleFlight<boolean>()).current;
  const runRestartOnce = useRef(createSingleFlight<void>()).current;
  const lastConfirmedOpenAtRef = useRef<number>(0);
  const markConfirmedOpenIfAvailable = useCallback((availability: ConversationAvailability) => {
    if (availability === "available") lastConfirmedOpenAtRef.current = Date.now();
  }, []);

  const languageRef = useRef(language);
  languageRef.current = language;

  // Unified WebSocket connection (reconnect, keep-alive)
  const onWsMessage = useCallback((data: Record<string, unknown>) => {
    chatServiceRef.current?.processWebSocketMessage(data);
  }, []);

  // A socket only gets the frames sent after it joins its room
  const addMissedAgentMessages = useCallback(async () => {
    const service = chatServiceRef.current;
    const joinedConversationId = service?.getConversationId();
    if (!service || !joinedConversationId) return;
    try {
      const saved = await service.fetchAgentMessages();
      const isSameConversation =
        service === chatServiceRef.current && service.getConversationId() === joinedConversationId;
      if (isSameConversation) setMessages((shown) => mergeMissingMessages(shown, saved, service.getClockOffsetMs()));
    } catch {
      // Best effort: the socket still delivers what is sent from now on
    }
  }, []);

  const onWsConnectionState = useCallback(
    (state: ConnectionState) => {
      setConnectionState(state);
      if (state === "connected") void addMissedAgentMessages();
    },
    [addMissedAgentMessages],
  );

  useChatWebSocket({
    baseUrl,
    websocketUrl,
    apiKey,
    tenant,
    conversationId,
    guestToken,
    useWs: useWs ?? true,
    language,
    onMessage: onWsMessage,
    onConnectionState: onWsConnectionState,
    reconnect: true,
    isGuestTokenExpired: () => chatServiceRef.current?.hasExpiredGuestToken() ?? false,
    onGuestTokenExpired: () =>
      conversationGoneRef.current(chatServiceRef.current?.getConversationId() ?? null, "unavailable"),
  });

  // Messages storage key, scoped by apiKey and conversation id
  const buildMessagesKey = useCallback(
    (apiKeyVal: string, convId: string | null) => buildMessagesStorageKey(apiKeyVal, convId),
    [],
  );

  // Scoped read-receipt state key, so Seen/Delivered survive reloads (WS mode has
  // no read_state backfill on connect — the last known state is restored here).
  const buildReadStateKey = useCallback(
    (apiKeyVal: string, convId: string | null) => buildReadStateStorageKey(apiKeyVal, convId),
    [],
  );

  const validateMessages = useCallback(
    (messages: ChatMessage[]) => {
      const hasTakeOverMsg = messages.some((m) => m?.type === "takeover");
      const hasFinalizedMsg = messages.some((m) => m?.type === "finalized");
      setIsTakenOver(hasTakeOverMsg);
      setIsFinalized(hasFinalizedMsg);
    },
    [setIsTakenOver, setIsFinalized],
  );

  // Reset conversation state to initial (e.g. after token expiration)
  const resetToInitialState = useCallback(() => {
    setConversationId(null);
    setGuestToken(null);
    setIsFinalized(false);
    setIsTakenOver(false);
    setIsAgentTyping(false);
    setConnectionState("disconnected");
    setWelcomeTitle(null);
    setWelcomeImageUrl(null);
    setWelcomeMessage(null);
    setInputDisclaimerHtml(null);
    setPossibleQueries([]);
    setThinkingPhrases([]);
    setThinkingDelayMs(1000);
    setChatInputMetadata({});
    setMessages([]);
    setReadState(null);
    lastServerCreateTimeRef.current = 0;
    const key = buildMessagesKey(apiKey, conversationId);
    if (key) {
      try {
        localStorage.removeItem(key);
      } catch (e) {
        // ignore
      }
    }
    const readKey = buildReadStateKey(apiKey, conversationId);
    if (readKey) {
      try {
        localStorage.removeItem(readKey);
      } catch (e) {
        // ignore
      }
    }
  }, [apiKey, conversationId, buildMessagesKey, buildReadStateKey]);

  // Drops a conversation that can no longer be continued, returning the widget to a fresh start.
  const discardConversation = useCallback(
    (staleConversationId: string | null) => {
      const service = chatServiceRef.current;
      service?.resetChatConversation();
      removeStoredConversationData(apiKey, staleConversationId);
      setPreloadedAttachments([]);
      failedSendFilesRef.current.clear();
      resetToInitialState();
      // Show what a first-time visitor sees: the agent's welcome text, quick questions and thinking phrases
      const applied = service?.applyLanguageFromLocales(languageRef.current || "en");
      if (applied) {
        setThinkingPhrases(applied.thinkingPhrases);
        setThinkingDelayMs(applied.thinkingDelayMs);
      }
    },
    [apiKey, resetToInitialState],
  );

  // Deep compare metadata to prevent unnecessary re-initializations
  // Only re-initialize if metadata actually changes (by value, not reference)
  const metadataString = useMemo(
    () => JSON.stringify(metadata || {}),
    [metadata],
  );
  const prevBaseUrlRef = useRef<string>(baseUrl);
  const prevWebsocketUrlRef = useRef<string | undefined>(websocketUrl);
  const prevApiKeyRef = useRef<string>(apiKey);
  const prevTenantRef = useRef<string | undefined>(tenant);
  const prevUseWsRef = useRef<boolean>(useWs);
  const prevUsePollRef = useRef<boolean>(usePoll);

  // Heartbeat polling state (when WebSocket is disabled)
  const heartbeatFailureCountRef = useRef<number>(0);
  const heartbeatIntervalRef = useRef<number>(0);
  const lastServerCreateTimeRef = useRef<number>(0);
  // Refs so we only run takeover/finalized once per conversation (avoid stale isTakenOver/isFinalized in poll closure)
  const takeoverProcessedRef = useRef<boolean>(false);
  const finalizedProcessedRef = useRef<boolean>(false);

  // Store callbacks in refs so they don't trigger re-initialization
  const onErrorRef = useRef(onError);
  const onTakeoverRef = useRef(onTakeover);
  const onFinalizeRef = useRef(onFinalize);
  const onConfigLoadedRef = useRef(onConfigLoaded);

  // Update callback refs when they change
  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  useEffect(() => {
    onTakeoverRef.current = onTakeover;
  }, [onTakeover]);

  useEffect(() => {
    onFinalizeRef.current = onFinalize;
  }, [onFinalize]);

  // Tells the host page when the server turns out to have finalized the visitor's conversation.
  const notifyHostIfFinalized = useCallback((availability: ConversationAvailability) => {
    if (availability === "finalized") onFinalizeRef.current?.();
  }, []);

  // Keeps the widget in step when a request shows the conversation can no longer be continued
  const handleConversationGone = (goneConversationId: string | null, availability: ConversationAvailability) => {
    notifyHostIfFinalized(availability);
    discardConversation(goneConversationId);
  };
  const conversationGoneRef = useRef(handleConversationGone);
  conversationGoneRef.current = handleConversationGone;

  useEffect(() => {
    onConfigLoadedRef.current = onConfigLoaded;
  }, [onConfigLoaded]);

  // Sync metadata (e.g. `language` for outbound requests) without cancelling bootstrap or recreating the service
  useEffect(() => {
    chatServiceRef.current?.setMetadata(metadata);
  }, [metadataString, metadata]);

  // Initialize chat service - only when connection-related inputs change (not language/metadata — those cancel in-flight locale fetch)
  useEffect(() => {
    let cancelled = false;
    const baseUrlChanged = prevBaseUrlRef.current !== baseUrl;
    const websocketUrlChanged = prevWebsocketUrlRef.current !== websocketUrl;
    const apiKeyChanged = prevApiKeyRef.current !== apiKey;
    const tenantChanged = prevTenantRef.current !== tenant;
    const useWsChanged = prevUseWsRef.current !== useWs;
    const usePollChanged = prevUsePollRef.current !== usePoll;
    // Only re-initialize for connection-related changes, NOT for metadata changes
    const needsReinit =
      !chatServiceRef.current ||
      baseUrlChanged ||
      websocketUrlChanged ||
      apiKeyChanged ||
      tenantChanged ||
      useWsChanged;

    if (needsReinit) {
      // Update refs
      if (baseUrlChanged) prevBaseUrlRef.current = baseUrl;
      if (websocketUrlChanged) prevWebsocketUrlRef.current = websocketUrl;
      if (apiKeyChanged) prevApiKeyRef.current = apiKey;
      if (tenantChanged) prevTenantRef.current = tenant;
      if (useWsChanged) prevUseWsRef.current = useWs;
      if (usePollChanged) prevUsePollRef.current = usePoll;

      // Clean up existing service if it exists
      if (chatServiceRef.current) {
        chatServiceRef.current.setConnectionStateHandler(() => {});
        chatServiceRef.current.disconnect();
        chatServiceRef.current.setWelcomeDataHandler(null);
        chatServiceRef.current.setConversationGoneHandler(null);
        chatServiceRef.current.setStreamHandler(null);
      }
      // A restore started by the previous service no longer applies
      isRestoringRef.current = false;
      restoreInFlightRef.current = null;
      setIsRestoringConversation(false);

      chatServiceRef.current = new ChatService(
        baseUrl,
        websocketUrl,
        apiKey,
        metadata,
        tenant,
        language,
        useWs,
        usePoll,
      );
      setAvailableLanguages(null);

      // Set up handlers
      chatServiceRef.current.setMessageHandler((message: ChatMessage) => {
        const normalizedMessage: ChatMessage = {
          ...message,
          create_time:
            !message.create_time || isNaN(message.create_time)
              ? Math.floor(Date.now() / 1000)
              : message.create_time,
        };

        // Track latest create_time we've seen from server/websocket (in seconds)
        if (normalizedMessage.create_time && normalizedMessage.create_time > 0) {
          lastServerCreateTimeRef.current = Math.round(normalizedMessage.create_time) * 1000 / 1000;
        }

        // Add message to messages array
        setMessages((prevMessages) => {
          // Avoid adding duplicate messages with same message_id and type
          if (normalizedMessage.message_id) {
            const exists = prevMessages.some((m) => m.message_id === normalizedMessage.message_id);
            if (exists) {
              return prevMessages;
            }
          }
          return [...prevMessages, normalizedMessage];
        });

        // Stop typing animation when agent or system message arrives
        if (
          normalizedMessage.speaker === "agent" ||
          normalizedMessage.speaker === "special"
        ) {
          setIsAgentTyping(false);
        }
        // An agent reply shows the conversation is still open on the server
        if (normalizedMessage.speaker === "agent") {
          lastConfirmedOpenAtRef.current = Date.now();
        }
      });

      chatServiceRef.current.setTakeoverHandler(() => {
        setIsTakenOver(true);
        setIsAgentTyping(false);
        if (onTakeoverRef.current) {
          onTakeoverRef.current();
        }
      });

      chatServiceRef.current.setConversationGoneHandler((goneConversationId, availability) =>
        conversationGoneRef.current(goneConversationId, availability),
      );

      chatServiceRef.current.setFinalizedHandler(() => {
        setIsFinalized(true);
        setIsAgentTyping(false);
        if (onFinalizeRef.current) {
          onFinalizeRef.current();
        }
      });

      // Live read receipts: fold the aggregate read_state from the "read" WS event
      // into local state (monotonic), and attach server sequence_number/message_id
      // onto the matching optimistic visitor bubble once a send round-trips.
      chatServiceRef.current.setReadStateHandler((state) => {
        setReadState((prev) => mergeReadState(prev, state));
      });

      chatServiceRef.current.setMessageMetaHandler((meta) => {
        if (!meta || !meta.client_id) return;
        setMessages((prev) =>
          prev.map((m) =>
            m.client_id && m.client_id === meta.client_id
              ? {
                  ...m,
                  message_id: m.message_id || meta.message_id,
                  sequence_number:
                    typeof meta.sequence_number === "number"
                      ? meta.sequence_number
                      : m.sequence_number,
                }
              : m
          )
        );
      });

      chatServiceRef.current.setConnectionStateHandler((state) => {
        setConnectionState(state);
        if (state !== "connected") {
          setIsAgentTyping(false);
        }
      });

      chatServiceRef.current.setStreamHandler((event) => {
        setStreaming((prev) => applyStreamEvent(prev, event));
      });

      chatServiceRef.current.setWelcomeDataHandler((data) => {
        setWelcomeTitle(data.title ?? null);
        setWelcomeImageUrl(data.imageUrl ?? null);
        setWelcomeMessage(data.message ?? null);
        setInputDisclaimerHtml(data.inputDisclaimerHtml ?? null);
        if (data.possibleQueries && data.possibleQueries.length > 0) {
          setPossibleQueries(data.possibleQueries);
        }
      });

      chatServiceRef.current.setServerUnavailableConfig(
        serverUnavailableMessage,
        serverUnavailableContactUrl,
        serverUnavailableContactLabel,
      );

      const service = chatServiceRef.current;
      void (async () => {
        const [info] = await Promise.all([
          service.fetchAgentInfo?.() ?? Promise.resolve(null),
          service.fetchAgentChatLocales?.() ?? Promise.resolve(null),
        ]);

        // set available languages from the agent info
        if (info && Array.isArray(info.agent_available_languages)) {
          setAvailableLanguages(info.agent_available_languages);
        }
        if (info?.agent_id) {
          setAgentId(info.agent_id);
        }
        setAgentLiveVoiceEnabled(info?.live_voice_enabled === true);
        setAgentLiveVoiceReady(info?.live_voice_ready === true);
        setAgentGreetOnStart(info?.greet_on_start === true);

        if (cancelled) return;
        if (info && Array.isArray(info.agent_available_languages)) {
          setAvailableLanguages(info.agent_available_languages);
        }
        const lang = languageRef.current || "en";
        const applied = service.applyLanguageFromLocales(lang);
        if (!cancelled && applied) {
          setThinkingPhrases(applied.thinkingPhrases);
          setThinkingDelayMs(applied.thinkingDelayMs);
        }
        const nodeLocales = service.getFormNodeLocales?.();
        if (!cancelled && nodeLocales) {
          setFormNodeLocales(nodeLocales);
        }
        const meta = service.getChatInputMetadata?.();
        if (
          !cancelled &&
          meta &&
          typeof meta === "object" &&
          Object.keys(meta).length > 0
        ) {
          setChatInputMetadata(meta);
          onConfigLoadedRef.current?.({ chatInputMetadata: meta });
        }
      })();

      // Show a saved conversation only after the server confirms it is still open; drop it quietly otherwise
      const restoreSavedConversation = async (
        service: ChatService,
        savedConversationId: string,
      ) => {
        isRestoringRef.current = true;
        setIsRestoringConversation(true);
        const availability = await service.checkConversationAvailability();
        const isStillCurrent =
          service === chatServiceRef.current &&
          service.getConversationId() === savedConversationId;
        if (isStillCurrent && isConversationGone(availability)) {
          discardConversation(savedConversationId);
        } else if (isStillCurrent) {
          markConfirmedOpenIfAvailable(availability);
          justRestoredConversationIdRef.current = savedConversationId;
          setConversationId(savedConversationId);
          setGuestToken(service.getGuestToken());
          if (!useWs) setConnectionState("connected");
        }
        const isCurrentRestore = service === chatServiceRef.current;
        if (isCurrentRestore) {
          isRestoringRef.current = false;
          setIsRestoringConversation(false);
        }
      };

      const savedConversationId = chatServiceRef.current.getConversationId();
      if (savedConversationId) {
        const restore: Promise<void> = restoreSavedConversation(
          chatServiceRef.current,
          savedConversationId,
        ).finally(() => {
          if (restoreInFlightRef.current === restore) restoreInFlightRef.current = null;
        });
        restoreInFlightRef.current = restore;
      }
      // Pull initial static data
      if (chatServiceRef.current) {
        const queries = chatServiceRef.current.getPossibleQueries?.() || [];
        if (queries.length) setPossibleQueries(queries);
        const welcome = chatServiceRef.current.getWelcomeData?.();
        if (welcome) {
          setWelcomeTitle(welcome.title || null);
          setWelcomeImageUrl(welcome.imageUrl || null);
          setWelcomeMessage(welcome.message || null);
          setInputDisclaimerHtml(welcome.inputDisclaimerHtml ?? null);
        }
        const thinking = chatServiceRef.current.getThinkingConfig?.();
        if (thinking) {
          setThinkingPhrases(thinking.phrases || []);
          setThinkingDelayMs(thinking.delayMs || 1000);
        }
        const meta = chatServiceRef.current.getChatInputMetadata?.();
        if (meta && typeof meta === "object" && Object.keys(meta).length > 0) {
          setChatInputMetadata(meta);
        }
        const langs = chatServiceRef.current.getAvailableLanguages?.();
        if (Array.isArray(langs)) {
          setAvailableLanguages(langs);
        }
        onConfigLoadedRef.current?.({ chatInputMetadata: meta ?? {} });
      }
    }

    // Always update handlers when callbacks change (without re-initializing)
    if (chatServiceRef.current) {
      chatServiceRef.current.setTakeoverHandler(() => {
        setIsTakenOver(true);
        setIsAgentTyping(false);
        if (onTakeoverRef.current) {
          onTakeoverRef.current();
        }
      });

      chatServiceRef.current.setFinalizedHandler(() => {
        setIsFinalized(true);
        setIsAgentTyping(false);
        if (onFinalizeRef.current) {
          onFinalizeRef.current();
        }
      });

      chatServiceRef.current.setServerUnavailableConfig(
        serverUnavailableMessage,
        serverUnavailableContactUrl,
        serverUnavailableContactLabel,
      );
    }

    // Cleanup only on unmount
    return () => {
      cancelled = true;
    };
  }, [
    baseUrl,
    websocketUrl,
    apiKey,
    tenant,
    useWs,
    usePoll,
    serverUnavailableMessage,
    serverUnavailableContactUrl,
    serverUnavailableContactLabel,
  ]);

  // When the plugin language changes: update Accept-Language and apply the agent locale bundle (from fetchAgentChatLocales)
  useEffect(() => {
    const svc = chatServiceRef.current;
    if (!svc) return;
    svc.setLanguage(language);
    const lang = language || "en";
    const applied = svc.applyLanguageFromLocales(lang);
    if (applied) {
      setThinkingPhrases(applied.thinkingPhrases);
      setThinkingDelayMs(applied.thinkingDelayMs);
    }
  }, [language]);

  // Load messages for current pair when available
  useEffect(() => {
    const key = buildMessagesKey(apiKey, conversationId);
    if (!key) {
      setMessages([]);
      lastServerCreateTimeRef.current = 0;
      return;
    }
    try {
      const stored = localStorage.getItem(key);
      const parsed: ChatMessage[] = stored ? JSON.parse(stored) : [];

      // Keep messages sent while this restored conversation was still being checked
      const isJustRestored = justRestoredConversationIdRef.current === conversationId;
      justRestoredConversationIdRef.current = null;
      setMessages((current) => (isJustRestored ? mergeRestoredMessages(parsed, current) : parsed));
      // Initialize last seen create_time from cached messages
      if (parsed.length) {
        const maxCreateTime = Math.max(
          ...parsed.map((m) => (m.create_time ? m.create_time : 0)),
        );

        // Initialize last seen create_time from cached messages
        lastServerCreateTimeRef.current = Math.round(maxCreateTime) * 1000 / 1000;
      }
    } catch (error) {
      setMessages([]);
      lastServerCreateTimeRef.current = 0;
    }
  }, [apiKey, conversationId, buildMessagesKey]);

  // Validate messages for takeover and finalized
  useEffect(() => {
    validateMessages(messages);
  }, [messages]);

  // Persist messages for current pair
  useEffect(() => {
    const key = buildMessagesKey(apiKey, conversationId);
    if (!key) return;
    try {
      localStorage.setItem(key, JSON.stringify(messages));
    } catch (error) {
      // ignore
    }
  }, [messages, apiKey, conversationId, buildMessagesKey]);

  // Load persisted read-receipt state for the current pair (backfill on reload)
  useEffect(() => {
    const key = buildReadStateKey(apiKey, conversationId);
    if (!key) {
      setReadState(null);
      return;
    }
    try {
      const stored = localStorage.getItem(key);
      setReadState(stored ? (JSON.parse(stored) as ReadReceiptState) : null);
    } catch {
      setReadState(null);
    }
  }, [apiKey, conversationId, buildReadStateKey]);

  // Persist read-receipt state for the current pair
  useEffect(() => {
    const key = buildReadStateKey(apiKey, conversationId);
    if (!key || !readState) return;
    try {
      localStorage.setItem(key, JSON.stringify(readState));
    } catch {
      // ignore
    }
  }, [readState, apiKey, conversationId, buildReadStateKey]);

  // Heartbeat long polling when WebSocket is disabled and we have an in-progress conversation.
  // - Starts with a short interval
  // - Increases the interval over time (every successful poll)
  // - Retries up to 5 times on errors, then stops
  useEffect(() => {
    if (useWs || !conversationId || isFinalized) return;
    const svc = chatServiceRef.current;
    if (!svc) return;

    // Reset per-conversation flags so we only notify takeover/finalized once
    takeoverProcessedRef.current = false;
    finalizedProcessedRef.current = false;

    let cancelled = false;
    let timeoutId: number | null = null;

    const scheduleNext = (delayMs: number) => {
      if (cancelled) return;
      timeoutId = window.setTimeout(poll, delayMs);
    };

    const poll = async () => {
      if (cancelled) return;
      try {
        const { status, pollMessages, readState: polledReadState } =
          await svc.pollInProgressConversation();
        if (cancelled) return;

        // Reset failure counter on success
        heartbeatFailureCountRef.current = 0;
        if (status !== "finalized") {
          lastConfirmedOpenAtRef.current = Date.now();
        }

        // Fold in the read markers from the poll (heartbeat has no WS "read" event)
        if (polledReadState) {
          setReadState((prev) => mergeReadState(prev, polledReadState));
        }

        // Only take messages newer than or equal to last seen create_time (seconds).
        // Use seconds consistently: poll messages are normalized to seconds in chatService.
        const lastServerCreateTime = Math.floor(Number(lastServerCreateTimeRef.current) || 0);

        const newMessagesRaw = (pollMessages || []).filter((m) => {
          const ct = Number((m as any).create_time);
          if (ct === 0 || !Number.isFinite(ct)) return false;
          return ct > lastServerCreateTime;
        });

        if (newMessagesRaw.length > 0) {
          const speakerType = (speaker: string) => {
            if (speaker === "customer") return "customer";
            if (speaker === "agent") return "agent";
            return "special";
          };

          const text = (m: InProgressPollMessage) => {
            if (m.type === "takeover") return "Supervisor took over";
            if (m.type === "finalized") return "Conversation Finalized";
            return (m as any).text;
          };

          const newMessages: ChatMessage[] = newMessagesRaw.map((m) => ({
            message_id: (m as any).id,
            create_time: Number((m as any).create_time),
            start_time: Number((m as any).start_time ?? 0),
            end_time: Number((m as any).end_time ?? 0),
            speaker: speakerType((m as any).speaker),
            text: text(m),
            type: (m as any).type,
            feedback: (m as any).feedback,
          }));

          // Append only messages we don't already have (dedupe by message_id; same create_time can repeat every poll)
          if (newMessages.length > 0) {
            setMessages((prevMessages) => {
              const existingIds = new Set(
                prevMessages.map((m) => m.message_id).filter(Boolean),
              );
              const toAdd = newMessages.filter(
                (m) => m.message_id == null || !existingIds.has(m.message_id),
              );
              if (toAdd.length === 0) return prevMessages;
              const maxCreateTimeFromPoll = toAdd.reduce(
                (max, msg) =>
                  Number.isFinite(msg.create_time)
                    ? Math.max(max, msg.create_time)
                    : max,
                lastServerCreateTime,
              );

              lastServerCreateTimeRef.current = maxCreateTimeFromPoll;
              return [...prevMessages, ...toAdd];
            });
          }

          // Check new messages for takeover/finalize markers
          const hasTakeoverMessage = newMessages.some(
            (m) => m.type === "takeover",
          );
          const hasFinalizedMessage = newMessages.some(
            (m) => m.type === "finalized",
          );

          if ((status === "finalized" || hasFinalizedMessage) && !finalizedProcessedRef.current) {
            finalizedProcessedRef.current = true;
            setIsFinalized(true);
          } else if ((status === "takeover" || hasTakeoverMessage) && !takeoverProcessedRef.current) {
            takeoverProcessedRef.current = true;
            setIsTakenOver(true);
          }
        } else {
          // No new messages; still honor status if it indicates a terminal state (once per conversation)
          if (status === "finalized" && !finalizedProcessedRef.current) {
            finalizedProcessedRef.current = true;
            svc.handleConversationFinalized();
            setIsFinalized(true);
          } else if (status === "takeover" && !takeoverProcessedRef.current) {
            takeoverProcessedRef.current = true;
            svc.notifyTakeoverFromPoll();
            setIsTakenOver(true);
          }
        }

        if (status === "finalized") {
          // Mark finalized and let the effect cleanup prevent further scheduling
          return;
        }

        // Increase polling interval over time on success
        const nextInterval = getNextHeartbeatInterval(heartbeatIntervalRef.current);
        heartbeatIntervalRef.current = nextInterval;
        scheduleNext(nextInterval);
      } catch (error) {
        if (cancelled) return;
        // A refusal saying the conversation is gone ends polling; ConversationGoneError was handled already
        if (isConversationUnavailableError(error)) {
          if (!(error instanceof ConversationGoneError)) {
            const availability = isConversationFinalizedError(error) ? "finalized" : "unavailable";
            conversationGoneRef.current(conversationId, availability);
          }
          return;
        }
        // Increment failure counter and stop after 5 consecutive failures
        heartbeatFailureCountRef.current += 1;
        if (heartbeatFailureCountRef.current >= 5) {
          return;
        }
        const retryDelay =
          heartbeatIntervalRef.current || HEARTBEAT_INITIAL_INTERVAL_MS;
        scheduleNext(retryDelay);
      }
    };

    // Reset counters for this conversation and start immediately
    heartbeatFailureCountRef.current = 0;
    heartbeatIntervalRef.current = HEARTBEAT_INITIAL_INTERVAL_MS;

    if (usePoll && !useWs) {
      poll();
    }

    return () => {
      cancelled = true;
      if (timeoutId !== null) {
        clearTimeout(timeoutId);
      }
    };
  }, [useWs, conversationId, isFinalized, usePoll]);

  // Reset conversation
  const resetConversation = useCallback(
    async (reCaptchaToken?: string | undefined) => {
      if (!chatServiceRef.current) {
        return;
      }

      setConnectionState("connecting");
      setIsLoading(true);
      setMessages([]);
      setPossibleQueries([]);
      setWelcomeTitle(null);
      setWelcomeImageUrl(null);
      setWelcomeMessage(null);
      setInputDisclaimerHtml(null);
      setThinkingPhrases([]);
      setThinkingDelayMs(1000);
      lastServerCreateTimeRef.current = 0;
      const key = buildMessagesKey(apiKey, conversationId);
      if (key) {
        localStorage.removeItem(key);
      }
      const readKey = buildReadStateKey(apiKey, conversationId);
      if (readKey) {
        localStorage.removeItem(readKey);
      }
      setReadState(null);
      setIsFinalized(false);
      setIsTakenOver(false);
      setIsAgentTyping(false);

      try {
        // Reset the conversation in the chat service
        chatServiceRef.current.resetChatConversation();
        setConversationId(null);
        setGuestToken(null);

        // Start a new conversation
        const convId =
          await chatServiceRef.current.startConversation(reCaptchaToken);
        setConversationId(convId);
        setGuestToken(chatServiceRef.current.getGuestToken());
        setConnectionState("connected");
        lastConfirmedOpenAtRef.current = Date.now();

        // Get possible queries from API response
        if (chatServiceRef.current.getPossibleQueries) {
          const queries = chatServiceRef.current.getPossibleQueries();
          if (queries && queries.length > 0) {
            setPossibleQueries(queries);
          }
        }
        // welcome and thinking data
        if (chatServiceRef.current.getWelcomeData) {
          const welcome = chatServiceRef.current.getWelcomeData();
          setWelcomeTitle(welcome.title || null);
          setWelcomeImageUrl(welcome.imageUrl || null);
          setWelcomeMessage(welcome.message || null);
          setInputDisclaimerHtml(welcome.inputDisclaimerHtml ?? null);
        }
        if (chatServiceRef.current.getThinkingConfig) {
          const thinking = chatServiceRef.current.getThinkingConfig();
          setThinkingPhrases(thinking.phrases || []);
          setThinkingDelayMs(thinking.delayMs || 1000);
        }
        if (chatServiceRef.current.getAvailableLanguages) {
          const langs = chatServiceRef.current.getAvailableLanguages();
          if (Array.isArray(langs)) {
            setAvailableLanguages(langs);
          }
        }
        const meta = chatServiceRef.current.getChatInputMetadata?.();
        if (meta && typeof meta === "object" && Object.keys(meta).length > 0) {
          setChatInputMetadata(meta);
        }
        setShouldTriggerStartForm(
          chatServiceRef.current.shouldTriggerStartForm?.() ?? false,
        );
        onConfigLoadedRef.current?.({
          chatInputMetadata:
            chatServiceRef.current.getChatInputMetadata?.() ?? {},
        });
      } catch (error) {
        setConnectionState("disconnected");
        setIsAgentTyping(false);
        if (onErrorRef.current && error instanceof Error) {
          onErrorRef.current(error);
        } else {
          // ignore
        }
      } finally {
        setIsLoading(false);
      }
    },
    [],
  );

  const startConversation = useCallback(
    async (reCaptchaToken?: string | undefined) => {
      if (!chatServiceRef.current) {
        return;
      }
      // While a saved conversation is still being checked, wait for the result rather than replace it
      if (restoreInFlightRef.current) {
        await restoreInFlightRef.current;
        const isSavedConversationKept = Boolean(chatServiceRef.current?.getConversationId());
        if (isSavedConversationKept) return;
      }
      try {
        setConnectionState("connecting");
        setIsLoading(true);

        // Reset state for new conversation
        setMessages([]);
        setPossibleQueries([]);
        const key = buildMessagesKey(apiKey, conversationId);
        if (key) {
          localStorage.removeItem(key);
        }
        const readKey = buildReadStateKey(apiKey, conversationId);
        if (readKey) {
          localStorage.removeItem(readKey);
        }
        setReadState(null);
        setIsFinalized(false);
        setIsTakenOver(false);
        setIsAgentTyping(false);
        chatServiceRef.current.resetChatConversation();
        setConversationId(null);
        setGuestToken(null);

        const convId =
          await chatServiceRef.current.startConversation(reCaptchaToken);
        setConversationId(convId);
        setGuestToken(chatServiceRef.current.getGuestToken());
        setConnectionState("connected");
        lastConfirmedOpenAtRef.current = Date.now();

        if (chatServiceRef.current.getPossibleQueries) {
          const queries = chatServiceRef.current.getPossibleQueries();
          if (queries && queries.length > 0) {
            setPossibleQueries(queries);
          }
        }
        if (chatServiceRef.current.getWelcomeData) {
          const welcome = chatServiceRef.current.getWelcomeData();
          setWelcomeTitle(welcome.title || null);
          setWelcomeImageUrl(welcome.imageUrl || null);
          setWelcomeMessage(welcome.message || null);
          setInputDisclaimerHtml(welcome.inputDisclaimerHtml ?? null);
        }
        if (chatServiceRef.current.getThinkingConfig) {
          const thinking = chatServiceRef.current.getThinkingConfig();
          setThinkingPhrases(thinking.phrases || []);
          setThinkingDelayMs(thinking.delayMs || 1000);
        }
        const meta = chatServiceRef.current.getChatInputMetadata?.();
        if (meta && typeof meta === "object" && Object.keys(meta).length > 0) {
          setChatInputMetadata(meta);
        }
        setShouldTriggerStartForm(
          chatServiceRef.current.shouldTriggerStartForm?.() ?? false,
        );
        onConfigLoadedRef.current?.({
          chatInputMetadata:
            chatServiceRef.current.getChatInputMetadata?.() ?? {},
        });
      } catch (error) {
        setConnectionState("disconnected");
        setIsAgentTyping(false);
        if (onErrorRef.current && error instanceof Error) {
          onErrorRef.current(error);
        } else {
          // ignore
        }
      } finally {
        setIsLoading(false);
      }
    },
    [],
  );

  // Replaces a conversation that can no longer be continued with a new one.
  const restartConversation = useCallback(
    (staleConversationId: string | null, reCaptchaToken?: string): Promise<void> =>
      runRestartOnce(async () => {
        // Another restart may already have replaced the stale conversation
        const activeConversationId = chatServiceRef.current?.getConversationId() ?? null;
        const isAlreadyReplaced = activeConversationId !== null && activeConversationId !== staleConversationId;
        if (isAlreadyReplaced) return;
        discardConversation(staleConversationId);
        await startConversation(reCaptchaToken);
      }),
    [runRestartOnce, discardConversation, startConversation],
  );

  // Confirms a quiet conversation is still open; returns false after replacing one that is not.
  const confirmOpenOrRestart = useCallback(
    async (reCaptchaToken?: string): Promise<boolean> => {
      const service = chatServiceRef.current;
      const activeConversationId = service?.getConversationId() ?? null;
      const isRecheckDue = hasBeenQuietFor(
        lastConfirmedOpenAtRef.current,
        QUIET_CONVERSATION_RECHECK_MS,
      );
      if (!service || !activeConversationId || !isRecheckDue) return true;

      const availability = await service.checkConversationAvailability();
      markConfirmedOpenIfAvailable(availability);
      if (!isConversationGone(availability)) return true;

      notifyHostIfFinalized(availability);
      await restartConversation(activeConversationId, reCaptchaToken);
      return false;
    },
    [restartConversation, markConfirmedOpenIfAvailable, notifyHostIfFinalized],
  );

  // Confirms a quiet conversation is still open before sending; overlapping sends share one check
  const ensureConversationIsOpen = useCallback(
    (reCaptchaToken?: string): Promise<boolean> =>
      runOpenCheckOnce(() => confirmOpenOrRestart(reCaptchaToken)),
    [runOpenCheckOnce, confirmOpenOrRestart],
  );

  // When the visitor comes back to the chat, drop it if it can no longer be continued.
  const verifyConversationOnReturn = useCallback(async () => {
    const service = chatServiceRef.current;
    const activeConversationId = service?.getConversationId() ?? null;
    const isCheckDue = hasBeenQuietFor(
      lastConfirmedOpenAtRef.current,
      RETURN_CHECK_MIN_INTERVAL_MS,
    );
    const shouldCheck =
      Boolean(service && activeConversationId) &&
      !isFinalized &&
      !isRestoringRef.current &&
      isCheckDue;
    if (!service || !shouldCheck) return;

    const availability = await service.checkConversationAvailability();
    markConfirmedOpenIfAvailable(availability);
    const isStillActive = service.getConversationId() === activeConversationId;
    if (isConversationGone(availability) && isStillActive) {
      notifyHostIfFinalized(availability);
      discardConversation(activeConversationId);
    }
  }, [isFinalized, discardConversation, markConfirmedOpenIfAvailable, notifyHostIfFinalized]);

  useVisibilityReturn(() => {
    void verifyConversationOnReturn();
  });

  /**
   * Uploads one file. `rejected` is true when the server refused the file itself (an
   * unsupported type), as opposed to the upload failing on the way (network, server).
   */
  const uploadAttachment = useCallback(
    async (file: File): Promise<{ attachment: Attachment | null; rejected: boolean }> => {
      const conversationId = chatServiceRef.current?.getConversationId();
      if (!conversationId) {
        return { attachment: null, rejected: false };
      }

      try {
        const uploadResult = await chatServiceRef.current?.uploadFile(
          conversationId,
          file,
        );

        // construct the file url with the base url
        const file_url = new URL(uploadResult!.file_url!, baseUrl).href;

        const attachment: Attachment = {
          name: file.name,
          type: file.type,
          size: file.size,
          url: file_url,
          file_id: uploadResult?.file_id,
        };

        setPreloadedAttachments((prev) => [...prev, attachment]);
        return { attachment, rejected: false };
      } catch (error: any) {
        reportUnlessConversationGone(error, onErrorRef.current);
        // The upload route answers 400 for a file type it does not accept.
        const status = error?.response?.status;
        return { attachment: null, rejected: status === 400 || status === 415 };
      }
    },
    [baseUrl],
  );

  const uploadFile = useCallback(
    async (file: File): Promise<Attachment | null> => (await uploadAttachment(file)).attachment,
    [uploadAttachment],
  );

  /**
   * A visitor's message did not get through: mark its bubble "Not delivered" (Retry
   * resends it) and add a notice saying why. Only an unreachable server or a
   * switched-off agent shows the host's "service unavailable" notice; a reply that
   * failed on a reachable server says "something went wrong, try again".
   */
  const reportSendFailure = useCallback(
    (error: any, retryPayload?: ChatMessage["retry_payload"]) => {
      const clientId: string | undefined = typeof error?.clientId === "string" ? error.clientId : undefined;
      const kind = classifySendFailure(error);
      const now = Date.now() / 1000;
      const createTime = chatServiceRef.current?.getConversationCreateTime();
      const startTime = createTime != null ? now - createTime : 0;
      const timing = { create_time: now, start_time: startTime, end_time: startTime + 0.01 };

      const notice: ChatMessage =
        kind === "reply_failed"
          ? { ...timing, speaker: "special", text: DEFAULT_REPLY_FAILED_MESSAGE, notice: "reply_failed", notice_for: clientId }
          : {
              ...timing,
              speaker: "special",
              text:
                serverUnavailableMessage ??
                (kind === "agent_inactive" ? DEFAULT_AGENT_INACTIVE_MESSAGE : DEFAULT_SERVER_UNAVAILABLE_MESSAGE),
              notice: "unavailable",
              notice_for: clientId,
              ...(serverUnavailableContactUrl && {
                linkUrl: serverUnavailableContactUrl,
                linkLabel: serverUnavailableContactLabel ?? DEFAULT_SERVER_UNAVAILABLE_CONTACT_LABEL,
              }),
            };

      setMessages((prev) => [...markSendFailed(prev, clientId, retryPayload), notice]);
    },
    [serverUnavailableMessage, serverUnavailableContactUrl, serverUnavailableContactLabel],
  );

  /**
   * Sends a text message with already-uploaded attachments (a new send or a retry).
   * `files` are the attachments' original files, kept with a failed send for Retry.
   */
  const deliverMessage = useCallback(
    async (
      text: string,
      attachments: Attachment[],
      extraMetadata?: Record<string, any>,
      reCaptchaToken?: string,
      files: File[] = [],
    ): Promise<SendMessageOutcome> => {
      if (!chatServiceRef.current) {
        throw new Error("Chat service not initialized");
      }
      const staleConversationId = chatServiceRef.current.getConversationId();

      try {
        setIsLoading(true);
        setStreaming(null);

        const isConversationOpen = await ensureConversationIsOpen(reCaptchaToken);
        if (!isConversationOpen) return "conversation_restarted";

        // Start typing immediately when user sends, unless conversation is taken over by a human
        if (!isTakenOver) {
          setIsAgentTyping(true);
        }

        await chatServiceRef.current.sendMessage(
          text,
          attachments,
          extraMetadata,
          reCaptchaToken,
        );

        lastConfirmedOpenAtRef.current = Date.now();
        return "sent";
      } catch (error: any) {
        setIsAgentTyping(false);
        if (isConversationUnavailableError(error)) {
          if (isConversationFinalizedError(error)) notifyHostIfFinalized("finalized");
          await restartConversation(staleConversationId, reCaptchaToken);
          return "conversation_restarted";
        }
        reportSendFailure(error, {
          text,
          ...(attachments.length > 0 && { attachments }),
          ...(extraMetadata && { metadata: extraMetadata }),
        });
        if (files.length > 0 && typeof error?.clientId === "string") {
          failedSendFilesRef.current.set(error.clientId, files);
        }
        // An outage or a widget-side error is already explained by the notice; other
        // refusals still reach the host's onError, as before.
        if (!isNetworkOrServerError(error) && onErrorRef.current && error instanceof Error) {
          onErrorRef.current(error);
        }
        return "failed";
      } finally {
        setIsLoading(false);
        setStreaming(null);
      }
    },
    [isTakenOver, ensureConversationIsOpen, restartConversation, notifyHostIfFinalized, reportSendFailure],
  );

  // Send message
  const sendMessage = useCallback(
    async (
      text: string,
      files: File[] = [],
      extraMetadata?: Record<string, any>,
      reCaptchaToken?: string,
    ): Promise<SendMessageOutcome> => {
      const attachments = files
        .map((f) => preloadedAttachments.find((pa) => pa.name === f.name && pa.size === f.size))
        .filter(Boolean) as Attachment[];
      const outcome = await deliverMessage(text, attachments, extraMetadata, reCaptchaToken, files);
      // A failed send keeps its attachments on the failed message for Retry.
      if (outcome !== "conversation_restarted") setPreloadedAttachments([]);
      return outcome;
    },
    [preloadedAttachments, deliverMessage],
  );

  const sendAudioMessage = useCallback(
    async (audioBlob: Blob, audioFormat: string): Promise<SendMessageOutcome> => {
      if (!chatServiceRef.current) {
        throw new Error("Chat service not initialized");
      }
      const staleConversationId = chatServiceRef.current.getConversationId();

      try {
        setIsLoading(true);
        const isConversationOpen = await ensureConversationIsOpen();
        if (!isConversationOpen) return "conversation_restarted";

        if (!isTakenOver) {
          setIsAgentTyping(true);
        }
        await chatServiceRef.current.sendAudioMessage(audioBlob, audioFormat);
        lastConfirmedOpenAtRef.current = Date.now();
        return "sent";
      } catch (error: any) {
        setIsAgentTyping(false);
        if (isConversationUnavailableError(error)) {
          if (isConversationFinalizedError(error)) notifyHostIfFinalized("finalized");
          await restartConversation(staleConversationId);
          return "conversation_restarted";
        }
        if (typeof error?.clientId === "string") {
          failedRecordingsRef.current.set(error.clientId, { blob: audioBlob, format: audioFormat });
        }
        reportSendFailure(error);
        if (onErrorRef.current && error instanceof Error) {
          onErrorRef.current(error);
        }
        return "failed";
      } finally {
        setIsLoading(false);
      }
    },
    [isTakenOver, ensureConversationIsOpen, restartConversation, notifyHostIfFinalized, reportSendFailure],
  );

  /** Whether Retry can resend this failed message. */
  const canRetryMessage = useCallback(
    (message: ChatMessage) => canRetrySend(message, (id) => failedRecordingsRef.current.has(id)),
    [],
  );

  /** Resends a failed message: its bubble and notice go, and it is sent again as new. */
  const retryMessage = useCallback(
    async (clientId: string, reCaptchaToken?: string): Promise<SendMessageOutcome> => {
      const failed = messagesRef.current.find((m) => m.client_id === clientId && m.send_failed);
      if (!failed) return "failed";
      const recording = failedRecordingsRef.current.get(clientId);
      const payload = failed.retry_payload;
      if (!recording && !payload) return "failed";

      const files = failedSendFilesRef.current.get(clientId) ?? [];
      failedRecordingsRef.current.delete(clientId);
      failedSendFilesRef.current.delete(clientId);
      if (failed.audioObjectUrl) URL.revokeObjectURL(failed.audioObjectUrl);
      setMessages((prev) => withoutFailedSend(prev, clientId));

      if (recording) return sendAudioMessage(recording.blob, recording.format);
      return deliverMessage(payload!.text, payload!.attachments ?? [], payload!.metadata, reCaptchaToken, files);
    },
    [deliverMessage, sendAudioMessage],
  );

  /**
   * The files of a failed text send. Read them before Retry: if Retry has to restart the
   * conversation, they go back in the composer with the text, to be uploaded to the new one.
   */
  const failedSendFiles = useCallback(
    (clientId: string): File[] => failedSendFilesRef.current.get(clientId) ?? [],
    [],
  );

  // Invisible trigger that runs the workflow as the conversation opens so a Human In The
  // Loop form (show_on_start, wired after Start) appears without a first user message.
  const triggerStartForm = useCallback(async (reCaptchaToken?: string | undefined) => {
    if (!chatServiceRef.current) return;
    const staleConversationId = chatServiceRef.current.getConversationId();
    try {
      setStreaming(null);
      if (!isTakenOver) {
        setIsAgentTyping(true);
      }
      await chatServiceRef.current.sendStartFormTrigger(reCaptchaToken);
    } catch (error: any) {
      setIsAgentTyping(false);
      if (isConversationUnavailableError(error)) {
        discardConversation(staleConversationId);
      }
      // Best-effort: if it fails the visitor can still type normally.
    } finally {
      setStreaming(null);
    }
  }, [isTakenOver, discardConversation]);

  // Add feedback to an agent message
  const addFeedback = useCallback(
    async (
      messageId: string,
      value: "good" | "bad",
      feedbackMessage?: string,
    ) => {
      if (!chatServiceRef.current) {
        console.error("Cannot send feedback: ChatService not initialized");
        return;
      }
      if (!messageId) {
        console.error("Cannot send feedback: messageId is required");
        return;
      }

      try {
        await chatServiceRef.current.addFeedback(
          messageId,
          value,
          feedbackMessage,
        );

        const newFeedback: MessageFeedback = {
          feedback: value,
          feedback_message: feedbackMessage,
          feedback_timestamp: new Date().toISOString(),
        };

        setMessages((prev) =>
          prev.map((m) => {
            // Match by message_id or id field
            const msgId = m.message_id || (m as any).id;
            return msgId === messageId
              ? { ...m, feedback: [...(m.feedback || []), newFeedback] }
              : m;
          }),
        );
      } catch (error) {
        reportUnlessConversationGone(error, onErrorRef.current);
      }
    },
    [],
  );

  // Report that the visitor has read the conversation up to a sequence. The
  // backend clamps to the true latest message, so callers can pass a "read
  // everything" sentinel without knowing WS-delivered message sequences.
  const markRead = useCallback((lastReadSequence: number) => {
    void chatServiceRef.current?.markRead(lastReadSequence);
  }, []);

  return {
    messages,
    isLoading,
    sendMessage,
    sendAudioMessage,
    retryMessage,
    canRetryMessage,
    failedSendFiles,
    uploadFile,
    uploadAttachment,
    resetConversation,
    startConversation,
    triggerStartForm,
    shouldTriggerStartForm,
    connectionState,
    conversationId,
    guestToken,
    possibleQueries,
    isTakenOver,
    isFinalized,
    isAgentTyping,
    streaming: isAgentTyping ? streaming : null,
    addFeedback,
    readState,
    markRead,
    isRestoringConversation,
    verifyConversationOnReturn,
    welcomeTitle,
    welcomeImageUrl,
    welcomeMessage,
    inputDisclaimerHtml,
    thinkingPhrases,
    thinkingDelayMs,
    formNodeLocales,
    availableLanguages,
    chatInputMetadata,
    agentId,
    agentLiveVoiceEnabled,
    agentLiveVoiceReady,
    agentGreetOnStart,
  };
};
