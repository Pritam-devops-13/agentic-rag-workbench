"use client";

import { Eye, X } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { ListFrame } from "@/features/chat-review/list-frame";
import { Pager } from "@/features/chat-review/pager";
import { ReviewEntries } from "@/features/chat-review/review-entries";
import { useWorkspaces } from "@/hooks/use-channels";
import { useReadList, useReviewNotice } from "@/hooks/use-chat-review";
import { PAGE_SIZE, minePath, openedAsText, workspaceNameMap, type ReviewEntry } from "@/lib/chat-review";

/** A notice longer than this is shown on one line with a "More" to read the rest. */
const LONG_NOTICE = 110;

/** One quiet line under the chat's title: what the organization says about who may read members' chats, with a way to see
 *  who did. It shows nothing when there is no notice to give, and nothing it does can get in the way of chatting. */
export function ChatReviewNotice() {
  const text = useReviewNotice();
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState(false);
  if (!text) return null;
  const long = text.length > LONG_NOTICE;
  return (
    <div className="review-notice">
      <p className="review-notice__line">
        <Eye size={14} aria-hidden="true" />
        <span className={`review-notice__text${full || !long ? "" : " is-clamped"}`}>{text}</span>
        {long && <button type="button" className="review-notice__toggle" aria-expanded={full} onClick={() => setFull((value) => !value)}>{full ? "Less" : "More"}</button>}
        <button type="button" className="review-notice__toggle" aria-expanded={open} aria-controls={panelId} onClick={() => setOpen((value) => !value)}>Who opened my chats</button>
      </p>
      {open && (
        <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setOpen(false); }}>
          <div id={panelId} className="modal" role="dialog" aria-modal="true" aria-label="Who opened my chats" onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}>
            <header className="modal__head"><h2>Who opened my chats</h2><button type="button" className="icon-button" aria-label="Close" autoFocus onClick={() => setOpen(false)}><X size={18} aria-hidden="true" /></button></header>
            <WhoOpened />
          </div>
        </div>
      )}
    </div>
  );
}

/** The people who opened the caller's chats, newest first. Read only when it is shown. */
function WhoOpened() {
  const [offset, setOffset] = useState(0);
  const list = useReadList<ReviewEntry>(minePath(offset), "mine");
  const { workspaces } = useWorkspaces();
  const names = workspaceNameMap(workspaces);
  return (
    <section className="review-notice__list" aria-label="Who opened my chats">
      <ListFrame loading={list.loading} failure={list.failure} empty={list.loaded && list.items.length === 0} what="list of who opened your chats" onRetry={list.refresh}
        emptyTitle="Nobody has opened your chats" emptyText="If an administrator or a workspace owner opens one of your chats, it is listed here.">
        <ReviewEntries entries={list.items} kind="mine" label="People who opened my chats" scope={(entry) => openedAsText(entry, names)} />
        <Pager offset={offset} limit={PAGE_SIZE} count={list.items.length} busy={list.loading} onOffset={setOffset} />
      </ListFrame>
      <Button variant="ghost" onClick={list.refresh} disabled={list.loading}>Refresh</Button>
    </section>
  );
}
