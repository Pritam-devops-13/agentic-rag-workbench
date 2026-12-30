"use client";

import { MessageSquareText } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { AgentTurns } from "@/features/chat-review/agent-turns";
import { ListFrame, MemberField, ReviewControls } from "@/features/chat-review/list-frame";
import { OpenChat } from "@/features/chat-review/open-chat";
import { Pager } from "@/features/chat-review/pager";
import { ReviewEntries } from "@/features/chat-review/review-entries";
import { useReadList } from "@/hooks/use-chat-review";
import { useWorkspaces } from "@/hooks/use-channels";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { manageable } from "@/lib/access-requests";
import type { Workspace } from "@/lib/channels";
import {
  PAGE_SIZE,
  agentsText,
  answersText,
  mergePeople,
  whenText,
  workspaceChatMember,
  workspaceChatPath,
  workspaceChatsPath,
  workspaceReviewsPath,
  type PersonChoice,
  type ReviewEntry,
  type WorkspaceChat,
  type WorkspaceChatDetail
} from "@/lib/chat-review";

type Tab = "chats" | "log";

/** Workspace chats: how members used a workspace's agents, for the people who own that workspace (and administrators).
 *  The list says who, which agents and how many answers, and nothing of what was said. A chat is opened on purpose, after
 *  being told that the opening is logged with the reader's name; the log tab shows every opening. */
export default function WorkspaceChatsPage() {
  const user = useWorkspaceUser();
  const admin = user.features?.access_admin === true;
  const { workspaces, loading, failure, retry } = useWorkspaces();
  const choices = admin ? workspaces : manageable(workspaces);

  if (loading) {
    return <div className="page-stack"><div className="document-skeletons" role="status" aria-label="Loading workspaces"><div className="document-skeleton"><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div></div></div>;
  }
  if (failure) {
    return <div className="page-stack"><div className="empty-state empty-state--small" role="alert"><h3>Your workspaces could not be loaded</h3><p>{failure.message}</p><Button variant="secondary" onClick={retry}>Try again</Button></div></div>;
  }
  if (choices.length === 0) {
    return <div className="page-stack"><div className="empty-state empty-state--small" role="alert"><h3>Only workspace owners can read workspace chats</h3><p>Owners of a workspace see how members used its agents. You do not own a workspace.</p></div></div>;
  }
  return <WorkspaceChats workspaces={choices} />;
}

function WorkspaceChats({ workspaces }: { workspaces: Workspace[] }) {
  const id = useId();
  const [chosen, setChosen] = useState("");
  const [tab, setTab] = useState<Tab>("chats");
  const workspace = workspaces.find((item) => item.id === chosen) ?? workspaces[0];
  // Left of the other filters in each tab's bar. Not remounted when the workspace changes, so the select keeps its focus.
  const picker = (
    <label className="field review-field review-field--workspace" htmlFor={`${id}-workspace`}>
      <span>Workspace</span>
      <select id={`${id}-workspace`} value={workspace.id} onChange={(event) => setChosen(event.target.value)}>
        {workspaces.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>
  );

  return (
    <div className="page-stack review-page">
      <header className="page-heading">
        <div>
          <h1>Workspace chats</h1>
          <p>How members used the agents of a workspace you own. Nothing of what was said is shown until you open a chat, and every opening is logged with your name.</p>
        </div>
      </header>

      <div className="saved-tabs">
        <div className="saved-tabs__list" role="tablist" aria-label="Workspace chats views">
          <button role="tab" id={`${id}-tab-chats`} aria-selected={tab === "chats"} aria-controls={`${id}-panel`} className={tab === "chats" ? "is-active" : ""} onClick={() => setTab("chats")}>Chats</button>
          <button role="tab" id={`${id}-tab-log`} aria-selected={tab === "log"} aria-controls={`${id}-panel`} className={tab === "log" ? "is-active" : ""} onClick={() => setTab("log")}>Review log</button>
        </div>
      </div>

      <div role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-tab-${tab}`} className="review-panel">
        {tab === "chats" ? <ChatsTab projectId={workspace.id} picker={picker} /> : <LogTab projectId={workspace.id} picker={picker} />}
      </div>
    </div>
  );
}

function ChatsTab({ projectId, picker }: { projectId: string; picker: ReactNode }) {
  const id = useId();
  const [member, setMember] = useState("");
  const [offset, setOffset] = useState(0);
  const [known, setKnown] = useState<PersonChoice[]>([]);
  const [opened, setOpened] = useState<WorkspaceChat | null>(null);
  // A different workspace starts from its first page, for everyone, with nothing opened.
  const [shown, setShown] = useState(projectId);
  if (shown !== projectId) {
    setShown(projectId);
    setMember("");
    setOffset(0);
    setKnown([]);
    setOpened(null);
  }
  const list = useReadList<WorkspaceChat>(workspaceChatsPath(projectId, { member, offset }), "workspace-list");

  // Remember everyone the list has shown: once it is filtered it shows only one person, and the others must stay choosable.
  const people = mergePeople(known, list.items);
  if (people !== known) setKnown(people);

  if (opened) {
    return (
      <OpenChat<WorkspaceChatDetail> key={opened.conversation_id} path={workspaceChatPath(projectId, opened.conversation_id)} action="workspace-open" owner={workspaceChatMember(opened)} onClose={() => setOpened(null)}>
        {(chat) => <AgentTurns chat={chat} />}
      </OpenChat>
    );
  }

  return (
    <section className="review-section" aria-label="Chats of this workspace's agents">
      <ReviewControls loading={list.loading} onRefresh={list.refresh}>
        {picker}
        <MemberField id={`${id}-member`} value={member} people={people} onChange={(next) => { setMember(next); setOffset(0); }} />
      </ReviewControls>
      <ListFrame loading={list.loading} failure={list.failure} empty={list.loaded && list.items.length === 0} what="chats" onRetry={list.refresh}
        emptyTitle={offset > 0 ? "No more chats" : "No chats to show"} emptyText={member || offset > 0 ? "There are no chats here. Try another person or the first page." : "Nobody has used this workspace's agents in a saved chat yet."}>
        <ul className="review-rows" aria-label="Chats">
          {list.items.map((chat) => {
            const who = workspaceChatMember(chat);
            return (
              <li key={chat.conversation_id} className="review-row">
                <div className="review-row__main">
                  <strong>{who}</strong>
                  <dl>
                    <div><dt>Agents</dt><dd>{agentsText(chat.agents)}</dd></div>
                    <div><dt>Answers</dt><dd>{answersText(chat.turns)}</dd></div>
                    <div><dt>Last activity</dt><dd><time dateTime={chat.last_at}>{whenText(chat.last_at)}</time></dd></div>
                  </dl>
                </div>
                <Button variant="secondary" onClick={() => setOpened(chat)} icon={<MessageSquareText size={15} />} aria-label={`Open the chat of ${who}, last active ${whenText(chat.last_at)}`}>Open</Button>
              </li>
            );
          })}
        </ul>
        <Pager offset={offset} limit={PAGE_SIZE} count={list.items.length} busy={list.loading} onOffset={setOffset} />
      </ListFrame>
    </section>
  );
}

function LogTab({ projectId, picker }: { projectId: string; picker: ReactNode }) {
  const [offset, setOffset] = useState(0);
  const [shown, setShown] = useState(projectId);
  if (shown !== projectId) {
    setShown(projectId);
    setOffset(0);
  }
  const list = useReadList<ReviewEntry>(workspaceReviewsPath(projectId, { offset }), "workspace-log");
  return (
    <section className="review-section" aria-label="Review log of this workspace">
      <ReviewControls loading={list.loading} onRefresh={list.refresh}>{picker}</ReviewControls>
      <p className="muted review-hint">Every time somebody opened a chat of this workspace, and how many answers they were shown.</p>
      <ListFrame loading={list.loading} failure={list.failure} empty={list.loaded && list.items.length === 0} what="review log" onRetry={list.refresh}
        emptyTitle="Nothing has been opened yet" emptyText="When somebody opens a chat of this workspace, it is recorded here.">
        <ReviewEntries entries={list.items} kind="log" label="Review log" />
        <Pager offset={offset} limit={PAGE_SIZE} count={list.items.length} busy={list.loading} onOffset={setOffset} />
      </ListFrame>
    </section>
  );
}
