import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Conversation } from "@/lib/types";

import { ConversationRail } from "./conversation-rail";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const row = (over: Partial<Conversation>): Conversation => ({
  id: "c1", title: "Refund policy", origin: "chat", message_count: 1, created_at: "2026-10-28T10:00:00Z", updated_at: "2026-10-28T11:00:00Z", owner_id: "u", shared: false, ...over
});

beforeEach(() => {
  apiRequest.mockReset();
  apiRequest.mockResolvedValue({ items: [row({}), row({ id: "c2", title: "Plan", message_count: 3, shared: true })], next_cursor: null, has_more: false });
});
afterEach(cleanup);

describe("ConversationRail", () => {
  it("marks the open conversation and opens another on click", async () => {
    const onOpen = vi.fn();
    render(<ConversationRail onOpen={onOpen} onNew={vi.fn()} disabled={false} refreshKey={null} activeId="c2" />);
    const open = await screen.findByRole("button", { name: /Plan/ });
    expect(open).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("button", { name: /Refund policy/ })).not.toHaveAttribute("aria-current");
    fireEvent.click(screen.getByRole("button", { name: /Refund policy/ }));
    expect(onOpen).toHaveBeenCalledWith("c1");
  });

  it("says 1 message in the singular and flags shared ones", async () => {
    render(<ConversationRail onOpen={vi.fn()} onNew={vi.fn()} disabled={false} refreshKey={null} />);
    expect(await screen.findByText(/1 message ·/)).toBeInTheDocument();
    expect(screen.getByText(/3 messages ·/)).toBeInTheDocument();
    expect(screen.getByText("Shared")).toBeInTheDocument();
  });

  it("lists only the person's own conversations and has no Mine / Shared with me tabs", async () => {
    render(<ConversationRail onOpen={vi.fn()} onNew={vi.fn()} disabled={false} refreshKey={null} />);
    await screen.findByRole("button", { name: /Refund policy/ });
    expect(screen.queryByRole("button", { name: "Mine" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Shared with me" })).toBeNull();
    expect(String(apiRequest.mock.calls[0][0])).toContain("scope=mine");
    expect(apiRequest.mock.calls.every(([path]) => !String(path).includes("scope=shared"))).toBe(true);
  });

  it("explains an empty list without implying an error", async () => {
    apiRequest.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
    render(<ConversationRail onOpen={vi.fn()} onNew={vi.fn()} disabled={false} refreshKey={null} />);
    expect(await screen.findByText(/No conversations yet/)).toBeInTheDocument();
  });

  it("locks the list while a reply is streaming", async () => {
    render(<ConversationRail onOpen={vi.fn()} onNew={vi.fn()} disabled refreshKey={null} />);
    expect(await screen.findByRole("button", { name: /Refund policy/ })).toBeDisabled();
  });
});
