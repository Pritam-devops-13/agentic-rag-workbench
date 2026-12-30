"use client";

import { Bookmark as BookmarkIcon, X } from "lucide-react";

import type { Bookmark } from "@/lib/types";

/** The bookmark icon in a screen's header: opens and closes the panel, and says how many questions are bookmarked. */
export function BookmarksToggle({ open, count, onToggle, controls }: { open: boolean; count: number; onToggle: () => void; controls: string }) {
  return (
    <button type="button" className="chat-chip chat-chip--icon" aria-expanded={open} aria-controls={controls} onClick={onToggle} title={open ? "Hide bookmarks" : "Show bookmarks"}>
      <BookmarkIcon size={16} aria-hidden="true" fill={count > 0 ? "currentColor" : "none"} />
      <span className="sr-only">Bookmarks</span>
      {count > 0 && <span className="chat-chip__count" aria-label={`${count} bookmarked`}>{count}</span>}
    </button>
  );
}

/** The small button beside a question: bookmark it, or take the bookmark off. Quiet until the question is pointed at or focused,
 *  and always shown once it is bookmarked. */
export function BookmarkButton({ marked, onToggle }: { marked: boolean; onToggle: () => void }) {
  return (
    <button type="button" className={`bookmark-btn${marked ? " bookmark-btn--on" : ""}`} aria-pressed={marked} aria-label={marked ? "Remove bookmark" : "Bookmark this question"} title={marked ? "Remove bookmark" : "Bookmark this question"} onClick={onToggle}>
      <BookmarkIcon size={15} aria-hidden="true" fill={marked ? "currentColor" : "none"} />
    </button>
  );
}

/** The questions bookmarked in this conversation, in the order they were asked. Choosing one takes the person to it. It slides in
 *  over the right of the conversation and does not take focus: it is a reference to look at while chatting, not a dialog. */
export function BookmarksPanel({ id, items, emptyText, error, onJump, onRemove, onClose }: { id: string; items: Bookmark[]; emptyText: string; error: string | null; onJump: (seq: number) => void; onRemove: (seq: number) => void; onClose: () => void }) {
  return (
    <aside id={id} className="bookmarks-panel" aria-label="Bookmarks" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <header className="bookmarks-panel__head">
        <h2><BookmarkIcon size={15} aria-hidden="true" />Bookmarks</h2>
        <button type="button" className="bookmarks-panel__close" onClick={onClose} aria-label="Close bookmarks"><X size={16} aria-hidden="true" /></button>
      </header>
      {error && <p className="bookmarks-panel__error" role="alert">{error}</p>}
      {items.length === 0
        ? <p className="bookmarks-panel__empty">{emptyText}</p>
        : <ol className="bookmarks-panel__list">
            {items.map((item) => (
              <li className="bookmarks-panel__row" key={item.seq}>
                <button type="button" className="bookmarks-panel__item" onClick={() => onJump(item.seq)} title="Go to this question">{item.excerpt}</button>
                <button type="button" className="bookmarks-panel__remove" onClick={() => onRemove(item.seq)} aria-label={`Remove bookmark: ${item.excerpt}`}><X size={14} aria-hidden="true" /></button>
              </li>
            ))}
          </ol>}
    </aside>
  );
}
