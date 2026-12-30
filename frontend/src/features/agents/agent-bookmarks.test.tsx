import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentChat } from "./agent-chat";
import { done, sse } from "./stream-fixtures";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const CID = "d".repeat(32);
const mark = (seq: number, excerpt: string) => ({ seq, excerpt, created_at: "2026-11-13T00:00:00Z" });
const bookmarkCalls = (method: string) => apiRequest.mock.calls.filter((call) => (call[1] as RequestInit | undefined)?.method === method);

async function ask(text: string) {
  fireEvent.change(screen.getByLabelText("Task"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Run agent" })); });
}
const toggle = () => screen.getByRole("button", { name: /^Bookmarks/ });

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  authenticatedFetch.mockImplementation(async () => sse(done({ final_answer: "Agent answer", conversation_id: CID, history_saved: true, message_seq: 2 })));
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/agents") return [];
    if (path === "/chat/models") return { default: "luna", models: ["haiku", "luna"] };
    if (path === `/conversations/${CID}/bookmarks` && !init?.method) return [];
    if (path.startsWith(`/conversations/${CID}/bookmarks/`) && init?.method === "PUT") return mark(Number(path.split("/").pop()), "Investigate latency");
    if (path.startsWith(`/conversations/${CID}/bookmarks/`) && init?.method === "DELETE") return undefined;
    return {};
  });
});
afterEach(cleanup);

describe("Agent chat bookmarks", () => {
  it("bookmarks the question of a finished run and lists it in the panel", async () => {
    render(<AgentChat />);
    await ask("Investigate latency");
    await screen.findByText("Agent answer");

    fireEvent.click(await screen.findByRole("button", { name: "Bookmark this question" }));

    await waitFor(() => expect(bookmarkCalls("PUT")).toHaveLength(1));
    expect(bookmarkCalls("PUT")[0][0]).toBe(`/conversations/${CID}/bookmarks/1`);
    fireEvent.click(toggle());
    expect(within(screen.getByRole("complementary", { name: "Bookmarks" })).getByRole("button", { name: "Investigate latency" })).toBeInTheDocument();
  });

  it("offers no bookmark while the run is still going, or when the turn was not saved", async () => {
    authenticatedFetch.mockImplementation(async () => sse(done({ final_answer: "Agent answer", conversation_id: CID, history_saved: false })));
    render(<AgentChat />);
    await ask("Investigate latency");
    await screen.findByText("Agent answer");

    expect(screen.queryByRole("button", { name: /bookmark this question/i })).toBeNull();
  });

  it("takes the person to the question when its bookmark is chosen", async () => {
    const scrollIntoView = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: scrollIntoView });
    try {
      render(<AgentChat />);
      await ask("Investigate latency");
      await screen.findByText("Agent answer");
      fireEvent.click(await screen.findByRole("button", { name: "Bookmark this question" }));
      await waitFor(() => expect(bookmarkCalls("PUT")).toHaveLength(1));
      fireEvent.click(toggle());

      fireEvent.click(within(screen.getByRole("complementary", { name: "Bookmarks" })).getByRole("button", { name: "Investigate latency" }));

      expect(scrollIntoView.mock.contexts[0]).toBe(document.getElementById("question-1"));
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("starts a new conversation with no bookmarks", async () => {
    render(<AgentChat />);
    await ask("Investigate latency");
    await screen.findByText("Agent answer");
    fireEvent.click(await screen.findByRole("button", { name: "Bookmark this question" }));
    await waitFor(() => expect(bookmarkCalls("PUT")).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: /New conversation/ }));

    expect(screen.queryByLabelText(/bookmarked/)).toBeNull();
  });
});
