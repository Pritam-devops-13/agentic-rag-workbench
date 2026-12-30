"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useId, useMemo } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ChannelList } from "@/features/channels/channel-list";
import { ChannelView } from "@/features/channels/channel-view";
import { useChannelList, useWorkspaces } from "@/hooks/use-channels";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { channelsQuery, parseChannelsState, type ChannelsState } from "@/lib/channels";

/** Channels: shared conversations inside a workspace. The workspace and the channel that are open live in the address
 *  (`?workspace=&channel=`), so a link opens the same one. */
export default function ChannelsPage() {
  const user = useWorkspaceUser();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const selectId = useId();
  const state = useMemo(() => parseChannelsState(params), [params]);
  const { workspaces, loading, failure, disabled, retry } = useWorkspaces();

  // A person in a single workspace does not have to choose it.
  const chosen = workspaces.find((workspace) => workspace.id === state.workspace) ?? (state.workspace === null && workspaces.length === 1 ? workspaces[0] : null);
  const unknown = state.workspace !== null && !loading && !failure && chosen === null;
  const list = useChannelList(chosen?.id ?? null);

  function go(next: ChannelsState) {
    router.replace(`${pathname}${channelsQuery(next)}`, { scroll: false });
  }

  return (
    <div className="page-stack channels-page">
      <header className="page-heading">
        <div>
          <h1>Channels</h1>
          <p>A channel is a shared conversation inside a workspace. It is not a chat between people: every message is a question put to the workspace&apos;s documents, answered with citations, and kept in the channel so the other members can read it. Everyone with a role on the workspace is in all of its channels.</p>
        </div>
      </header>

      {loading ? (
        <div className="document-skeletons" role="status" aria-label="Loading workspaces">{[0, 1].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : disabled ? (
        <div className="empty-state empty-state--small"><h3>Workspaces are not enabled on this deployment.</h3><p>Channels live inside workspaces, so there is nothing to show here.</p></div>
      ) : failure ? (
        <div className="empty-state empty-state--small" role="alert"><h3>Your workspaces could not be loaded</h3><p>{failure.message}</p><Button variant="secondary" onClick={retry}>Try again</Button></div>
      ) : workspaces.length === 0 ? (
        <div className="empty-state empty-state--small"><h3>You are not in a workspace yet</h3><p>Channels live inside workspaces. An administrator adds people to a workspace; once you are added, its channels appear here.</p></div>
      ) : (
        <>
          <div className="field channels-workspace">
            <label htmlFor={selectId}>Workspace</label>
            <select id={selectId} value={chosen?.id ?? ""} onChange={(event) => go({ workspace: event.target.value || null, channel: null })}>
              {!chosen && <option value="">Choose a workspace</option>}
              {workspaces.map((workspace) => <option key={workspace.id} value={workspace.id}>{workspace.name}</option>)}
            </select>
          </div>
          {unknown && <p className="chat-error" role="alert">That workspace was not found, or you are not in it. Choose one from the list.</p>}
          {chosen ? (
            <div className="chat-workspace channels-layout">
              <ChannelList workspace={chosen} list={list} activeId={state.channel} onOpen={(id) => go({ workspace: chosen.id, channel: id })} />
              {state.channel ? (
                <ChannelView
                  key={state.channel}
                  channelId={state.channel}
                  workspaceName={chosen.name}
                  me={user.email ?? null}
                  onRenamed={list.replace}
                  onDeleted={(id) => { list.forget(id); go({ workspace: chosen.id, channel: null }); }}
                  onAsked={list.refresh}
                />
              ) : (
                <div className="empty-state empty-state--small">
                  <h3>Choose a channel</h3>
                  <p>Open a channel to read what the workspace has asked, or ask a question of its documents yourself. Everyone with a role on {chosen.name} can read every channel in it.</p>
                </div>
              )}
            </div>
          ) : (
            !unknown && <p className="muted">Choose a workspace to see its channels.</p>
          )}
        </>
      )}
    </div>
  );
}
