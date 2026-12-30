import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { Conversation, ConversationCan, ConversationDetail } from "@/lib/types";

import { SavedConversations } from "./saved-conversations";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));
vi.mock("@/features/chat/share-panel", () => ({
  SharePanel: ({ conversationId }: { conversationId: string }) => <div data-testid="share-panel">sharing {conversationId}</div>
}));

const conversation = (over: Partial<Conversation>): Conversation => ({
  id: "c1",
  title: "Refund policy",
  origin: "chat",
  message_count: 4,
  created_at: "2026-10-28T10:00:00Z",
  updated_at: "2026-10-28T11:00:00Z",
  owner_id: "alice",
  shared: false,
  ...over
});

const detail = (can: ConversationCan, over: Partial<Conversation> = {}, hasEarlier = false): ConversationDetail => ({
  conversation: conversation(over),
  can,
  has_earlier: hasEarlier,
  messages: [
    { seq: 1, role: "user", content: "What is the refund window?", source: "chat", agent: null, metadata: {}, created_at: "2026-10-28T10:00:00Z" },
    { seq: 2, role: "assistant", content: "Thirty days.", source: "chat", agent: null, metadata: {}, created_at: "2026-10-28T10:00:05Z" }
  ]
});

const OWNER: ConversationCan = { write: true, share: true, rename: true };
const GUEST_VIEWER: ConversationCan = { write: false, share: false, rename: false };

function serve(opts: { mine?: Conversation[]; shared?: Conversation[] | Error; opened?: ConversationDetail } = {}) {
  apiRequest.mockImplementation(async (path: string) => {
    if (path.startsWith("/conversations/page?scope=mine")) return { items: opts.mine ?? [conversation({}), conversation({ id: "c2", title: "Plan", shared: true })], next_cursor: null };
    if (path.startsWith("/conversations/page?scope=shared")) {
      if (opts.shared instanceof Error) throw opts.shared;
      return { items: opts.shared ?? [], next_cursor: null };
    }
    if (path.startsWith("/conversations/")) return opts.opened ?? detail(OWNER);
    return undefined;
  });
}

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("SavedConversations", () => {
  it("lists my conversations and marks the shared ones", async () => {
    serve();
    render(<SavedConversations onContinue={vi.fn()} />);
    expect(await screen.findByText("Refund policy")).toBeInTheDocument();
    expect(screen.getByText("Plan")).toBeInTheDocument();
    expect(screen.getAllByText("Shared")).toHaveLength(1);
  });

  it("explains an empty list and where conversations come from", async () => {
    serve({ mine: [] });
    render(<SavedConversations onContinue={vi.fn()} />);
    expect(await screen.findByText("No saved conversations yet")).toBeInTheDocument();
    expect(screen.getByText(/Save to my history/)).toBeInTheDocument();
  });

  it("shows what colleagues shared with me on its own tab", async () => {
    serve({ shared: [conversation({ id: "c9", title: "Budget talk", owner_id: "bob", shared: true })] });
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    fireEvent.click(screen.getByRole("tab", { name: "Shared with me" }));
    expect(await screen.findByText("Budget talk")).toBeInTheDocument();
    expect(screen.queryByText("Refund policy")).toBeNull();
    expect(apiRequest).toHaveBeenCalledWith("/conversations/page?scope=shared&limit=25");
  });

  it("says who shared each conversation and what I may do with it", async () => {
    serve({
      shared: [
        conversation({ id: "c9", title: "Budget talk", owner_id: "bob", shared: true, owner_name: "Pritam Prachurya", my_role: "editor" }),
        conversation({ id: "c8", title: "Hiring", owner_id: "eve", shared: true, owner_email: "eve@x.io", my_role: "viewer" }),
        conversation({ id: "c7", title: "Misc", owner_id: "dan", shared: true })
      ]
    });
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    fireEvent.click(screen.getByRole("tab", { name: "Shared with me" }));
    expect(await screen.findByText(/Shared by Pritam Prachurya · Can edit/)).toBeInTheDocument();
    expect(screen.getByText(/Shared by eve@x\.io · Can view/)).toBeInTheDocument();
    expect(screen.getByText(/Shared by A colleague/)).toBeInTheDocument();
  });

  it("does not add a 'Shared by' line to my own conversations", async () => {
    serve({});
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    expect(screen.queryByText(/Shared by/)).toBeNull();
  });

  it("tells the reader of a shared conversation who shared it and what they may do", async () => {
    serve({
      shared: [conversation({ id: "c9", title: "Budget talk", owner_id: "bob", shared: true, owner_name: "Pritam Prachurya", my_role: "viewer" })],
      opened: detail(GUEST_VIEWER, { id: "c9", owner_id: "bob", shared: true, owner_name: "Pritam Prachurya", my_role: "viewer" })
    });
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    fireEvent.click(screen.getByRole("tab", { name: "Shared with me" }));
    fireEvent.click(await screen.findByText("Budget talk"));
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent("Shared with you by Pritam Prachurya · you can view this conversation");
  });

  it("says sharing is off when the shared list is unavailable", async () => {
    serve({ shared: new ApiError("Sharing conversations is not enabled on this deployment.", 503) });
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    fireEvent.click(screen.getByRole("tab", { name: "Shared with me" }));
    expect(await screen.findByText(/not turned on for this workspace/)).toBeInTheDocument();
  });

  it("shows the model, tokens and time under a saved answer, and cached when it was", async () => {
    const opened = detail(OWNER);
    opened.messages[1] = { ...opened.messages[1], metadata: { model: "local", total_tokens: 42, latency_s: 1.5, cached: true } };
    serve({ opened });
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    expect(await screen.findByText("local · 42 tokens · 1.5s · cached")).toBeInTheDocument();
  });

  it("shows no stats line for an answer saved without them, or for a question", async () => {
    serve();
    const view = render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    await screen.findByText("Thirty days.");
    expect(view.container.querySelector(".answer-stats")).toBeNull();
  });

  it("opens a conversation, oldest message first", async () => {
    serve();
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    expect(await screen.findByText("What is the refund window?")).toBeInTheDocument();
    expect(screen.getByText("Thirty days.")).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/conversations/c1");
  });

  it("lets the owner continue and share", async () => {
    serve();
    const onContinue = vi.fn();
    render(<SavedConversations onContinue={onContinue} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Continue in chat" }));
    expect(onContinue).toHaveBeenCalledTimes(1);
    expect(onContinue.mock.calls[0][0].conversation.id).toBe("c1");
    expect(onContinue.mock.calls[0][0].messages).toHaveLength(2);

    expect(screen.queryByTestId("share-panel")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Share" }));
    expect(screen.getByTestId("share-panel")).toHaveTextContent("sharing c1");
  });

  it("gives a read-only guest neither Continue nor Share, and says why", async () => {
    serve({ shared: [conversation({ id: "c9", title: "Budget talk", owner_id: "bob", shared: true })], opened: detail(GUEST_VIEWER, { id: "c9", owner_id: "bob", shared: true }) });
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    fireEvent.click(screen.getByRole("tab", { name: "Shared with me" }));
    fireEvent.click(await screen.findByRole("button", { name: /Budget talk/ }));
    expect(await screen.findByText(/read this conversation but not add to it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue in chat" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
  });

  it("lets an editor continue but not share", async () => {
    serve({ opened: detail({ write: true, share: false, rename: false }, { owner_id: "bob", shared: true }) });
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    expect(await screen.findByRole("button", { name: "Continue in chat" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
  });

  it("says so when access was taken away", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path.startsWith("/conversations/page?scope=mine")) return { items: [conversation({})], next_cursor: null };
      throw new ApiError("Not found.", 404);
    });
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    expect(await screen.findByText(/not found, or you no longer have access/)).toBeInTheDocument();
  });

  it("loads earlier messages before the first one shown", async () => {
    serve({ opened: detail(OWNER, {}, true) });
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Load earlier messages" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/conversations/c1?before_seq=1"));
  });

  it("goes back to the list and refreshes it", async () => {
    serve();
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    await screen.findByText("Thirty days.");
    fireEvent.click(screen.getByRole("button", { name: "Back to the list" }));
    expect(await screen.findByRole("tab", { name: "Mine" })).toBeInTheDocument();
  });
});

describe("SavedConversations list", () => {
  const recent = (over: Partial<Conversation>) => conversation({ updated_at: new Date().toISOString(), ...over });

  it("groups conversations under the day they were last active", async () => {
    serve({ mine: [recent({}), conversation({ id: "old", title: "Old chat", updated_at: "2026-01-02T10:00:00Z" })] });
    render(<SavedConversations onContinue={vi.fn()} />);
    expect(await screen.findByRole("region", { name: "Today" })).toHaveTextContent("Refund policy");
    expect(screen.getByRole("region", { name: "Earlier" })).toHaveTextContent("Old chat");
  });

  it("searches on the server after a pause, and offers to clear a search with no match", async () => {
    serve();
    render(<SavedConversations onContinue={vi.fn()} />);
    await screen.findByText("Refund policy");
    apiRequest.mockImplementation(async (path: string) => path.includes("query=zzz") ? { items: [], next_cursor: null } : { items: [conversation({})], next_cursor: null });
    fireEvent.change(screen.getByLabelText("Search conversations"), { target: { value: " zzz " } });
    expect(await screen.findByText("No conversations match your search")).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/conversations/page?scope=mine&limit=25&query=zzz");
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(await screen.findByText("Refund policy")).toBeInTheDocument();
  });

  it("loads the next page under the same search", async () => {
    apiRequest.mockImplementation(async (path: string) => path.includes("cursor=abc")
      ? { items: [conversation({ id: "c5", title: "Second page" })], next_cursor: null }
      : { items: [conversation({})], next_cursor: "abc" });
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Load more conversations" }));
    expect(await screen.findByText("Second page")).toBeInTheDocument();
    expect(screen.getByText("Refund policy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more conversations" })).toBeNull();
  });

  it("tells an agent run from a chat", async () => {
    serve({ mine: [conversation({ origin: "agent", title: "Travel plan" })] });
    render(<SavedConversations onContinue={vi.fn()} />);
    expect(await screen.findByText(/Agent run/)).toBeInTheDocument();
  });
});

describe("OpenConversation rename and delete", () => {
  function open(onChanged = vi.fn()) {
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.startsWith("/conversations/page")) return { items: [conversation({})], next_cursor: null };
      if (init?.method === "PATCH") return conversation({ title: JSON.parse(String(init.body)).title });
      if (init?.method === "DELETE") return undefined;
      return detail(OWNER);
    });
    render(<SavedConversations onContinue={vi.fn()} onChanged={onChanged} />);
    return onChanged;
  }

  it("renames from the title, and tells the rest of the page", async () => {
    const onChanged = open();
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Rename conversation" }));
    fireEvent.change(screen.getByLabelText("Conversation title"), { target: { value: "  Refund rules " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("heading", { name: "Refund rules" })).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/conversations/c1", { method: "PATCH", body: JSON.stringify({ title: "Refund rules" }) });
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("does not delete until it is confirmed, and Keep it changes nothing", async () => {
    open();
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete conversation" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("This can't be undone");
    expect(apiRequest).not.toHaveBeenCalledWith("/conversations/c1", { method: "DELETE" });
    fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("deletes after confirmation and returns to the list", async () => {
    const onChanged = open();
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete conversation" }));
    const confirm = screen.getByRole("alertdialog");
    fireEvent.click(Array.from(confirm.querySelectorAll("button")).find((b) => /^Delete conversation$/.test(b.textContent ?? ""))!);
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/conversations/c1", { method: "DELETE" }));
    expect(await screen.findByRole("tab", { name: "Mine" })).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
  });

  it("keeps the conversation and says why when deleting fails", async () => {
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.startsWith("/conversations/page")) return { items: [conversation({})], next_cursor: null };
      if (init?.method === "DELETE") throw new ApiError("Not allowed.", 403);
      return detail(OWNER);
    });
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete conversation" }));
    fireEvent.click(Array.from(screen.getByRole("alertdialog").querySelectorAll("button")).find((b) => /^Delete conversation$/.test(b.textContent ?? ""))!);
    expect(await screen.findByText("Not allowed.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Refund policy" })).toBeInTheDocument();
  });

  it("offers neither to someone who may not rename it", async () => {
    apiRequest.mockImplementation(async (path: string) => path.startsWith("/conversations/page") ? { items: [conversation({})], next_cursor: null } : detail({ write: true, share: false, rename: false }, { owner_id: "bob" }));
    render(<SavedConversations onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /Refund policy/ }));
    await screen.findByRole("heading", { name: "Refund policy" });
    expect(screen.queryByRole("button", { name: "Rename conversation" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete conversation" })).toBeNull();
  });
});
