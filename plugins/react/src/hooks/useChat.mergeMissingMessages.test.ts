import { describe, expect, it } from "vitest";

import type { ChatMessage } from "../types";
import { mergeMissingMessages } from "./useChat";

const T0 = Date.UTC(2026, 0, 15, 12, 0, 0);

/** A UUIDv7 like the server's: its first 48 bits are the time it was created. */
const idAt = (ms: number, n = 0): string => {
  const hex = ms.toString(16).padStart(12, "0") + "7" + n.toString(16).padStart(19, "0");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
};

const message = (overrides: Partial<ChatMessage>): ChatMessage => ({
  create_time: T0 / 1000,
  start_time: 0,
  end_time: 0.01,
  speaker: "agent",
  text: "",
  ...overrides,
});

const saved = (ms: number, text = "") => message({ message_id: idAt(ms), text });

describe("mergeMissingMessages", () => {
  it("adds the reply to the visitor's message that has not been confirmed yet", () => {
    const shown = [message({ speaker: "customer", client_id: "c_1", text: "hello", create_time: T0 / 1000 })];
    const reply = saved(T0 + 1500, "Hi, how can I help?");

    expect(mergeMissingMessages(shown, [reply])).toEqual([...shown, reply]);
  });

  it("does not repeat a reply the socket or the update response already showed", () => {
    const shown = [message({ speaker: "customer", message_id: idAt(T0) }), saved(T0 + 1000, "Hi")];

    expect(mergeMissingMessages(shown, [saved(T0 + 1000, "Hi")])).toBe(shown);
  });

  it("leaves out saved messages older than the newest one the chat shows", () => {
    const shown = [saved(T0 + 5000, "newest shown")];
    const missed = saved(T0 + 6000, "missed");

    const merged = mergeMissingMessages(shown, [saved(T0 + 1000), saved(T0 + 2000), shown[0], missed]);

    expect(merged).toEqual([...shown, missed]);
  });

  it("adds nothing when the stored history is lost and the chat shows nothing", () => {
    const shown: ChatMessage[] = [];

    expect(mergeMissingMessages(shown, [saved(T0 + 1000), saved(T0 + 2000)])).toBe(shown);
  });

  it("compares a message from this device on the server clock", () => {
    const sentAt = T0 / 1000;
    const shown = [message({ speaker: "customer", client_id: "c_1", create_time: sentAt })];
    const serverAhead = 3000;
    const before = saved(T0 + serverAhead - 500, "sent before the visitor's message");
    const reply = saved(T0 + serverAhead + 800, "reply");

    expect(mergeMissingMessages(shown, [before, reply], serverAhead)).toEqual([...shown, reply]);
  });

  it("keeps the saved order for several missing replies", () => {
    const shown = [saved(T0)];
    const missed = [saved(T0), saved(T0 + 1000), saved(T0 + 2000)];

    expect(mergeMissingMessages(shown, missed).map((m) => m.message_id)).toEqual(missed.map((m) => m.message_id));
  });
});
