import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import { PAGE_SIZE, type ReviewEntry, type WorkspaceChat, type WorkspaceChatDetail } from "@/lib/chat-review";
import { formatDateTime } from "@/lib/format";
import type { User } from "@/lib/types";

import WorkspaceChatsPage from "./workspace-chats-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const workspace = (id: string, name: string, manage: boolean): Workspace => ({ id, name, description: "", collection_count: 1, can: { edit: true, manage } });
const chat = (extra: Partial<WorkspaceChat> = {}): WorkspaceChat => ({
  conversation_id: "c1", member_id: "u2", member_name: "Bob Roy", member_email: "bob@example.com", agents: ["triage", "billing"], turns: 3,
  first_at: "2026-11-01T09:00:00Z", last_at: "2026-11-02T10:30:00Z", ...extra
});
const detail = (extra: Partial<WorkspaceChatDetail> = {}): WorkspaceChatDetail => ({
  conversation_id: "c1", member_id: "u2", member_name: "Bob Roy", member_email: "bob@example.com", notice: "Only answers of this workspace's agents are shown.",
  turns: [
    { seq: 2, agent: "triage", question: "Where is my invoice?", answer: "It was sent on Monday.", created_at: "2026-11-01T09:05:00Z" },
    { seq: 4, agent: "billing", question: null, answer: "Your balance is zero.", created_at: "2026-11-02T10:30:00Z" }
  ], ...extra
});
const entry = (extra: Partial<ReviewEntry> = {}): ReviewEntry => ({
  id: "v1", reviewer_id: "u1", reviewer_name: "Ada Lovelace", reviewer_email: "ada@example.com", project_id: "p1", conversation_id: "c1", member_id: "u2", member_name: "Bob Roy",
  turns_shown: 2, viewed_at: "2026-11-03T08:00:00Z", ...extra
});

let workspaces: Workspace[] | Error;
let chats: WorkspaceChat[] | ((url: URL) => WorkspaceChat[] | Error);
let opened: WorkspaceChatDetail | Error;
let reviews: ReviewEntry[] | Error;

const calls = () => apiRequest.mock.calls.map(([path]) => String(path));
const detailCalls = () => calls().filter((path) => /\/agent-chats\/[^?]+/.test(path));

beforeEach(() => {
  apiRequest.mockReset();
  workspaces = [workspace("p1", "Finance", true), workspace("p2", "People", true), workspace("p3", "Legal", false)];
  chats = [chat(), chat({ conversation_id: "c2", member_id: "u3", member_name: "Cara Owen", member_email: "cara@example.com", agents: ["triage"], turns: 1, last_at: "2026-11-03T07:00:00Z" })];
  opened = detail();
  reviews = [entry()];
  apiRequest.mockImplementation(async (path: string) => {
    const url = new URL(path, "http://x");
    if (url.pathname === "/projects") { if (workspaces instanceof Error) throw workspaces; return workspaces; }
    const parts = url.pathname.split("/").filter(Boolean);
    if (parts[0] === "projects" && parts[2] === "agent-chats" && parts[3]) { if (opened instanceof Error) throw opened; return opened; }
    if (parts[0] === "projects" && parts[2] === "agent-chats") { const rows = typeof chats === "function" ? chats(url) : chats; if (rows instanceof Error) throw rows; return rows; }
    if (parts[0] === "projects" && parts[2] === "agent-chat-reviews") { if (reviews instanceof Error) throw reviews; return reviews; }
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(cleanup);

const member: User = { workos_id: "u1", tenant_id: "org_1", role: "member", features: { access_admin: false } };
const admin: User = { workos_id: "u9", tenant_id: "org_1", role: "admin", features: { access_admin: true } };
const show = async (as: User = member) => {
  render(<WorkspaceUserProvider user={as}><WorkspaceChatsPage /></WorkspaceUserProvider>);
  await waitFor(() => expect(screen.queryByRole("status", { name: "Loading workspaces" })).toBeNull());
};
const showList = async (as: User = member) => {
  await show(as);
  await screen.findByRole("list", { name: "Chats" });
};

describe("WorkspaceChatsPage: who may use it", () => {
  it("tells someone who owns no workspace that it is for owners, and reads no chats", async () => {
    workspaces = [workspace("p3", "Legal", false)];
    await show();
    expect(screen.getByRole("alert")).toHaveTextContent(/Only workspace owners/);
    expect(screen.queryByLabelText("Workspace")).toBeNull();
    expect(calls()).toEqual(["/projects"]);
  });

  it("limits the workspace choice to the ones the person owns", async () => {
    await showList();
    const options = within(screen.getByLabelText("Workspace")).getAllByRole("option").map((option) => option.textContent);
    expect(options).toEqual(["Finance", "People"]);
    expect(calls().filter((path) => path.includes("/agent-chats"))).toEqual([`/projects/p1/agent-chats?limit=${PAGE_SIZE}&offset=0`]);
  });

  it("lets an administrator choose any workspace", async () => {
    await showList(admin);
    const options = within(screen.getByLabelText("Workspace")).getAllByRole("option").map((option) => option.textContent);
    expect(options).toEqual(["Finance", "People", "Legal"]);
  });

  it("says when the workspaces could not be read, and tries again", async () => {
    workspaces = new ApiError("Workspaces are not enabled.", 503);
    await show();
    expect(screen.getByRole("alert")).toHaveTextContent(/not enabled/i);
    workspaces = [workspace("p1", "Finance", true)];
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByRole("list", { name: "Chats" });
  });
});

describe("WorkspaceChatsPage: the list", () => {
  it("shows who, which agents, how many answers and the last activity, and nothing that was said", async () => {
    await showList();
    const rows = within(screen.getByRole("list", { name: "Chats" })).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Bob Roy (bob@example.com)")).toBeInTheDocument();
    expect(within(rows[0]).getByText("triage and billing")).toBeInTheDocument();
    expect(within(rows[0]).getByText("3 answers")).toBeInTheDocument();
    expect(within(rows[0]).getByText(formatDateTime("2026-11-02T10:30:00Z"))).toBeInTheDocument();
    expect(within(rows[1]).getByText("1 answer")).toBeInTheDocument();
    expect(screen.queryByText("Where is my invoice?")).toBeNull();
  });

  it("says so when there are no chats", async () => {
    chats = [];
    await show();
    expect(await screen.findByText("No chats to show")).toBeInTheDocument();
  });

  it("reads the list of the other workspace when it is chosen", async () => {
    await showList();
    fireEvent.change(screen.getByLabelText("Workspace"), { target: { value: "p2" } });
    await waitFor(() => expect(calls()).toContain(`/projects/p2/agent-chats?limit=${PAGE_SIZE}&offset=0`));
  });

  it("filters by a member chosen from the people in the list, and keeps the others to choose from", async () => {
    chats = (url) => (url.searchParams.get("member") === "u3" ? [chat({ conversation_id: "c2", member_id: "u3", member_name: "Cara Owen", member_email: "cara@example.com" })] : [chat(), chat({ conversation_id: "c2", member_id: "u3", member_name: "Cara Owen", member_email: "cara@example.com" })]);
    await showList();
    const select = screen.getByLabelText("Member");
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Everyone", "Bob Roy (bob@example.com)", "Cara Owen (cara@example.com)"]);
    fireEvent.change(select, { target: { value: "u3" } });
    await waitFor(() => expect(calls()).toContain(`/projects/p1/agent-chats?member=u3&limit=${PAGE_SIZE}&offset=0`));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Chats" })).getAllByRole("listitem")).toHaveLength(1));
    expect(within(screen.getByLabelText("Member")).getAllByRole("option")).toHaveLength(3);
  });

  it("pages through a long list", async () => {
    const page = (n: number) => Array.from({ length: PAGE_SIZE }, (_, i) => chat({ conversation_id: `c${n}-${i}`, member_name: `Person ${n}-${i}` }));
    chats = (url) => (url.searchParams.get("offset") === "0" ? page(1) : [chat({ conversation_id: "last", member_name: "Last One" })]);
    await showList();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Chats" })).getByText(/Last One/)).toBeInTheDocument());
    expect(calls()).toContain(`/projects/p1/agent-chats?limit=${PAGE_SIZE}&offset=${PAGE_SIZE}`);
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Chats" })).getAllByText(/Person 1-/).length).toBeGreaterThan(0));
  });

  it("says when the list is refused or could not be read", async () => {
    chats = () => new ApiError("Forbidden", 403);
    await show();
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only an owner of this workspace/);
    chats = () => new ApiError("down", 503);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/temporarily unavailable/i));
  });
});

describe("WorkspaceChatsPage: opening a chat", () => {
  const openFirst = () => fireEvent.click(screen.getAllByRole("button", { name: /^Open the chat of Bob Roy/ })[0]);

  it("asks first, says it is logged, and reads nothing until the person says Continue", async () => {
    await showList();
    openFirst();
    const confirm = await screen.findByRole("group", { name: /Open this chat/ });
    expect(within(confirm).getByText("Opening this chat will be logged with your name. Continue?")).toBeInTheDocument();
    expect(detailCalls()).toEqual([]);
    expect(screen.queryByText("Where is my invoice?")).toBeNull();
    fireEvent.click(within(confirm).getByRole("button", { name: "Continue" }));
    await screen.findByText("Where is my invoice?");
    expect(detailCalls()).toEqual(["/projects/p1/agent-chats/c1"]);
  });

  it("goes back to the list without reading anything when the person cancels", async () => {
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await screen.findByRole("list", { name: "Chats" });
    expect(detailCalls()).toEqual([]);
  });

  it("shows each answer with its agent and time, the question it answered, and the server's notice", async () => {
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("note")).toHaveTextContent("Only answers of this workspace's agents are shown.");
    const [first, second] = screen.getAllByRole("article");
    expect(within(first).getByText("triage")).toBeInTheDocument();
    expect(within(first).getByText(formatDateTime("2026-11-01T09:05:00Z"))).toBeInTheDocument();
    expect(within(first).getByText("Where is my invoice?")).toBeInTheDocument();
    expect(within(first).getByText("It was sent on Monday.")).toBeInTheDocument();
    expect(within(second).getByText("billing")).toBeInTheDocument();
    expect(within(second).getByText("The question is not available.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back to the list" }));
    await screen.findByRole("list", { name: "Chats" });
  });

  it("asks again for the next chat that is opened", async () => {
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    await screen.findByText("Where is my invoice?");
    fireEvent.click(screen.getByRole("button", { name: "Back to the list" }));
    fireEvent.click(await screen.findByRole("button", { name: /^Open the chat of Cara Owen/ }));
    expect(await screen.findByText(/will be logged with your name/)).toBeInTheDocument();
    expect(detailCalls()).toHaveLength(1);
  });

  it.each([
    [403, /Only an owner of this workspace/],
    [404, /nothing to show/i],
    [503, /nothing was shown/i]
  ])("explains a %i clearly, and shows no text", async (status, message) => {
    opened = new ApiError("server words", status);
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText("Where is my invoice?")).toBeNull();
    expect(screen.getByRole("button", { name: "Back to the list" })).toBeInTheDocument();
  });

  it("offers to try again after a 503, which then shows the chat", async () => {
    opened = new ApiError("down", 503);
    await showList();
    openFirst();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    await screen.findByRole("alert");
    opened = detail();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Where is my invoice?");
  });
});

describe("WorkspaceChatsPage: the review log", () => {
  const openLog = async () => {
    await showList();
    fireEvent.click(screen.getByRole("tab", { name: "Review log" }));
  };

  it("lists who opened a chat of the workspace, whose chat, when, and how many answers were shown", async () => {
    await openLog();
    const list = await screen.findByRole("list", { name: "Review log" });
    expect(screen.getByRole("tab", { name: "Review log" })).toHaveAttribute("aria-selected", "true");
    expect(within(list).getByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(list).getByText("Bob Roy")).toBeInTheDocument();
    expect(within(list).getByText(formatDateTime("2026-11-03T08:00:00Z"))).toBeInTheDocument();
    expect(within(list).getByText("2 answers shown")).toBeInTheDocument();
    expect(calls()).toContain(`/projects/p1/agent-chat-reviews?limit=${PAGE_SIZE}&offset=0`);
  });

  it("says so when nothing has been opened, and when the log is refused", async () => {
    reviews = [];
    await openLog();
    expect(await screen.findByText("Nothing has been opened yet")).toBeInTheDocument();
    cleanup();
    apiRequest.mockClear();
    reviews = new ApiError("Forbidden", 403);
    await openLog();
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only an owner of this workspace/);
  });
});
