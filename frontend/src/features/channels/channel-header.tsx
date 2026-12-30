"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { TITLE_MAX, validTitle, type Channel, type ChannelFailure } from "@/lib/channels";

type Props = {
  channel: Channel;
  workspaceName: string;
  /** Saving or deleting is under way. */
  saving: boolean;
  failure: ChannelFailure | null;
  onRename: (title: string) => Promise<Channel | null>;
  onDelete: () => Promise<boolean>;
};

/** The channel's title, and, for whoever may manage it (`channel.can.manage`), Rename and Delete with a confirm step. */
export function ChannelHeader({ channel, workspaceName, saving, failure, onRename, onDelete }: Props) {
  const [draft, setDraft] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const manage = channel.can?.manage === true;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const title = validTitle(draft ?? "");
    if (!title || saving) return;
    if (title === channel.title) { setDraft(null); return; }
    if (await onRename(title)) setDraft(null);
  }

  async function remove() {
    if (saving) return;
    // On success the screen moves on and this header goes away; on failure the confirm step closes and the reason shows.
    if (!(await onDelete())) setConfirming(false);
  }

  return (
    <div className="channel-head-block">
      {draft !== null ? (
        <form className="saved-rename" onSubmit={(event) => void save(event)}>
          <input aria-label="Channel title" value={draft} maxLength={TITLE_MAX} autoFocus disabled={saving} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if (event.key === "Escape") setDraft(null); }} />
          <Button type="submit" disabled={saving || !validTitle(draft)}>Save</Button>
          <Button type="button" variant="ghost" disabled={saving} onClick={() => setDraft(null)}>Cancel</Button>
        </form>
      ) : (
        <div className="saved-open__heading">
          <h2 className="saved-open__title">{channel.title}</h2>
          {manage && <Button variant="ghost" onClick={() => setDraft(channel.title)} disabled={saving} aria-label="Rename channel">Rename</Button>}
          {manage && <Button variant="ghost" className="saved-delete" onClick={() => setConfirming(true)} disabled={saving || confirming} aria-label="Delete channel">Delete</Button>}
        </div>
      )}
      <p className="muted channel-sub">In {workspaceName}. Everyone with a role on this workspace is in this channel.</p>
      {confirming && manage && (
        <div className="saved-confirm" role="alertdialog" aria-labelledby="channel-delete-title" aria-describedby="channel-delete-text">
          <div>
            <strong id="channel-delete-title">Delete “{channel.title}”?</strong>
            <p id="channel-delete-text">Every question and answer in it is removed for everyone in the workspace. This can&apos;t be undone.</p>
          </div>
          <div className="saved-confirm__actions">
            <Button variant="danger" disabled={saving} onClick={() => void remove()}>{saving ? "Deleting…" : "Delete channel"}</Button>
            <Button variant="secondary" autoFocus disabled={saving} onClick={() => setConfirming(false)}>Keep it</Button>
          </div>
        </div>
      )}
      {failure && <p className="chat-error channel-error" role="alert">{failure.message}</p>}
    </div>
  );
}
