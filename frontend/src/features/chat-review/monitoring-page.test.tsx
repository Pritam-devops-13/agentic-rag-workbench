import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import { PAGE_SIZE, type OrgChat, type OrgChatDetail, type ReviewEntry } from "@/lib/chat-review";
import { formatDateTime } from "@/lib/format";
import type { User } from "@/lib/types";

import MonitoringPage from "./monitoring-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const chat = (extra: Partial<OrgChat> = {}): OrgChat => ({
  conversation_id: "c1", member_id: "u2", member_name: "Bob Roy", member_email: "bob@example.com", title: "Refund policy", messages: 4,
  created_at: "2026-11-01T09:00:00Z", updated_at: "2026-11-02T10:30:00Z", ...extra
});
const detail = (extra: Partial<OrgChatDetail> = {}): OrgChatDetail => ({
  conversation_id: "c1", member_id: "u2", member_name: "Bob Roy", member_email: "bob@example.com", title: "Refund policy", notice: "Opening this chat was logged.",
  messages: [
    { seq: 1, role: "user", content: "What is the refund window?", agent: null, created_at: "2026-11-01T09:00:00Z" },
    { seq: 2, role: "assistant", content: "Thirty days.", agent: "billing", created_at: "2026-11-01T09:00:05Z" },
    { seq: 3, role: "user", content: "And for gifts?", agent: null, created_at: "2026-11-01T09:01:00Z" },
    { seq: 4, role: "assistant", content: "Sixty days.", agent: null, created_at: "2026-11-01T09:01:05Z" }
  ], ...extra
});
const entry = (extra: Partial<ReviewEntry> = {}): ReviewEntry => ({
  id: "v1", reviewer_id: "u1", reviewer_name: "Ada Lovelace", reviewer_email: "ada@example.com", project_id: null, conversation_id: "c1", member_id: "u2", member_name: "Bob Roy",
  turns_shown: 4, viewed_at: "2026-11-03T08:00:00Z", ...extra
});

let chats: OrgChat[] | ((url: URL) => OrgChat[] | Error);
let opened: OrgChatDetail | Error;
let reviews: ReviewEntry[] | ((url: URL) => ReviewEntry[] | Error);
let deletion: Error | null;

const calls = () => apiRequest.mock.calls.map(([path]) => String(path));
const detailCalls = () => apiRequest.mock.calls.filter(([path, init]) => /^\/org\/chats\/[^?]+/.test(String(path)) && (init as RequestInit | undefined)?.method !== "DELETE").map(([path]) => String(path));
const deleteCalls = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "DELETE").map(([path]) => String(path));

beforeEach(() => {
  apiRequest.mockReset();
  chats = [chat(), chat({ conversation_id: "c2", member_id: "u3", member_name: "Cara Owen", member_email: "cara@example.com", title: "Holiday rota", messages: 1 })];
  opened = detail();
  deletion = null;
  reviews = [entry(), entry({ id: "v2", project_id: "p1", reviewer_name: null, reviewer_email: "owner@example.com", member_id: "u3", member_name: "Cara Owen", turns_shown: 1 })];
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const url = new URL(path, "http://x");
    if (init?.method === "DELETE" && url.pathname.startsWith("/org/chats/")) { if (deletion) throw deletion; return undefined; }
    if (url.pathname === "/projects") return [{ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage: true } }];
    if (url.pathname === "/org/chats") { const rows = typeof chats === "function" ? chats(url) : chats; if (rows instanceof Error) throw rows; return rows; }
    if (url.pathname.startsWith("/org/chats/")) { if (opened instanceof Error) throw opened; return opened; }
    if (url.pathname === "/org/chat-reviews") { const rows = typeof reviews === "function" ? reviews(url) : reviews; if (rows instanceof Error) throw rows; return rows; }
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(cleanup);

const admin: User = { workos_id: "u9", tenant_id: "org_1", role: "admin", features: { access_admin: true } };
const member: User = { workos_id: "u1", tenant_id: "org_1", role: "member", features: { access_admin: false } };
const show = (as: User = admin) => render(<WorkspaceUserProvider user={as}><MonitoringPage /></WorkspaceUserProvider>);
const showList = async () => {
  show();
  await screen.findByRole("list", { name: "Chats" });
};

describe("MonitoringPage: who may use it", () => {
  it("says it is for administrators and makes no call for anyone else", () => {
    show(member);
    expect(screen.getByRole("alert")).toHaveTextContent(/Only administrators/);
    expect(screen.queryByRole("tab")).toBeNull();
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("is closed to someone with no feature list at all, and asks the server for nothing", () => {
    show({ workos_id: "u", tenant_id: "o", role: "admin" });
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(apiRequest).not.toHaveBeenCalled();
  });
});

describe("MonitoringPage: all chats", () => {
  it("lists the chats with their titles, whose they are, how long, and when they last moved", async () => {
    await showList();
    expect(screen.getByRole("heading", { name: "Monitoring", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "All chats" })).toHaveAttribute("aria-selected", "true");
    const rows = within(screen.getByRole("list", { name: "Chats" })).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Refund policy")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Bob Roy (bob@example.com)")).toBeInTheDocument();
    expect(within(rows[0]).getByText("4 messages")).toBeInTheDocument();
    expect(within(rows[0]).getByText(formatDateTime("2026-11-02T10:30:00Z"))).toBeInTheDocument();
    expect(within(rows[1]).getByText("1 message")).toBeInTheDocument();
    expect(calls()).toEqual([`/org/chats?limit=${PAGE_SIZE}&offset=0`]);
    expect(screen.queryByText("What is the refund window?")).toBeNull();
  });

  it("filters by a member and pages through the list", async () => {
    chats = (url) => {
      if (url.searchParams.get("member") === "u3") return [chat({ conversation_id: "c2", member_id: "u3", member_name: "Cara Owen", member_email: "cara@example.com", title: "Holiday rota" })];
      if (url.searchParams.get("offset") === String(PAGE_SIZE)) return [chat({ conversation_id: "z", title: "Second page" })];
      return Array.from({ length: PAGE_SIZE }, (_, i) => chat({ conversation_id: `c${i}`, member_id: i === 0 ? "u3" : "u2", member_name: i === 0 ? "Cara Owen" : "Bob Roy", member_email: null, title: `Chat ${i}` }));
    };
    await showList();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("Second page");
    expect(calls()).toContain(`/org/chats?limit=${PAGE_SIZE}&offset=${PAGE_SIZE}`);
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await screen.findByText("Chat 0");
    fireEvent.change(screen.getByLabelText("Member"), { target: { value: "u3" } });
    await screen.findByText("Holiday rota");
    expect(calls()).toContain(`/org/chats?member=u3&limit=${PAGE_SIZE}&offset=0`);
  });

  it("says when there are no chats, when the list is refused, and when the server is unavailable", async () => {
    chats = [];
    show();
    expect(await screen.findByText("No chats to show")).toBeInTheDocument();
    cleanup();
    chats = () => new ApiError("Forbidden", 403);
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only an administrator/);
    cleanup();
    chats = () => new ApiError("down", 503);
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent(/temporarily unavailable/i);
  });
});

describe("MonitoringPage: opening a chat", () => {
  const openFirst = () => fireEvent.click(screen.getByRole("button", { name: /^Open the chat Refund policy of Bob Roy/ }));

  it("asks first and reads nothing until the person says Continue", async () => {
    await showList();
    openFirst();
    const confirm = await screen.findByRole("group", { name: /Open this chat/ });
    expect(within(confirm).getByText("Opening this chat will be logged with your name. Continue?")).toBeInTheDocument();
    expect(detailCalls()).toEqual([]);
    expect(screen.queryByText("What is the refund window?")).toBeNull();
    fireEvent.click(within(confirm).getByRole("button", { name: "Continue" }));
    await screen.findByText("What is the refund window?");
    expect(detailCalls()).toEqual(["/org/chats/c1"]);
  });

  it("reads nothing when the person cancels", async () => {
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await screen.findByRole("list", { name: "Chats" });
    expect(detailCalls()).toEqual([]);
  });

  it("shows who said each message, the agent behind an answer, the time, and the server's notice", async () => {
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("note")).toHaveTextContent("Opening this chat was logged.");
    expect(screen.getByRole("heading", { name: "Refund policy" })).toBeInTheDocument();
    const [one, two, , four] = screen.getAllByRole("article");
    expect(within(one).getByText("Bob Roy")).toBeInTheDocument();
    expect(within(one).getByText("What is the refund window?")).toBeInTheDocument();
    expect(within(one).getByText(formatDateTime("2026-11-01T09:00:00Z"))).toBeInTheDocument();
    expect(within(two).getByText("Assistant (billing)")).toBeInTheDocument();
    expect(within(two).getByText("Thirty days.")).toBeInTheDocument();
    expect(within(four).getByText("Assistant")).toBeInTheDocument();
  });

  it("shows message text as plain text, never as markup", async () => {
    opened = detail({ messages: [{ seq: 1, role: "user", content: "<img src=x onerror=alert(1)> **bold**", agent: null, created_at: "2026-11-01T09:00:00Z" }] });
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect(await screen.findByText("<img src=x onerror=alert(1)> **bold**")).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
  });

  it.each([
    [403, /Only an administrator/],
    [404, /nothing to show/i],
    [503, /nothing was shown/i]
  ])("explains a %i clearly, and shows no text", async (status, message) => {
    opened = new ApiError("server words", status);
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText("What is the refund window?")).toBeNull();
  });
});

describe("MonitoringPage: deleting a chat", () => {
  const openChat = async () => {
    await showList();
    fireEvent.click(screen.getByRole("button", { name: /^Open the chat Refund policy of Bob Roy/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    await screen.findByText("What is the refund window?");
  };

  it("asks first, saying what it does, and deletes nothing until the administrator confirms", async () => {
    await openChat();
    fireEvent.click(screen.getByRole("button", { name: "Delete this chat" }));
    const confirm = await screen.findByRole("group", { name: /Delete this chat/ });
    expect(within(confirm).getByText(/permanently deletes the conversation for its owner/)).toBeInTheDocument();
    expect(within(confirm).getByText(/Refund policy, chat of Bob Roy \(bob@example.com\)/)).toBeInTheDocument();
    expect(deleteCalls()).toEqual([]);
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Delete this chat" })).toBeInTheDocument();
    expect(deleteCalls()).toEqual([]);
  });

  it("deletes it, closes the chat and reads the list again", async () => {
    await openChat();
    fireEvent.click(screen.getByRole("button", { name: "Delete this chat" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    await screen.findByRole("list", { name: "Chats" });
    expect(deleteCalls()).toEqual(["/org/chats/c1"]);
    expect(screen.queryByText("What is the refund window?")).toBeNull();
    await waitFor(() => expect(calls().filter((path) => path.startsWith("/org/chats?")).length).toBeGreaterThan(1));
  });

  it("shows the server's words when the deletion could not be logged, and keeps the chat open", async () => {
    deletion = new ApiError("Chats cannot be opened right now. Try again shortly.", 503);
    await openChat();
    fireEvent.click(screen.getByRole("button", { name: "Delete this chat" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Chats cannot be opened right now. Try again shortly.");
    expect(screen.getByText("What is the refund window?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete permanently" })).toBeEnabled();
  });

  it("says when the chat is already gone", async () => {
    deletion = new ApiError("Not found.", 404);
    await openChat();
    fireEvent.click(screen.getByRole("button", { name: "Delete this chat" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/already gone/);
  });
});

describe("MonitoringPage: the review log", () => {
  it("reads a deletion as who deleted it, when, and how many answers the chat had", async () => {
    reviews = [entry({ id: "d1", action: "deleted", turns_shown: 6 }), entry()];
    await showList();
    fireEvent.click(screen.getByRole("tab", { name: "Review log" }));
    const [deleted, opened] = within(await screen.findByRole("list", { name: "Review log" })).getAllByRole("listitem");
    expect(within(deleted).getByText("Deleted by Ada Lovelace")).toBeInTheDocument();
    expect(within(deleted).getByText("6 answers")).toBeInTheDocument();
    expect(within(deleted).getByText("Deleted")).toBeInTheDocument();
    expect(within(opened).getByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(opened).getByText("4 answers shown")).toBeInTheDocument();
  });

  const openLog = async () => {
    await showList();
    fireEvent.click(screen.getByRole("tab", { name: "Review log" }));
    return screen.findByRole("list", { name: "Review log" });
  };

  it("reads an administrator's reading as organization-wide, and a workspace owner's by workspace", async () => {
    const list = await openLog();
    const [wide, owner] = within(list).getAllByRole("listitem");
    expect(within(wide).getByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(wide).getByText("organization-wide")).toBeInTheDocument();
    expect(within(wide).getByText("Bob Roy")).toBeInTheDocument();
    expect(within(wide).getByText("4 answers shown")).toBeInTheDocument();
    expect(within(wide).getByText(formatDateTime("2026-11-03T08:00:00Z"))).toBeInTheDocument();
    expect(within(owner).getByText("owner@example.com")).toBeInTheDocument();
    await waitFor(() => expect(within(owner).getByText("Finance")).toBeInTheDocument());
    expect(within(owner).getByText("1 answer shown")).toBeInTheDocument();
    expect(calls()).toContain(`/org/chat-reviews?limit=${PAGE_SIZE}&offset=0`);
  });

  it("filters by a member", async () => {
    reviews = (url) => (url.searchParams.get("member") === "u3" ? [entry({ id: "v2", member_id: "u3", member_name: "Cara Owen" })] : [entry(), entry({ id: "v2", member_id: "u3", member_name: "Cara Owen" })]);
    await openLog();
    fireEvent.change(screen.getByLabelText("Member"), { target: { value: "u3" } });
    await waitFor(() => expect(calls()).toContain(`/org/chat-reviews?member=u3&limit=${PAGE_SIZE}&offset=0`));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Review log" })).getAllByRole("listitem")).toHaveLength(1));
  });

  it("says so when nothing has been opened, and when the log could not be read", async () => {
    reviews = [];
    await showList();
    fireEvent.click(screen.getByRole("tab", { name: "Review log" }));
    expect(await screen.findByText("Nothing has been opened yet")).toBeInTheDocument();
    cleanup();
    reviews = () => new ApiError("down", 503);
    await showList();
    fireEvent.click(screen.getByRole("tab", { name: "Review log" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/temporarily unavailable/i);
  });
});
