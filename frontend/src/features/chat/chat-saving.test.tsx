import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Conversation, ConversationDetail } from "@/lib/types";

import ChatPage from "./chat-page";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const CID = "a".repeat(32);

function stream(...frames: Array<[string, object]>): Response {
  const body = frames.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join("");
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

const answer = (extra: object = {}) =>
  stream(["token", { content: "Thirty days." }], ["done", { model: "m", total_tokens: 5, latency_s: 0.1, cached: false, ...extra }]);

const SAVED: Conversation = {
  id: CID,
  title: "Refund policy",
  origin: "chat",
  message_count: 2,
  created_at: "2026-10-28T10:00:00Z",
  updated_at: "2026-10-28T11:00:00Z",
  owner_id: "alice",
  shared: false
};

const opened: ConversationDetail = {
  conversation: SAVED,
  can: { write: true, share: true, rename: true },
  has_earlier: false,
  messages: [
    { seq: 1, role: "user", content: "What is the refund window?", source: "chat", agent: null, metadata: {}, created_at: "2026-10-28T10:00:00Z" },
    { seq: 2, role: "assistant", content: "Thirty days.", source: "chat", agent: null, metadata: {}, created_at: "2026-10-28T10:00:05Z" }
  ]
};

const bodies = () => authenticatedFetch.mock.calls.map((call) => JSON.parse(String((call[1] as RequestInit).body)));

async function ask(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
  });
  await screen.findAllByText("Thirty days.");
}

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  apiRequest.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
});
afterEach(cleanup);

describe("Chat saving", () => {
  it("saves a new chat to the user's history by default, and says so", async () => {
    authenticatedFetch.mockImplementation(async () => answer({ conversation_id: CID, history_saved: true }));
    render(<ChatPage />);
    expect(screen.getByLabelText("Save to my history")).toBeChecked();
    await ask("What is the refund window?");
    expect(bodies()[0]).toMatchObject({ question: "What is the refund window?", save_history: true });
    expect(bodies()[0].conversation_id).toBeUndefined();
  });

  it("does not save when the user turns it off", async () => {
    authenticatedFetch.mockImplementation(async () => answer());
    render(<ChatPage />);
    fireEvent.click(screen.getByLabelText("Save to my history"));
    await ask("hello");
    expect(bodies()[0].save_history).toBe(false);
  });

  it("continues the saved conversation on the next message instead of starting another", async () => {
    authenticatedFetch.mockImplementation(async () => answer({ conversation_id: CID, history_saved: true }));
    render(<ChatPage />);
    await ask("first");
    await waitFor(() => expect(screen.getByText(/Continuing/)).toBeInTheDocument());
    await ask("second");
    expect(bodies()[1]).toMatchObject({ question: "second", conversation_id: CID });
    expect(bodies()[1].save_history).toBeUndefined();
    expect(bodies()[1].history).toBeUndefined(); // the server loads the earlier turns itself
  });

  it("keeps sending the history itself when the answer was not saved", async () => {
    authenticatedFetch.mockImplementation(async () => answer({ conversation_id: CID, history_saved: false }));
    render(<ChatPage />);
    await ask("first");
    await ask("second");
    expect(bodies()[1].conversation_id).toBeUndefined();
    expect(bodies()[1].history).toHaveLength(2);
  });

  it("starts fresh after Start a new chat", async () => {
    authenticatedFetch.mockImplementation(async () => answer({ conversation_id: CID, history_saved: true }));
    render(<ChatPage />);
    await ask("first");
    fireEvent.click(await screen.findByRole("button", { name: "Start a new chat" }));
    expect(screen.queryByText(/Continuing/)).toBeNull();
    await ask("fresh");
    expect(bodies()[1].conversation_id).toBeUndefined();
    expect(bodies()[1].save_history).toBe(true);
  });

  it("reopens a saved conversation in the chat and continues it", async () => {
    apiRequest.mockImplementation(async (path: string) => path.startsWith("/conversations/page?") ? { items: [SAVED], next_cursor: null, has_more: false } : (path === "/conversations?scope=mine" ? [SAVED] : opened));
    authenticatedFetch.mockImplementation(async () => answer({ conversation_id: CID, history_saved: true }));
    render(<ChatPage />);
    fireEvent.click(screen.getByRole("button", { name: /History/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Continue in chat" }));
    expect(await screen.findByText(/Continuing “Refund policy”/)).toBeInTheDocument();
    expect(screen.getByText("What is the refund window?")).toBeInTheDocument();
    expect(screen.queryByLabelText("Save to my history")).toBeNull();
    await ask("and after a late payment?");
    expect(bodies()[0]).toMatchObject({ conversation_id: CID });
    expect(bodies()[0].history).toBeUndefined();
  });

  it("has no list of conversations beside the chat: History is its own tab", async () => {
    render(<ChatPage />);
    await screen.findByPlaceholderText("Message the assistant…");
    expect(screen.queryByRole("complementary", { name: /conversations/i })).toBeNull();
    expect(screen.queryByText("Recent conversations")).toBeNull();
    expect(apiRequest.mock.calls.some((call) => String(call[0]).startsWith("/conversations/page"))).toBe(false); // nothing loads a list until History is opened
  });

});
