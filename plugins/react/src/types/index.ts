import { Translations } from '../utils/i18n';

// Chat message types
export interface MessageFeedback {
  feedback: "good" | "bad";
  feedback_timestamp?: string;
  feedback_user_id?: string;
  feedback_message?: string;
}

export interface ChatMessage {
  create_time: number;
  start_time: number;
  end_time: number;
  speaker: "customer" | "agent" | "special";
  text: string;
  // Optional metadata
  attachments?: Attachment[];
  message_id?: string;
  feedback?: MessageFeedback[];
  type?: string;
  linkUrl?: string;
  linkLabel?: string;
  audio_format?: string;
  audioObjectUrl?: string;
  /** Server-assigned ordering within the conversation. Anchored from the update
   *  response for the visitor's own messages; drives read-receipt status. */
  sequence_number?: number;
  /** Client-only correlation id for an optimistic message, so its server
   *  sequence_number/message_id can be attached once the send round-trips. */
  client_id?: string;
  /** Client-only: this visitor message never reached the agent (shown as "Not delivered"). */
  send_failed?: boolean;
  /** Client-only: what a failed text message resends on Retry. Kept on the message so a
   *  retry still works after a reload; a failed voice message keeps its recording in memory
   *  only, so it has no payload here. */
  retry_payload?: { text: string; attachments?: Attachment[]; metadata?: Record<string, any> };
  /** Client-only: a special notice reporting a failed send. `reply_failed` is shown
   *  translated; `unavailable` shows its own text (the host's configured message). */
  notice?: "reply_failed" | "unavailable";
  /** Client-only: the `client_id` of the failed message a notice reports, so a retry
   *  removes the notice along with the failed bubble. */
  notice_for?: string;
}

/** What the assistant is working on during a streamed turn */
export type ActivityKind = "knowledge" | "tool";

/** One narrated step of the assistant's work ("Adding 3 steps"); `detail` on the end frame is its outcome */
export interface StreamStep {
  type: "step";
  id: string;
  /** Groups steps for an icon: read, lookup, search, edit, test, finalize, question... */
  kind: string;
  text: string;
  phase: "start" | "end";
  detail?: string;
}

/** A progress frame from a streamed chat turn (`Accept: text/event-stream`) */
export type StreamEvent =
  | { type: "activity"; kind: ActivityKind; phase: "start" | "end" }
  | { type: "delta"; call_id: string; text: string }
  | StreamStep;

/** The in-flight reply of a streamed turn, kept apart from `messages` until the saved reply arrives */
export interface StreamingReply {
  text: string;
  callId: string | null;
  createTime: number;
  running: ActivityKind[];
}

/** Read/seen status shown under the visitor's own messages. */
export type MessageReceiptStatus = "sent" | "delivered" | "seen";

/** Aggregate per-reader read markers for a conversation (from the "read" WS event,
 *  the poll response, or GET conversation). A message is "seen by role R" when its
 *  sequence_number <= that role's last_read_sequence. */
export interface ReadReceiptState {
  customer_last_read_sequence?: number | null;
  customer_last_read_at?: string | null;
  supervisor_last_read_sequence?: number | null;
  supervisor_last_read_at?: string | null;
  supervisor_user_id?: string | null;
}

// Attachment type
export interface Attachment {
  name: string;
  type: string;
  size: number;
  url: string;
  file_id?: string;
}

export interface AttachmentWithFile {
  file: File;
  attachment: Attachment | null;
}

// API Response types
export interface StartConversationResponse {
  message: string;
  conversation_id: string;
  agent_welcome_message?: string;
  agent_possible_queries?: string[];
  agent_welcome_title?: string;
  agent_welcome_image_url?: string;
  agent_id?: string;
  agent_available_languages?: string[];
  agent_thinking_phrases?: string[];
  agent_thinking_phrase_delay?: number; // seconds
  agent_chat_input_metadata?: Record<string, unknown>; // Metadata keys/defaults from the workflow's Chat Input node
  agent_trigger_start_form?: boolean; // Auto-run the workflow on open (HITL show_on_start after Start)
  agent_input_disclaimer_html?: string;
  create_time?: number;
  guest_token?: string;
}

export interface AgentInfoResponse {
  agent_id?: string;
  agent_available_languages?: string[];
  /** True when the agent's workflow contains a Voice Agent node (voice-only mode). */
  live_voice_enabled?: boolean;
  /** True when live voice is usable (a Gemini provider with an API key is configured). */
  live_voice_ready?: boolean;
  /** True when the agent greets the visitor on conversation start (drives the start trigger). */
  greet_on_start?: boolean;
}

/** HITL form field strings for one locale; `options` maps option value -> label. */
export interface FormFieldLocale {
  label?: string;
  placeholder?: string;
  description?: string;
  options?: Record<string, string>;
}

/** One HITL node's form strings for a locale, keyed by field name. */
export interface FormNodeLocale {
  message?: string;
  fields?: Record<string, FormFieldLocale>;
}

/** Per-locale agent strings (welcome, quick queries, thinking) from GET .../agent-chat-locales */
export interface AgentChatLocaleContent {
  welcome_message?: string | null;
  welcome_title?: string | null;
  input_disclaimer_html?: string | null;
  possible_queries?: string[];
  thinking_phrases?: string[];
  /** HITL form strings, keyed by node id. */
  nodes?: Record<string, FormNodeLocale>;
}

export interface AgentChatLocalesResponse {
  agent_id?: string;
  agent_available_languages?: string[];
  agent_thinking_phrase_delay?: number;
  agent_chat_input_metadata?: Record<string, unknown>;
  agent_has_welcome_image?: boolean;
  locales: Record<string, AgentChatLocaleContent>;
}

// Agent welcome/config info
export interface AgentWelcomeData {
  title?: string | null;
  message?: string | null;
  imageUrl?: string | null;
  possibleQueries?: string[];
  inputDisclaimerHtml?: string | null;
}

export interface AgentThinkingConfig {
  phrases: string[];
  delayMs: number; // rotation delay in ms
}

// Interactive content types
export interface DynamicChatItem {
  id: string;
  image?: string;
  type?: string;
  category?: string;
  name: string;
  description?: string;
  venueId?: string;
  slots?: string[];
  selectedSlot?: string;
}

export interface ScheduleItem {
  id: string;
  title?: string | null;
  restaurants: DynamicChatItem[];
}

export interface FileItem {
  url: string;
  type: string;
  name: string;
  id: string;
}

export type ChatContentBlock =
  | { kind: "text"; text: string }
  | { kind: "items"; items: DynamicChatItem[] }
  | { kind: "schedule"; schedule: ScheduleItem }
  | { kind: "options"; options: string[] }
  | { kind: "file"; data: FileItem };

// Props for the GenAgentChat component
export interface GenAgentChatProps {
  baseUrl: string;
  websocketUrl?: string;
  apiKey: string;
  tenant: string | undefined;
  metadata?: Record<string, any>; // For passing user information or other metadata
  useWs?: boolean;
  usePoll?: boolean;
  onError?: (error: Error) => void;
  onTakeover?: () => void;
  onFinalize?: () => void;
  theme?: {
    primaryColor?: string;
    secondaryColor?: string;
    fontFamily?: string;
    fontSize?: string;
    backgroundColor?: string;
    textColor?: string;
    /** Background of the visitor's (customer) message bubble. Defaults to #E4E4E7. */
    userBubbleColor?: string;
    /** Background of the input field / docked bar / voice overlay. Defaults to #ffffff. */
    inputBackgroundColor?: string;
    /** Border color across the container, inputs, menus and dialogs. Defaults to #e5e7eb. */
    borderColor?: string;
    /** Secondary/muted text (timestamps, descriptions, disclaimers). Defaults to #6b7280. */
    mutedTextColor?: string;
    chatBubbleIcon?: 'message' | 'sparkles' | 'x';
  };
  headerTitle?: string;
  description?: string;
  placeholder?: string;
  agentName?: string; // Custom agent name to display instead of "Agent"
  logoUrl?: string; // Custom logo URL to display in header instead of default logo
  brandLogoUrl?: string; // Full brand logo/wordmark. When set, the header shows only this image instead of the small logo + title + description.
  /** Presentation. `spotlight` is a floating launcher + panel with the redesigned
   *  (bubble-less, animated) look; the others are unchanged. */
  mode?: "embedded" | "floating" | "fullscreen" | "inputbar" | "spotlight";
  /** Called when the user presses Escape in `mode="fullscreen"`. Use this to switch the parent back to floating/embedded. */
  onExitFullscreen?: () => void;
  floatingConfig?: {
    position?: "bottom-right" | "bottom-left" | "top-right" | "top-left";
    offset?: { x?: number; y?: number };
    toggleButtonIcon?: React.ReactElement;
    closeButtonIcon?: React.ReactElement;
  };
  language?: string; // Language code (e.g., 'en', 'es', 'fr'). If not provided, will use browser language
  translations?: Partial<Translations>; // Custom translations. If not provided, will use default English translations
  reCaptchaKey?: string; // ReCaptcha key for the chat
  widget?: boolean; // If true, opens chat in fullscreen mode on desktop (similar to mobile behavior)
  quickInput?: boolean; // If true, shows a quick-message input beside the launcher bubble in floating mode. Opt-in — defaults to false.
  useAudio?: boolean; // If false, hides the mic component and voice input. Defaults to false.
  useFile?: boolean; // If false, hides the file attach icon and file upload. Defaults to false.
  noColorAnimation?: boolean; // If true, hides the color animation (backlight) below the chat header. Defaults to false.
  showWelcomeBeforeStart?: boolean;
  allowedExtensions?: AllowedExtension[]; // If provided, only show file attachments with these extensions. Defaults to all extensions.
  serverUnavailableMessage?: string; // Custom message when server is down
  serverUnavailableContactUrl?: string; // Optional contact/support URL
  serverUnavailableContactLabel?: string; // Label for the contact link
  formDisplay?: 'inline' | 'footer'; // Where to render dynamic forms: 'inline' = chat bubble, 'footer' = replaces input. Defaults to 'footer'.
  onConfigLoaded?: (props: { chatInputMetadata?: Record<string, any> }) => void;
  /** Show read/seen receipts under the visitor's messages, and report the visitor's
   *  read state upstream (so a human supervisor sees when their reply was read).
   *  "Seen" means a human supervisor has viewed the message; the AI bot only ever
   *  yields "Delivered". Opt-in — defaults to false. */
  readReceipts?: boolean;
  /** `mode="spotlight"` only: show the small "Powered by GenAssist" line under the
   *  composer. Defaults to true. */
  showPoweredBy?: boolean;
  showEmojiPicker?: boolean; // spotlight only: the composer's emoji button (default true)
  allowScreenshot?: boolean; // spotlight only: "Add screenshot" in the + menu, via the browser's screen-share picker (default true; needs useFile)
}

// NOTE: These are the only file extensions that are supported by the chat.
export type AllowedExtension = 'image/*' | 'image/png' | 'image/jpeg' | 'image/jpg' | 'image/gif' | 'application/pdf' | 'application/msword' | 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';

export type { Translations } from '../utils/i18n';

export interface FileUploadResponse {
  filename: string;
  original_filename: string;
  storage_path: string;
  file_path: string;
  file_url: string;
  file_id?: string;
}

/** Message shape returned by in-progress poll API (backend uses datetime for create_time) */
export interface InProgressPollMessage {
  id: string;
  create_time?: string | number;
  start_time: number;
  end_time: number;
  speaker: string;
  text: string;
  type?: string;
  sequence_number?: number;
  feedback?: MessageFeedback[];
}

/** Response from GET /api/conversations/in-progress/poll/{conversation_id} */
export interface InProgressPollResponse {
  status: string;
  messages: InProgressPollMessage[];
  read_state?: ReadReceiptState | null;
}

/** Whether a saved conversation can still be continued; "unknown" when the server could not be reached. */
export type ConversationAvailability = "available" | "finalized" | "unavailable" | "unknown";

/** "conversation_restarted": the old conversation could not be continued, so a new one was started and the message was not sent. */
export type SendMessageOutcome = "sent" | "conversation_restarted" | "failed";
