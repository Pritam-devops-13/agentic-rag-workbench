import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import { PAGE_SIZE, type ReviewEntry } from "@/lib/chat-review";
import { formatDateTime } from "@/lib/format";

import ChatPage from "./chat-page";
import { ChatReviewNotice } from "./review-notice";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const TEXT = "Administrators and workspace owners may open your chats. Every opening is logged.";
const entry = (extra: Partial<ReviewEntry> = {}): ReviewEntry => ({
  id: "v1", reviewer_id: "u1", reviewer_name: "Ada Lovelace", reviewer_email: "ada@example.com", project_id: null, conversation_id: "c1", member_id: "me", member_name: "Me",
  turns_shown: 3, viewed_at: "2026-11-03T08:00:00Z", ...extra
});

let notice: unknown;
let mine: ReviewEntry[] | Error;
let projects: unknown;

const calls = () => apiRequest.mock.calls.map(([path]) => String(path));

beforeEach(() => {
  apiRequest.mockReset();
  notice = { enabled: true, text: TEXT };
  mine = [entry(), entry({ id: "v2", project_id: "p1", reviewer_name: null, reviewer_email: "owner@example.com", turns_shown: 1 })];
  projects = [{ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage: true } }];
  apiRequest.mockImplementation(async (path: string) => {
    const url = new URL(path, "http://x");
    if (url.pathname === "/chat-review/notice") { if (notice instanceof Error) throw notice; return notice; }
    if (url.pathname === "/chat-reviews/mine") { if (mine instanceof Error) throw mine; return mine; }
    if (url.pathname === "/projects") { if (projects instanceof Error) throw projects; return projects; }
    return { items: [], next_cursor: null, has_more: false };
  });
});
afterEach(cleanup);

describe("ChatReviewNotice", () => {
  it("shows the organization's notice as a line of text", async () => {
    render(<ChatReviewNotice />);
    expect(await screen.findByText(TEXT)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Who opened my chats" })).toHaveAttribute("aria-expanded", "false");
  });

  it("keeps a long notice to one line with a More to read the rest, and a short one as it is", async () => {
    const long = "This platform is for work. Administrators can read and delete all chats, and the owner of a workspace can read your chats with that workspace's agents, to check they are used for work. Every time one is opened or deleted it is logged.";
    notice = { enabled: true, text: long };
    render(<ChatReviewNotice />);
    const text = await screen.findByText(long);
    expect(text).toHaveClass("is-clamped");
    const more = screen.getByRole("button", { name: "More" });
    fireEvent.click(more);
    expect(text).not.toHaveClass("is-clamped");
    expect(screen.getByRole("button", { name: "Less" })).toHaveAttribute("aria-expanded", "true");
    cleanup();
    notice = { enabled: true, text: TEXT };
    render(<ChatReviewNotice />);
    expect(await screen.findByText(TEXT)).not.toHaveClass("is-clamped");
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  });

  it("shows nothing at all when the notice is off", async () => {
    notice = { enabled: false, text: TEXT };
    const { container } = render(<ChatReviewNotice />);
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("shows nothing at all when the call fails", async () => {
    notice = new ApiError("down", 503);
    const { container } = render(<ChatReviewNotice />);
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("shows who opened the chats in a dialog over the page, so it never pushes the conversation about, and closes it again", async () => {
    render(<ChatReviewNotice />);
    fireEvent.click(await screen.findByRole("button", { name: "Who opened my chats" }));
    const dialog = await screen.findByRole("dialog", { name: "Who opened my chats" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Who opened my chats" }));
    fireEvent.keyDown(await screen.findByRole("dialog", { name: "Who opened my chats" }), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Who opened my chats" }));
    const backdrop = (await screen.findByRole("dialog", { name: "Who opened my chats" })).parentElement as HTMLElement;
    fireEvent.mouseDown(backdrop);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("reads who opened the chats only when asked", async () => {
    render(<ChatReviewNotice />);
    await screen.findByText(TEXT);
    expect(calls()).toEqual(["/chat-review/notice"]);
    fireEvent.click(screen.getByRole("button", { name: "Who opened my chats" }));
    await screen.findByRole("list", { name: "People who opened my chats" });
    expect(calls()).toContain(`/chat-reviews/mine?limit=${PAGE_SIZE}&offset=0`);
    expect(screen.getByRole("button", { name: "Who opened my chats" })).toHaveAttribute("aria-expanded", "true");
  });

  it("lists who opened them: an administrator as such, an owner by workspace, with the time and the answers shown", async () => {
    render(<ChatReviewNotice />);
    fireEvent.click(await screen.findByRole("button", { name: "Who opened my chats" }));
    const list = await screen.findByRole("list", { name: "People who opened my chats" });
    const [admin, owner] = within(list).getAllByRole("listitem");
    expect(within(admin).getByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(admin).getByText("administrator")).toBeInTheDocument();
    expect(within(admin).getByText(formatDateTime("2026-11-03T08:00:00Z"))).toBeInTheDocument();
    expect(within(admin).getByText("3 answers shown")).toBeInTheDocument();
    expect(within(owner).getByText("owner@example.com")).toBeInTheDocument();
    await waitFor(() => expect(within(owner).getByText("owner of Finance")).toBeInTheDocument());
    expect(within(owner).getByText("1 answer shown")).toBeInTheDocument();
  });

  it("falls back to a general words when the workspace's name cannot be found", async () => {
    projects = new ApiError("off", 503);
    render(<ChatReviewNotice />);
    fireEvent.click(await screen.findByRole("button", { name: "Who opened my chats" }));
    const list = await screen.findByRole("list", { name: "People who opened my chats" });
    expect(within(list).getByText("owner of a workspace")).toBeInTheDocument();
  });

  it("says when an administrator deleted one of the person's chats", async () => {
    mine = [entry({ id: "d1", action: "deleted", turns_shown: 2 })];
    render(<ChatReviewNotice />);
    fireEvent.click(await screen.findByRole("button", { name: "Who opened my chats" }));
    const list = await screen.findByRole("list", { name: "People who opened my chats" });
    expect(within(list).getByText("Deleted by Ada Lovelace")).toBeInTheDocument();
    expect(within(list).getByText("2 answers")).toBeInTheDocument();
    expect(within(list).queryByText(/answers shown/)).toBeNull();
  });

  it("says nobody has opened them when the list is empty", async () => {
    mine = [];
    render(<ChatReviewNotice />);
    fireEvent.click(await screen.findByRole("button", { name: "Who opened my chats" }));
    expect(await screen.findByText("Nobody has opened your chats")).toBeInTheDocument();
  });

  it("says when the list could not be read, and closes again", async () => {
    mine = new ApiError("down", 503);
    render(<ChatReviewNotice />);
    const toggle = await screen.findByRole("button", { name: "Who opened my chats" });
    fireEvent.click(toggle);
    expect(await screen.findByRole("alert")).toHaveTextContent(/temporarily unavailable/i);
    fireEvent.click(toggle);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });
});

describe("ChatPage with the notice", () => {
  it("shows the notice beside the title and leaves the composer alone", async () => {
    render(<ChatPage />);
    expect(await screen.findByText(TEXT)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Chat", level: 1 })).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Message the assistant…")).toBeEnabled();
  });

  it("lets the person chat when the notice cannot be read", async () => {
    notice = new ApiError("down", 503);
    render(<ChatPage />);
    await waitFor(() => expect(calls()).toContain("/chat-review/notice"));
    expect(screen.queryByRole("button", { name: "Who opened my chats" })).toBeNull();
    fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: "hello" } });
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });
});
