import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import axios from "axios";

import { ChatService } from "./chatService";
import { ConversationGoneError } from "../utils/conversationErrors";
import type { ChatMessage } from "../types";

vi.mock("axios", () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn() },
}));

const mockedAxios = axios as unknown as { get: Mock; post: Mock; patch: Mock };

class MemoryStorage {
  private items = new Map<string, string>();
  getItem(key: string): string | null {
    return this.items.has(key) ? (this.items.get(key) as string) : null;
  }
  setItem(key: string, value: string): void {
    this.items.set(key, String(value));
  }
  removeItem(key: string): void {
    this.items.delete(key);
  }
}

const BASE_URL = "https://api.example.test";
const API_KEY = "widget-key";
const CONVERSATION_ID = "conversation-1";
const POINTER_KEY = `genassist_conversation:${API_KEY}`;
const MESSAGES_KEY = `genassist_conversation_messages:${API_KEY}:${CONVERSATION_ID}`;
const READ_STATE_KEY = `genassist_conversation_read_state:${API_KEY}:${CONVERSATION_ID}`;
const NOW_MS = Date.UTC(2026, 0, 15, 12, 0, 0);
const ONE_HOUR_SECONDS = 3600;

const encodeSegment = (value: object): string =>
  Buffer.from(JSON.stringify(value)).toString("base64url");

const buildGuestToken = (expiresAtSeconds: number): string =>
  `${encodeSegment({ alg: "HS256", typ: "JWT" })}.${encodeSegment({ exp: expiresAtSeconds })}.signature`;

const validGuestToken = () => buildGuestToken(NOW_MS / 1000 + ONE_HOUR_SECONDS);
const expiredGuestToken = () => buildGuestToken(NOW_MS / 1000 - ONE_HOUR_SECONDS);

let storage: MemoryStorage;

function saveConversation(overrides: Record<string, unknown> = {}): void {
  storage.setItem(
    POINTER_KEY,
    JSON.stringify({
      conversationId: CONVERSATION_ID,
      createTime: NOW_MS / 1000 - 600,
      isFinalized: false,
      guestToken: validGuestToken(),
      agentId: "agent-1",
      welcomeData: { imageUrl: null },
      ...overrides,
    }),
  );
  storage.setItem(MESSAGES_KEY, "[]");
  storage.setItem(READ_STATE_KEY, "{}");
}

const createService = () =>
  new ChatService(BASE_URL, undefined, API_KEY, undefined, undefined, undefined, false, false);

const httpError = (status: number, errorKey?: string) => ({
  response: { status, data: errorKey ? { error_key: errorKey } : {} },
});

const errorResponse = (status: number, errorKey?: string) =>
  new Response(JSON.stringify(errorKey ? { error_key: errorKey } : {}), {
    status,
    headers: { "content-type": "application/json" },
  });

let fetchMock: Mock;

beforeEach(() => {
  storage = new MemoryStorage();
  vi.stubGlobal("localStorage", storage);
  vi.useFakeTimers();
  vi.setSystemTime(NOW_MS);
  mockedAxios.get.mockReset();
  mockedAxios.post.mockReset();
  mockedAxios.patch.mockReset();
  mockedAxios.get.mockRejectedValue(new Error("unexpected request"));
  fetchMock = vi.fn().mockRejectedValue(new Error("unexpected request"));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("restoring a saved conversation", () => {
  it("drops a conversation whose guest token has expired without contacting the server", () => {
    saveConversation({ guestToken: expiredGuestToken() });

    const service = createService();

    expect(service.getConversationId()).toBeNull();
    expect(service.getGuestToken()).toBeNull();
    expect(storage.getItem(POINTER_KEY)).toBeNull();
    expect(storage.getItem(MESSAGES_KEY)).toBeNull();
    expect(storage.getItem(READ_STATE_KEY)).toBeNull();
    expect(mockedAxios.get).not.toHaveBeenCalled();
  });

  it("drops a conversation that was already finalized", () => {
    saveConversation({ isFinalized: true });

    const service = createService();

    expect(service.getConversationId()).toBeNull();
    expect(storage.getItem(MESSAGES_KEY)).toBeNull();
  });

  it("keeps a conversation whose guest token is still valid", () => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });

    const service = createService();

    expect(service.getConversationId()).toBe(CONVERSATION_ID);
    expect(storage.getItem(MESSAGES_KEY)).toBe("[]");
  });
});

describe("checkConversationAvailability", () => {
  beforeEach(() => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
  });

  it("reports available while the server has the conversation in progress", async () => {
    mockedAxios.get.mockResolvedValueOnce({ data: { status: "in_progress", messages: [] } });

    await expect(createService().checkConversationAvailability()).resolves.toBe("available");
    expect(mockedAxios.get).toHaveBeenCalledWith(
      `${BASE_URL}/api/conversations/in-progress/poll/${CONVERSATION_ID}`,
      expect.objectContaining({ timeout: expect.any(Number) }),
    );
  });

  it("reports finalized once the server has finalized the conversation", async () => {
    mockedAxios.get.mockResolvedValueOnce({ data: { status: "finalized", messages: [] } });

    await expect(createService().checkConversationAvailability()).resolves.toBe("finalized");
  });

  it("reports finalized when the server refuses the check because the conversation ended", async () => {
    mockedAxios.get.mockRejectedValueOnce(httpError(400, "CONVERSATION_FINALIZED"));

    await expect(createService().checkConversationAvailability()).resolves.toBe("finalized");
  });

  it("reports unknown for a bare 404 that did not come from the GenAssist API", async () => {
    mockedAxios.get.mockRejectedValueOnce(httpError(404));

    await expect(createService().checkConversationAvailability()).resolves.toBe("unknown");
  });

  it("reports unavailable when the conversation no longer exists", async () => {
    mockedAxios.get.mockRejectedValueOnce(httpError(404, "AGENT_NOT_FOUND"));

    await expect(createService().checkConversationAvailability()).resolves.toBe("unavailable");
  });

  it("reports unknown when the server cannot be reached", async () => {
    mockedAxios.get.mockRejectedValueOnce({ code: "ERR_NETWORK" });

    await expect(createService().checkConversationAvailability()).resolves.toBe("unknown");
  });

  it("answers locally once the guest token has expired during the visit", async () => {
    const service = createService();
    vi.setSystemTime(NOW_MS + 2 * ONE_HOUR_SECONDS * 1000);

    await expect(service.checkConversationAvailability()).resolves.toBe("unavailable");
    expect(mockedAxios.get).not.toHaveBeenCalled();
  });
});

describe("sendMessage into a conversation that can no longer be continued", () => {
  beforeEach(() => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
  });

  it("clears the conversation and reports the refusal instead of showing it as finalized", async () => {
    const service = createService();
    const emitted: ChatMessage[] = [];
    service.setMessageHandler((message) => emitted.push(message));
    fetchMock.mockResolvedValueOnce(errorResponse(400, "CONVERSATION_FINALIZED"));

    await expect(service.sendMessage("Hello again")).rejects.toMatchObject({
      response: { status: 400 },
    });

    expect(service.getConversationId()).toBeNull();
    expect(emitted.some((message) => message.type === "finalized")).toBe(false);
  });

  it("clears the conversation when the guest token is rejected", async () => {
    const service = createService();
    fetchMock.mockResolvedValueOnce(errorResponse(401, "EXPIRED_TOKEN"));

    await expect(service.sendMessage("Hello again")).rejects.toBeTruthy();

    expect(service.getConversationId()).toBeNull();
  });

  it("keeps the conversation for refusals that do not end it", async () => {
    const service = createService();
    fetchMock.mockResolvedValueOnce(errorResponse(403, "RECAPTCHA_VERIFICATION_FAILED"));

    await expect(service.sendMessage("Hello again")).rejects.toBeTruthy();

    expect(service.getConversationId()).toBe(CONVERSATION_ID);
  });

  it("keeps a newer chat when a message sent to the old one is refused late", async () => {
    const service = createService();
    let refuse: (response: Response) => void = () => {};
    fetchMock.mockImplementationOnce(() => new Promise((resolve) => { refuse = resolve; }));

    const lateSend = service.sendMessage("Hello again");
    service.resetChatConversation();
    mockedAxios.post.mockResolvedValueOnce({ data: { conversation_id: "conversation-2" } });
    await service.startConversation();
    refuse(errorResponse(400, "CONVERSATION_FINALIZED"));

    await expect(lateSend).rejects.toBeTruthy();
    expect(service.getConversationId()).toBe("conversation-2");
  });
});

describe("agent-level lookups", () => {
  it("use the widget key even while a conversation guest token is held", async () => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
    const service = createService();
    mockedAxios.get.mockResolvedValue({ data: {} });

    await service.fetchAgentInfo();
    await service.fetchAgentChatLocales();

    for (const [, config] of mockedAxios.get.mock.calls) {
      expect(config.headers["x-api-key"]).toBe(API_KEY);
      expect(config.headers.Authorization).toBeUndefined();
    }
    expect(mockedAxios.get).toHaveBeenCalledTimes(2);
  });
});

describe("a visitor whose device clock runs two days fast", () => {
  const TWO_DAYS_MS = 2 * 24 * 60 * 60 * 1000;
  const uuidV7At = (ms: number): string => {
    const hex = ms.toString(16).padStart(12, "0") + "7abc8def0123456789ab";
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };

  it("judges the chat pass by the server's clock, before and after a reload", async () => {
    const serverNowMs = NOW_MS - TWO_DAYS_MS;
    mockedAxios.post.mockResolvedValueOnce({
      data: {
        conversation_id: uuidV7At(serverNowMs),
        guest_token: buildGuestToken(serverNowMs / 1000 + 24 * ONE_HOUR_SECONDS),
        agent_welcome_image_url: "https://cdn.example.test/welcome.png",
      },
    });
    const service = createService();

    await service.startConversation();

    expect(service.hasExpiredGuestToken()).toBe(false);
    expect(createService().getConversationId()).toBe(uuidV7At(serverNowMs));
  });
});

describe("requests made with a chat pass that has expired", () => {
  const expire = () => vi.setSystemTime(NOW_MS + 2 * ONE_HOUR_SECONDS * 1000);
  const withGoneHandler = () => {
    const service = createService();
    const onGone = vi.fn();
    service.setConversationGoneHandler(onGone);
    return { service, onGone };
  };

  beforeEach(() => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
  });

  it("does not send a read receipt and tells the widget the chat is gone", async () => {
    const { service, onGone } = withGoneHandler();
    expire();

    await service.markRead(5);

    expect(mockedAxios.patch).not.toHaveBeenCalled();
    expect(onGone).toHaveBeenCalledWith(CONVERSATION_ID, "unavailable");
    expect(service.getConversationId()).toBeNull();
  });

  it("stops a message before sending it", async () => {
    const { service, onGone } = withGoneHandler();
    const shown: ChatMessage[] = [];
    service.setMessageHandler((message) => shown.push(message));
    expire();

    await expect(service.sendMessage("Hello again")).rejects.toBeInstanceOf(ConversationGoneError);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(shown).toHaveLength(0);
    expect(onGone).toHaveBeenCalledTimes(1);
  });

  it("stops an upload before sending it", async () => {
    const { service, onGone } = withGoneHandler();
    expire();

    await expect(service.uploadFile(CONVERSATION_ID, {} as File)).rejects.toBeInstanceOf(ConversationGoneError);

    expect(mockedAxios.post).not.toHaveBeenCalled();
    expect(onGone).toHaveBeenCalledTimes(1);
  });

  it("tells the widget when the server says the chat no longer exists", async () => {
    const { service, onGone } = withGoneHandler();
    mockedAxios.patch.mockRejectedValueOnce(httpError(404, "CONVERSATION_NOT_FOUND"));

    await service.markRead(5);

    expect(onGone).toHaveBeenCalledWith(CONVERSATION_ID, "unavailable");
  });
});

describe("loading the agent's welcome image", () => {
  it("uses the widget key, not the chat pass", async () => {
    saveConversation();
    mockedAxios.get.mockRejectedValue(httpError(404, "FILE_NOT_FOUND"));

    createService();
    await Promise.resolve();

    const [url, config] = mockedAxios.get.mock.calls[0];
    expect(url).toContain("/welcome-image");
    expect(config.headers["x-api-key"]).toBe(API_KEY);
    expect(config.headers.Authorization).toBeUndefined();
  });
});

describe("dropping a saved chat", () => {
  it("also removes the older unscoped storage record", () => {
    storage.setItem(
      "genassist_conversation",
      JSON.stringify({ conversationId: CONVERSATION_ID, guestToken: expiredGuestToken() }),
    );

    createService();

    expect(storage.getItem("genassist_conversation")).toBeNull();
  });
});

describe("refusals that must not end a live chat", () => {
  beforeEach(() => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
  });

  it("keeps the chat when feedback is refused for a missing permission", async () => {
    const service = createService();
    const onGone = vi.fn();
    service.setConversationGoneHandler(onGone);
    mockedAxios.patch.mockRejectedValueOnce(httpError(403, "NOT_AUTHORIZED_ACCESS_RESOURCE"));

    await expect(service.addFeedback("message-1", "good")).rejects.toBeTruthy();

    expect(onGone).not.toHaveBeenCalled();
    expect(service.getConversationId()).toBe(CONVERSATION_ID);
  });

  it("ignores a late refusal that belongs to an earlier chat", async () => {
    const service = createService();
    const onGone = vi.fn();
    service.setConversationGoneHandler(onGone);
    let refuse: (reason: unknown) => void = () => {};
    mockedAxios.patch.mockImplementationOnce(() => new Promise((_, reject) => { refuse = reject; }));

    const receipt = service.markRead(5);
    service.resetChatConversation();
    refuse(httpError(404, "CONVERSATION_NOT_FOUND"));
    await receipt;

    expect(onGone).not.toHaveBeenCalled();
  });
});

describe("sendMessage over a streamed response", () => {
  const savedTurn = {
    id: CONVERSATION_ID,
    messages: [
      { id: "m-3", speaker: "customer", text: "Hello again", sequence_number: 3 },
      {
        id: "m-4",
        speaker: "agent",
        text: "Hi there",
        type: "message",
        create_time: NOW_MS / 1000,
        start_time: NOW_MS / 1000 - 1,
        end_time: NOW_MS / 1000,
        sequence_number: 4,
      },
    ],
  };

  const streamResponse = (...chunks: string[]) =>
    new Response(
      new ReadableStream({
        start(controller) {
          const encoder = new TextEncoder();
          chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)));
          controller.close();
        },
      }),
      { status: 200, headers: { "content-type": "text/event-stream" } },
    );

  const send = async (response: Response) => {
    const service = createService();
    const shown: ChatMessage[] = [];
    const anchored: unknown[] = [];
    const events: unknown[] = [];
    service.setMessageHandler((message) => shown.push(message));
    service.setMessageMetaHandler((meta) => anchored.push(meta));
    service.setStreamHandler((event) => events.push(event));
    fetchMock.mockResolvedValueOnce(response);
    const sending = service.sendMessage("Hello again");
    return { service, shown, anchored, events, sending };
  };

  beforeEach(() => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
  });

  it("reads the reply from the done frame and reports activity along the way", async () => {
    const done = JSON.stringify({ conversation: savedTurn });
    const { shown, anchored, events, sending } = await send(
      streamResponse('event: activity\ndata: {"kind": "knowledge", "phase": "start"}\n\n: ping\n\n', `event: done\ndata: ${done.slice(0, 20)}`, `${done.slice(20)}\n\n`),
    );

    await sending;

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${BASE_URL}/api/conversations/in-progress/update/${CONVERSATION_ID}`);
    expect(init.method).toBe("PATCH");
    expect(init.headers.Accept).toBe("text/event-stream");
    expect(init.headers.Authorization).toBe(`Bearer ${validGuestToken()}`);
    expect(events).toEqual([{ type: "activity", kind: "knowledge", phase: "start" }]);
    expect(shown.filter((message) => message.speaker === "agent").map((message) => message.text)).toEqual(["Hi there"]);
    expect(anchored).toEqual([{ client_id: shown[0].client_id, message_id: "m-3", sequence_number: 3 }]);
  });

  it("still takes the reply from a backend that answers with plain JSON", async () => {
    const { shown, anchored, sending } = await send(
      new Response(JSON.stringify(savedTurn), { status: 200, headers: { "content-type": "application/json" } }),
    );

    await sending;

    expect(shown.filter((message) => message.speaker === "agent").map((message) => message.text)).toEqual(["Hi there"]);
    expect(anchored).toEqual([{ client_id: shown[0].client_id, message_id: "m-3", sequence_number: 3 }]);
  });

  it("asks for plain JSON when the browser cannot read a streamed body", async () => {
    const json = new Response(JSON.stringify(savedTurn), { status: 200, headers: { "content-type": "application/json" } });
    vi.stubGlobal("Response", class {});
    const { shown, sending } = await send(json);

    await sending;

    expect(fetchMock.mock.calls[0][1].headers.Accept).toBeUndefined();
    expect(shown.filter((message) => message.speaker === "agent").map((message) => message.text)).toEqual(["Hi there"]);
  });

  it("turns an error frame into an error carrying the HTTP-style response", async () => {
    const { service, sending } = await send(
      streamResponse('event: error\ndata: {"error": "Service unavailable", "error_code": 503, "error_key": "SERVICE_BUSY"}\n\n'),
    );

    const error = await sending.catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(Error);
    expect(error).toMatchObject({ message: "Service unavailable", response: { status: 503, data: { error_key: "SERVICE_BUSY" } } });
    expect(service.getConversationId()).toBe(CONVERSATION_ID);
  });

  it("recognises an expired chat pass from a plain-text 401 body", async () => {
    const { service, sending } = await send(new Response("Token has expired", { status: 401 }));

    await expect(sending).rejects.toMatchObject({ response: { status: 401, data: "Token has expired" } });
    expect(service.getConversationId()).toBeNull();
  });

  it("fails without a response when the stream ends before done", async () => {
    const { sending } = await send(streamResponse('event: activity\ndata: {"kind": "tool", "phase": "start"}\n\n'));

    const error = await sending.catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(Error);
    expect((error as { response?: unknown }).response).toBeUndefined();
  });
});

describe("a chat whose socket joined its room after the reply went out", () => {
  const reply = {
    id: "m-4",
    speaker: "agent",
    text: "Hi there",
    type: "message",
    create_time: NOW_MS / 1000,
    start_time: NOW_MS / 1000 - 1,
    end_time: NOW_MS / 1000,
    sequence_number: 4,
  };
  const savedTurn = {
    id: CONVERSATION_ID,
    messages: [{ id: "m-3", speaker: "customer", text: "Hello again", sequence_number: 3 }, reply],
  };

  const createSocketService = () => {
    const service = new ChatService(BASE_URL, "wss://ws.example.test", API_KEY, undefined, undefined, undefined, true, false);
    const shown: ChatMessage[] = [];
    service.setMessageHandler((message) => shown.push(message));
    return { service, agentReplies: () => shown.filter((message) => message.speaker === "agent") };
  };

  beforeEach(() => {
    saveConversation({ welcomeData: { imageUrl: "https://cdn.example.test/welcome.png" } });
  });

  it("shows the reply from the update response", async () => {
    const { service, agentReplies } = createSocketService();
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify(savedTurn), { status: 200, headers: { "content-type": "application/json" } }),
    );

    await service.sendMessage("Hello again");

    expect(agentReplies()).toEqual([expect.objectContaining({ message_id: "m-4", text: "Hi there" })]);
  });

  it("shows the reply to a voice message from the update response", async () => {
    const { service, agentReplies } = createSocketService();
    mockedAxios.patch.mockResolvedValueOnce({ data: savedTurn });

    await service.sendAudioMessage(new Blob(["voice"]), "webm");

    expect(agentReplies()).toEqual([expect.objectContaining({ message_id: "m-4", text: "Hi there" })]);
  });

  it("keeps the server's time on a reply read from the response", async () => {
    const { service, agentReplies } = createSocketService();
    const isoReply = { ...reply, create_time: "2026-01-15T11:59:58Z" };
    mockedAxios.patch.mockResolvedValueOnce({ data: { ...savedTurn, messages: [savedTurn.messages[0], isoReply] } });

    await service.sendAudioMessage(new Blob(["voice"]), "webm");

    expect(agentReplies()[0].create_time).toBe(Date.parse("2026-01-15T11:59:58Z") / 1000);
  });

  it("shows nothing again on a turn the agent did not answer", async () => {
    const { service, agentReplies } = createSocketService();
    const unansweredTurn = { ...savedTurn, messages: [{ ...reply, sequence_number: 2 }, savedTurn.messages[0]] };
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify(unansweredTurn), { status: 200, headers: { "content-type": "application/json" } }),
    );

    await service.sendMessage("Hello again");

    expect(agentReplies()).toEqual([]);
  });

  it("does not show a reply after the visitor resets the chat while waiting for it", async () => {
    const { service, agentReplies } = createSocketService();
    let respond!: (response: Response) => void;
    fetchMock.mockReturnValueOnce(new Promise<Response>((resolve) => (respond = resolve)));

    const sending = service.sendMessage("Hello again");
    service.resetChatConversation();
    respond(new Response(JSON.stringify(savedTurn), { status: 200, headers: { "content-type": "application/json" } }));
    await sending;

    expect(agentReplies()).toEqual([]);
  });

  it("reads the agent's saved messages with their server ids", async () => {
    const { service } = createSocketService();
    mockedAxios.get.mockResolvedValueOnce({
      data: {
        status: "takeover",
        messages: [
          { ...reply, id: "m-2", create_time: "2026-01-15T11:59:00Z" },
          { id: "m-5", speaker: "", text: "", type: "takeover", start_time: 0, end_time: 0 },
          { ...reply, id: "m-6", text: "A supervisor here" },
        ],
      },
    });

    const saved = await service.fetchAgentMessages();

    expect(saved.map(({ message_id, speaker, text }) => ({ message_id, speaker, text }))).toEqual([
      { message_id: "m-2", speaker: "agent", text: "Hi there" },
      { message_id: "m-6", speaker: "agent", text: "A supervisor here" },
    ]);
    expect(saved[0].create_time).toBe(Date.parse("2026-01-15T11:59:00Z") / 1000);
  });
});
