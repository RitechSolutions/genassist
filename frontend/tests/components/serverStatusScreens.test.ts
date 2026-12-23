import { createElement, type FC } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const useConnectionRecovery = vi.fn();
vi.mock("@/hooks/useConnectionRecovery", () => ({ useConnectionRecovery }));

const { default: ServerDownPage } = await import("@/components/ServerDownPage");
const { default: ServerStatusBanner } = await import("@/components/ServerStatusBanner");

const render = (component: FC, problem: "offline" | "server", secondsUntilRetry: number | null) => {
  useConnectionRecovery.mockReturnValue({
    isDown: true,
    problem,
    checking: false,
    secondsUntilRetry,
    lastCheckedAt: null,
    retryNow: vi.fn(),
  });
  return renderToStaticMarkup(createElement(component));
};

/** Text of the role="alert" element, which holds no nested element of its own type. */
const alertText = (html: string) =>
  html.match(/<(\w+) role="alert"[^>]*>(.*?)<\/\1>/)?.[2].replace(/<[^>]+>/g, " ") ?? "";

beforeEach(() => vi.clearAllMocks());

describe.each([
  ["ServerDownPage", ServerDownPage],
  ["ServerStatusBanner", ServerStatusBanner],
])("%s", (_name, component) => {
  it("announces the problem but keeps the countdown out of live regions", () => {
    const html = render(component, "server", 9);
    expect(html).toContain("Reconnecting in 9s");
    expect(html).not.toContain("aria-live");
    expect(html.match(/role="alert"/g)).toHaveLength(1);
    expect(alertText(html)).toContain("reach the server");
    expect(alertText(html)).not.toContain("Reconnecting in");
  });
});

describe("Reload page", () => {
  it("is offered when the server is down but not while offline", () => {
    expect(render(ServerDownPage, "server", 5)).toContain("Reload page");
    expect(render(ServerDownPage, "offline", null)).not.toContain("Reload page");
  });
});
