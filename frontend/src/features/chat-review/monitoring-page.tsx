"use client";

import { MessageSquareText } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { DeleteChat } from "@/features/chat-review/delete-chat";
import { ListFrame, MemberField, ReviewControls } from "@/features/chat-review/list-frame";
import { OpenChat } from "@/features/chat-review/open-chat";
import { OrgMessages } from "@/features/chat-review/org-messages";
import { Pager } from "@/features/chat-review/pager";
import { ReviewEntries } from "@/features/chat-review/review-entries";
import { useReadList } from "@/hooks/use-chat-review";
import { useWorkspaces } from "@/hooks/use-channels";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import {
  PAGE_SIZE,
  logScopeText,
  mergePeople,
  messagesText,
  orgChatPath,
  orgChatsPath,
  orgReviewsPath,
  whenText,
  workspaceChatMember,
  workspaceNameMap,
  type OrgChat,
  type OrgChatDetail,
  type PersonChoice,
  type ReviewEntry
} from "@/lib/chat-review";

/** Monitoring: for administrators, every saved chat of the organization and the log of who read them. Like the owners'
 *  screen, a chat is opened on purpose after being told it is logged. Closed, with no call made, to everyone else. */
export default function MonitoringPage() {
  const user = useWorkspaceUser();
  if (user.features?.access_admin !== true) {
    return (
      <div className="page-stack">
        <div className="empty-state empty-state--small" role="alert"><h3>Only administrators can use monitoring</h3><p>Administrators can read the chats of the organization, with every reading logged. Your own chats are in Chat.</p></div>
      </div>
    );
  }
  return <Monitoring />;
}

type Tab = "chats" | "log";

function Monitoring() {
  const id = useId();
  const [tab, setTab] = useState<Tab>("chats");
  return (
    <div className="page-stack review-page">
      <header className="page-heading">
        <div>
          <h1>Monitoring</h1>
          <p>Every saved chat of the organization. Opening or deleting one is logged with your name, and the member can see that it happened.</p>
        </div>
      </header>
      <div className="saved-tabs">
        <div className="saved-tabs__list" role="tablist" aria-label="Monitoring views">
          <button role="tab" id={`${id}-tab-chats`} aria-selected={tab === "chats"} aria-controls={`${id}-panel`} className={tab === "chats" ? "is-active" : ""} onClick={() => setTab("chats")}>All chats</button>
          <button role="tab" id={`${id}-tab-log`} aria-selected={tab === "log"} aria-controls={`${id}-panel`} className={tab === "log" ? "is-active" : ""} onClick={() => setTab("log")}>Review log</button>
        </div>
      </div>
      <div role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-tab-${tab}`} className="review-panel">
        {tab === "chats" ? <AllChats /> : <ReviewLog />}
      </div>
    </div>
  );
}

function AllChats() {
  const id = useId();
  const [member, setMember] = useState("");
  const [offset, setOffset] = useState(0);
  const [known, setKnown] = useState<PersonChoice[]>([]);
  const [opened, setOpened] = useState<OrgChat | null>(null);
  const list = useReadList<OrgChat>(orgChatsPath({ member, offset }), "org-list");

  const people = mergePeople(known, list.items);
  if (people !== known) setKnown(people);

  if (opened) {
    return (
      <OpenChat<OrgChatDetail> key={opened.conversation_id} path={orgChatPath(opened.conversation_id)} action="org-open" owner={workspaceChatMember(opened)} onClose={() => setOpened(null)}>
        {(chat) => (
          <>
            <OrgMessages chat={chat} />
            <DeleteChat conversationId={chat.conversation_id} title={chat.title} owner={workspaceChatMember(opened)} onDeleted={() => { setOpened(null); list.refresh(); }} />
          </>
        )}
      </OpenChat>
    );
  }

  return (
    <section className="review-section" aria-label="All chats of the organization">
      <ReviewControls loading={list.loading} onRefresh={list.refresh}>
        <MemberField id={`${id}-member`} value={member} people={people} onChange={(next) => { setMember(next); setOffset(0); }} />
      </ReviewControls>
      <ListFrame loading={list.loading} failure={list.failure} empty={list.loaded && list.items.length === 0} what="chats" onRetry={list.refresh}
        emptyTitle={offset > 0 ? "No more chats" : "No chats to show"} emptyText={member || offset > 0 ? "There are no chats here. Try another person or the first page." : "Nobody has a saved chat yet."}>
        <ul className="review-rows" aria-label="Chats">
          {list.items.map((chat) => {
            const who = workspaceChatMember(chat);
            return (
              <li key={chat.conversation_id} className="review-row">
                <div className="review-row__main">
                  <strong>{chat.title || "Untitled chat"}</strong>
                  <dl>
                    <div><dt>Member</dt><dd>{who}</dd></div>
                    <div><dt>Messages</dt><dd>{messagesText(chat.messages)}</dd></div>
                    <div><dt>Last activity</dt><dd><time dateTime={chat.updated_at}>{whenText(chat.updated_at)}</time></dd></div>
                  </dl>
                </div>
                <Button variant="secondary" onClick={() => setOpened(chat)} icon={<MessageSquareText size={15} />} aria-label={`Open the chat ${chat.title || "Untitled chat"} of ${who}`}>Open</Button>
              </li>
            );
          })}
        </ul>
        <Pager offset={offset} limit={PAGE_SIZE} count={list.items.length} busy={list.loading} onOffset={setOffset} />
      </ListFrame>
    </section>
  );
}

function ReviewLog() {
  const id = useId();
  const [member, setMember] = useState("");
  const [offset, setOffset] = useState(0);
  const [known, setKnown] = useState<PersonChoice[]>([]);
  const list = useReadList<ReviewEntry>(orgReviewsPath({ member, offset }), "org-log");
  const { workspaces } = useWorkspaces();
  const names = workspaceNameMap(workspaces);

  // The log names the person whose chat it was; the filter offers the people seen in the rows so far.
  const people = mergePeople(known, list.items.map((entry) => ({ member_id: entry.member_id, member_name: entry.member_name, member_email: null })));
  if (people !== known) setKnown(people);

  return (
    <section className="review-section" aria-label="Review log of the organization">
      <ReviewControls loading={list.loading} onRefresh={list.refresh}>
        <MemberField id={`${id}-member`} value={member} people={people} onChange={(next) => { setMember(next); setOffset(0); }} />
      </ReviewControls>
      <ListFrame loading={list.loading} failure={list.failure} empty={list.loaded && list.items.length === 0} what="review log" onRetry={list.refresh}
        emptyTitle="Nothing has been opened yet" emptyText={member ? "Nobody has opened or deleted a chat of this person." : "When somebody opens or deletes a chat, it is recorded here."}>
        <ReviewEntries entries={list.items} kind="log" label="Review log" scope={(entry) => logScopeText(entry, names)} scopeLabel="Read" />
        <Pager offset={offset} limit={PAGE_SIZE} count={list.items.length} busy={list.loading} onOffset={setOffset} />
      </ListFrame>
    </section>
  );
}
