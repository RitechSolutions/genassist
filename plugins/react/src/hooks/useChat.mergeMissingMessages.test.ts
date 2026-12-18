import { describe, expect, it } from "vitest";

import type { ChatMessage } from "../types";
import { mergeMissingMessages } from "./useChat";

const message = (overrides: Partial<ChatMessage>): ChatMessage => ({
  create_time: 1,
  start_time: 0,
  end_time: 0.01,
  speaker: "agent",
  text: "",
  ...overrides,
});

describe("mergeMissingMessages", () => {
  it("adds a reply that went out before the socket joined, after what the chat shows", () => {
    const shown = [message({ speaker: "customer", client_id: "c_1", text: "hello" })];
    const reply = message({ message_id: "m2", text: "Hi, how can I help?" });

    expect(mergeMissingMessages(shown, [reply])).toEqual([...shown, reply]);
  });

  it("does not repeat a reply the socket or the update response already showed", () => {
    const shown = [
      message({ speaker: "customer", message_id: "m1", text: "hello" }),
      message({ message_id: "m2", text: "Hi, how can I help?" }),
    ];

    expect(mergeMissingMessages(shown, [message({ message_id: "m2", text: "Hi, how can I help?" })])).toBe(shown);
  });

  it("keeps the saved order for several missing replies", () => {
    const shown = [message({ message_id: "m1" })];
    const saved = [message({ message_id: "m1" }), message({ message_id: "m3" }), message({ message_id: "m5" })];

    expect(mergeMissingMessages(shown, saved).map((m) => m.message_id)).toEqual(["m1", "m3", "m5"]);
  });

  it("puts a missed message before a visitor message the server saved after it", () => {
    const shown = [
      message({ message_id: "m1", sequence_number: 1 }),
      message({ speaker: "customer", message_id: "m9", sequence_number: 9, text: "are you there?" }),
    ];
    const saved = [message({ message_id: "m5", sequence_number: 5 }), message({ message_id: "m7", sequence_number: 7 })];

    expect(mergeMissingMessages(shown, saved).map((m) => m.message_id)).toEqual(["m1", "m5", "m7", "m9"]);
  });
});
