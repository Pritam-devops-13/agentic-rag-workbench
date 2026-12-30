import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { BookmarkButton, BookmarksPanel, BookmarksToggle } from "./bookmarks-panel";

afterEach(cleanup);

const items = [
  { seq: 1, excerpt: "What is APISIX?", created_at: "2026-11-13T00:00:00Z" },
  { seq: 5, excerpt: "How do limits work?", created_at: "2026-11-13T00:01:00Z" }
];
const panel = (over: Partial<Parameters<typeof BookmarksPanel>[0]> = {}) => {
  const handlers = { onJump: vi.fn(), onRemove: vi.fn(), onClose: vi.fn() };
  render(<BookmarksPanel id="p" items={items} emptyText="Nothing here." error={null} {...handlers} {...over} />);
  return handlers;
};

describe("BookmarksPanel", () => {
  it("says how to bookmark when there is nothing yet", () => {
    panel({ items: [], emptyText: "Bookmark a question with the bookmark button beside it to keep it here." });

    expect(screen.getByText(/Bookmark a question with the bookmark button/)).toBeInTheDocument();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("lists the questions in the order given", () => {
    panel();

    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("What is APISIX?");
    expect(rows[1]).toHaveTextContent("How do limits work?");
  });

  it("takes the person to a question when it is chosen", () => {
    const { onJump } = panel();

    fireEvent.click(screen.getByRole("button", { name: "How do limits work?" }));

    expect(onJump).toHaveBeenCalledWith(5);
  });

  it("removes one bookmark, named in full for a screen reader", () => {
    const { onRemove } = panel();

    fireEvent.click(screen.getByRole("button", { name: "Remove bookmark: What is APISIX?" }));

    expect(onRemove).toHaveBeenCalledWith(1);
  });

  it("closes with the button and with Escape, and does not take focus when it opens", () => {
    const { onClose } = panel();
    expect(document.body).toHaveFocus();

    fireEvent.click(screen.getByRole("button", { name: "Close bookmarks" }));
    fireEvent.keyDown(screen.getByRole("complementary", { name: "Bookmarks" }), { key: "Escape" });

    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("shows a problem as an alert", () => {
    panel({ error: "A conversation can hold 100 bookmarks." });

    expect(screen.getByRole("alert")).toHaveTextContent("100 bookmarks");
  });
});

describe("BookmarksToggle", () => {
  it("is named Bookmarks, says whether it is open, and shows the count only when there is one", () => {
    const onToggle = vi.fn();
    const { rerender } = render(<BookmarksToggle open={false} count={0} onToggle={onToggle} controls="p" />);
    const button = screen.getByRole("button", { name: "Bookmarks" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveAttribute("aria-controls", "p");
    expect(screen.queryByLabelText(/bookmarked/)).toBeNull();

    fireEvent.click(button);
    expect(onToggle).toHaveBeenCalled();

    rerender(<BookmarksToggle open count={3} onToggle={onToggle} controls="p" />);
    expect(screen.getByRole("button", { name: /Bookmarks/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByLabelText("3 bookmarked")).toHaveTextContent("3");
  });
});

describe("BookmarkButton", () => {
  it("offers to bookmark, then to remove, and reports its state", () => {
    const onToggle = vi.fn();
    const { rerender } = render(<BookmarkButton marked={false} onToggle={onToggle} />);
    expect(screen.getByRole("button", { name: "Bookmark this question" })).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(screen.getByRole("button"));
    expect(onToggle).toHaveBeenCalledTimes(1);

    rerender(<BookmarkButton marked onToggle={onToggle} />);
    expect(screen.getByRole("button", { name: "Remove bookmark" })).toHaveAttribute("aria-pressed", "true");
  });
});
