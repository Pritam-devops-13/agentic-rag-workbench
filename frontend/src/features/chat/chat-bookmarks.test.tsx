import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatPage from "./chat-page";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const CID = "c".repeat(32);
const mark = (seq: number, excerpt: string) => ({ seq, excerpt, created_at: "2026-11-13T00:00:00Z" });

/** What the server answers a question with: the answer, then where it saved the turn (the answer is the second message). */
function answer(extra: Record<string, unknown> = {}): Response {
  const done = { model: "haiku", total_tokens: 15, latency_s: 1, conversation_id: CID, history_saved: true, message_seq: 2, ...extra };
  const body = `event: token\ndata: ${JSON.stringify({ content: "Done." })}\n\nevent: done\ndata: ${JSON.stringify(done)}\n\n`;
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

let stored: ReturnType<typeof mark>[] = [];
const bookmarkCalls = (method: string) => apiRequest.mock.calls.filter((call) => (call[1] as RequestInit | undefined)?.method === method);

async function ask(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
  await screen.findAllByText("Done.");
}
const toggle = () => screen.getByRole("button", { name: /^Bookmarks/ });

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  stored = [];
  authenticatedFetch.mockImplementation(async () => answer());
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/chat/models") return { default: "haiku", models: ["haiku"] };
    if (path === `/conversations/${CID}/bookmarks` && !init?.method) return stored;
    if (path.startsWith(`/conversations/${CID}/bookmarks/`) && init?.method === "PUT") return mark(Number(path.split("/").pop()), "What is APISIX?");
    if (path.startsWith(`/conversations/${CID}/bookmarks/`) && init?.method === "DELETE") return undefined;
    return { items: [], next_cursor: null, has_more: false };
  });
});
afterEach(cleanup);

describe("Chat bookmarks", () => {
  it("offers to bookmark a question once it is saved, and keeps it in the panel", async () => {
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    expect(screen.queryByRole("button", { name: "Bookmark this question" })).toBeNull(); // nothing asked yet

    await ask("What is APISIX?");
    fireEvent.click(await screen.findByRole("button", { name: "Bookmark this question" }));

    await waitFor(() => expect(bookmarkCalls("PUT")).toHaveLength(1));
    expect(bookmarkCalls("PUT")[0][0]).toBe(`/conversations/${CID}/bookmarks/1`); // the question is the message before the answer
    expect(screen.getByRole("button", { name: "Remove bookmark" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("1 bookmarked")).toBeInTheDocument();

    fireEvent.click(toggle());
    const panel = screen.getByRole("complementary", { name: "Bookmarks" });
    expect(within(panel).getByRole("button", { name: "What is APISIX?" })).toBeInTheDocument();
  });

  it("offers no bookmark for a turn that was not saved, since there is nowhere to keep it", async () => {
    authenticatedFetch.mockImplementation(async () => answer({ history_saved: false, conversation_id: undefined, message_seq: undefined }));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("What is APISIX?");

    expect(screen.queryByRole("button", { name: /bookmark this question/i })).toBeNull();
  });

  it("says an unsaved chat cannot keep bookmarks, and how a saved one can", async () => {
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    fireEvent.click(toggle());
    expect(screen.getByText(/Bookmark a question with the bookmark button/)).toBeInTheDocument(); // saving is on by default

    fireEvent.click(screen.getByRole("checkbox", { name: /Save to my history/ }));
    expect(screen.getByText(/Bookmarks are kept with a saved chat/)).toBeInTheDocument();
  });

  it("shows a bookmark already kept for the question, and takes it off", async () => {
    stored = [mark(1, "What is APISIX?")];
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("What is APISIX?");

    const button = await screen.findByRole("button", { name: "Remove bookmark" });
    fireEvent.click(button);
    await waitFor(() => expect(bookmarkCalls("DELETE")).toHaveLength(1));
    expect(bookmarkCalls("DELETE")[0][0]).toBe(`/conversations/${CID}/bookmarks/1`);
    expect(await screen.findByRole("button", { name: "Bookmark this question" })).toHaveAttribute("aria-pressed", "false");
  });

  it("takes the person to the question when its bookmark is chosen", async () => {
    const scrollIntoView = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: scrollIntoView });
    try {
      render(<ChatPage />);
      await screen.findByRole("button", { name: /haiku/ });
      await ask("What is APISIX?");
      fireEvent.click(await screen.findByRole("button", { name: "Bookmark this question" }));
      await waitFor(() => expect(bookmarkCalls("PUT")).toHaveLength(1));
      fireEvent.click(toggle());

      fireEvent.click(within(screen.getByRole("complementary", { name: "Bookmarks" })).getByRole("button", { name: "What is APISIX?" }));

      const question = document.getElementById("question-1");
      expect(question).not.toBeNull();
      expect(scrollIntoView).toHaveBeenCalledWith({ block: "center", behavior: "smooth" });
      expect(scrollIntoView.mock.contexts[0]).toBe(question);
      expect(question).toHaveClass("message--flash"); // so the eye finds it
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("closes the panel from its own button", async () => {
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    fireEvent.click(toggle());

    fireEvent.click(screen.getByRole("button", { name: "Close bookmarks" }));

    expect(screen.queryByRole("complementary", { name: "Bookmarks" })).toBeNull();
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
  });
});
