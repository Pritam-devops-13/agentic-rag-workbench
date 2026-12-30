"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { useChannelList } from "@/hooks/use-channels";
import { TITLE_MAX, validTitle, type Channel, type Workspace } from "@/lib/channels";
import { formatRelative } from "@/lib/format";

type Props = {
  workspace: Workspace;
  list: ReturnType<typeof useChannelList>;
  activeId: string | null;
  onOpen: (id: string) => void;
};

/** The channels of one workspace, and (for whoever may edit the workspace) a way to start a new one, which is then opened. */
export function ChannelList({ workspace, list, activeId, onOpen }: Props) {
  const [title, setTitle] = useState("");
  const canStart = workspace.can?.edit === true;
  const valid = validTitle(title);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    if (!valid || list.creating) return;
    const channel: Channel | null = await list.create(valid);
    if (channel) {
      setTitle("");
      onOpen(channel.id);
    }
  }

  return (
    <aside className="conversation-rail" aria-label="Channels">
      <div className="section-heading">
        <h2>Channels</h2>
        <Button variant="ghost" onClick={list.refresh} disabled={list.loading}>Refresh</Button>
      </div>
      <p className="muted">In {workspace.name}</p>
      {canStart && (
        <form className="channel-new" onSubmit={(event) => void start(event)}>
          <label htmlFor="channel-new-title">New channel</label>
          <div>
            <input id="channel-new-title" value={title} maxLength={TITLE_MAX} placeholder="Channel title" disabled={list.creating} onChange={(event) => setTitle(event.target.value)} />
            <Button type="submit" disabled={!valid || list.creating}>{list.creating ? "Creating…" : "Create channel"}</Button>
          </div>
          {list.createFailure && <p className="field-error" role="alert">{list.createFailure.message}</p>}
        </form>
      )}
      {list.failure && <p className="chat-error" role="alert">{list.failure.message}</p>}
      {list.loading ? (
        <div className="rail-skeletons" role="status" aria-label="Loading channels">{[0, 1, 2].map((n) => <div key={n}><Skeleton /><Skeleton className="skeleton--short" /></div>)}</div>
      ) : list.channels.length ? (
        <ul className="saved-list">
          {list.channels.map((channel) => (
            <li key={channel.id}>
              <button className={`saved-row ${channel.id === activeId ? "is-active" : ""}`} aria-current={channel.id === activeId ? "true" : undefined} onClick={() => onOpen(channel.id)}>
                <strong>{channel.title}</strong>
                <small>{channel.message_count} {channel.message_count === 1 ? "message" : "messages"} · {formatRelative(channel.updated_at)}</small>
              </button>
            </li>
          ))}
        </ul>
      ) : list.failure ? null : (
        <div className="rail-empty">
          <p>No channels yet.{" "}{canStart ? "Start one above to ask this workspace's documents together." : "Someone who can edit this workspace can start one."}</p>
        </div>
      )}
    </aside>
  );
}
