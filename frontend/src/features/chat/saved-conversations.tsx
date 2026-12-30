"use client";

import { ArrowLeft, Bot, Check, ChevronRight, GitBranch, LoaderCircle, MessageSquare, MessageSquarePlus, Pencil, RefreshCw, Share2, Trash2, UserRound, Users, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { CopyButton } from "@/components/ui/copy-button";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { SearchField } from "@/components/ui/search-field";
import { Skeleton } from "@/components/ui/skeleton";
import { MessageContent } from "@/features/chat/message-content";
import { SourceList } from "@/features/chat/sources";
import { SharePanel } from "@/features/chat/share-panel";
import { ApiError, apiRequest } from "@/lib/api";
import { answerStats } from "@/lib/answer-stats";
import { sourcesFrom } from "@/lib/sources";
import { formatDateTime, formatRelative, groupByDay } from "@/lib/format";
import { isSharedWithMe, roleText, sharedByName } from "@/lib/shared-by";
import type { Conversation, ConversationDetail, StoredMessage } from "@/lib/types";

type Scope = "mine" | "shared";

export type OpenedConversation = { conversation: Conversation; messages: StoredMessage[] };

/** The saved conversations of the caller, and those others shared with them; open one to read, continue or share it. */
export function SavedConversations({ onContinue, onChanged }: { onContinue: (opened: OpenedConversation) => void; onChanged?: () => void }) {
  const [scope, setScope] = useState<Scope>("mine");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [items, setItems] = useState<Conversation[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const generation = useRef(0);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [sharingOff, setSharingOff] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);

  useEffect(() => { const timer = setTimeout(() => setSearch(query.trim()), 300); return () => clearTimeout(timer); }, [query]);

  const load = useCallback(async (which: Scope, term: string, next?: string) => {
    const current = ++generation.current;
    setLoading(true);
    setNotice(null);
    if (!next) { setItems([]); setCursor(null); }
    try {
      const page = await apiRequest<{ items: Conversation[]; next_cursor: string | null }>(`/conversations/page?scope=${which}&limit=25${term ? `&query=${encodeURIComponent(term)}` : ""}${next ? `&cursor=${encodeURIComponent(next)}` : ""}`);
      if (current !== generation.current) return;
      setItems(previous => next ? [...previous, ...page.items] : page.items);
      setCursor(page.next_cursor);
      setSharingOff(false);
    } catch (caught) {
      if (current !== generation.current) return;
      if (!next) { setItems([]); setCursor(null); }
      if (which === "shared" && caught instanceof ApiError && caught.status === 503) setSharingOff(true);
      else setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "Your conversations could not be loaded." });
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => void load(scope, search));
  }, [load, scope, search]);

  if (openId) {
    return <OpenConversation conversationId={openId} onBack={() => { setOpenId(null); void load(scope, search); }} onContinue={onContinue} onChanged={onChanged} />;
  }

  const groups = groupByDay(items);
  const searching = search !== "";

  return (
    <section className="workflow-panel saved-panel">
      <div className="workflow-panel__intro">
        <div className="summary-icon summary-icon--green"><MessageSquarePlus size={19} /></div>
        <div>
          <h2>Saved conversations</h2>
          <p>Reopen a conversation, continue it, or share it with a colleague.</p>
        </div>
      </div>
      <div className="saved-tabs">
        <div className="saved-tabs__list" role="tablist" aria-label="Which conversations">
          <button role="tab" aria-selected={scope === "mine"} className={scope === "mine" ? "is-active" : ""} onClick={() => setScope("mine")}>Mine</button>
          <button role="tab" aria-selected={scope === "shared"} className={scope === "shared" ? "is-active" : ""} onClick={() => setScope("shared")}>Shared with me</button>
        </div>
        <Button variant="ghost" onClick={() => void load(scope, search)} disabled={loading} icon={<RefreshCw className={loading ? "spin" : ""} size={15} />} aria-label="Refresh the list">Refresh</Button>
      </div>
      {!sharingOff && <SearchField label="Search conversations" value={query} onChange={setQuery} />}
      {notice && <Notice tone={notice.tone} onDismiss={() => setNotice(null)}>{notice.text}</Notice>}
      {loading && !items.length ? (
        <div className="document-skeletons" role="status" aria-label="Loading conversations">{[0, 1, 2, 3].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : sharingOff ? (
        <p className="muted">Sharing conversations is not turned on for this workspace.</p>
      ) : items.length ? (
        <div className="saved-groups" aria-busy={loading}>
          {groups.map((group) => (
            <section key={group.label} aria-label={group.label}>
              <h3 className="saved-group">{group.label}</h3>
              <ul className="saved-items">
                {group.items.map((item) => (
                  <li key={item.id}>
                    <button className="saved-item" onClick={() => setOpenId(item.id)}>
                      <span className="saved-item__icon" aria-hidden="true">{item.origin === "agent" ? <GitBranch size={18} /> : <MessageSquare size={18} />}</span>
                      <span className="saved-item__body">
                        <span className="saved-item__title">{item.title || "Untitled conversation"}</span>
                        <span className="saved-item__meta">
                          {item.message_count} {item.message_count === 1 ? "message" : "messages"} · <time dateTime={item.updated_at} title={formatDateTime(item.updated_at)}>{formatRelative(item.updated_at)}</time>
                          {item.origin === "agent" && <> · Agent run</>}
                          {scope === "shared" && <> · Shared by {sharedByName(item)}{roleText(item.my_role) && <> · {roleText(item.my_role)}</>}</>}
                        </span>
                      </span>
                      {item.shared && scope === "mine" && <span className="saved-badge"><Users size={12} aria-hidden="true" /> Shared</span>}
                      <ChevronRight className="saved-item__chevron" size={18} aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      ) : (
        <div className="empty-state empty-state--small">
          <span><MessageSquarePlus size={27} /></span>
          <h3>{searching ? "No conversations match your search" : scope === "mine" ? "No saved conversations yet" : "Nothing has been shared with you"}</h3>
          <p>{searching ? `Nothing in ${scope === "mine" ? "your conversations" : "what was shared with you"} matches “${search}”. Try a different word.` : scope === "mine" ? "Chats you save appear here. Keep “Save to my history” on in the chat." : "When a colleague shares a conversation with you, it appears here."}</p>
          {searching && <Button variant="secondary" onClick={() => setQuery("")}>Clear search</Button>}
        </div>
      )}
      {cursor && <Button variant="secondary" className="saved-more" disabled={loading} onClick={() => void load(scope, search, cursor)}>{loading ? "Loading…" : "Load more conversations"}</Button>}
    </section>
  );
}

export function OpenConversation({ conversationId, onBack, onContinue, onChanged }: { conversationId: string; onBack: () => void; onContinue: (opened: OpenedConversation) => void; onChanged?: () => void }) {
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [messages, setMessages] = useState<StoredMessage[]>([]);
  const [loading, setLoading] = useState(true);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showShare, setShowShare] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [draftTitle, setDraftTitle] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const path = `/conversations/${encodeURIComponent(conversationId)}`;

  const load = useCallback(async (beforeSeq?: number) => {
    setLoading(true);
    setError(null);
    try {
      const result = await apiRequest<ConversationDetail>(beforeSeq ? `${path}?before_seq=${beforeSeq}` : path);
      setDetail((current) => (beforeSeq && current ? { ...result, can: current.can } : result));
      setMessages((current) => (beforeSeq ? [...result.messages, ...current] : result.messages));
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) setMissing(true);
      else setError(caught instanceof Error ? caught.message : "The conversation could not be opened.");
    } finally {
      setLoading(false);
    }
  }, [path]);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  const conversation = detail?.conversation;

  async function rename(event: React.FormEvent) {
    event.preventDefault();
    const title = draftTitle.trim();
    if (!conversation || busy) return;
    if (!title || title === conversation.title) { setRenaming(false); return; }
    setBusy(true); setNotice(null);
    try {
      const updated = await apiRequest<Conversation>(path, { method: "PATCH", body: JSON.stringify({ title }) });
      setDetail((current) => (current ? { ...current, conversation: updated } : current));
      setRenaming(false);
      setNotice({ tone: "success", text: "Conversation renamed." });
      onChanged?.();
    } catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The conversation could not be renamed." }); }
    finally { setBusy(false); }
  }

  async function remove() {
    if (busy) return;
    setBusy(true); setNotice(null);
    try { await apiRequest(path, { method: "DELETE" }); onChanged?.(); onBack(); }
    catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The conversation could not be deleted." }); setConfirmDelete(false); setBusy(false); }
  }

  return (
    <section className="workflow-panel saved-panel">
      <div className="saved-open__bar">
        <Button variant="ghost" onClick={onBack} icon={<ArrowLeft size={16} />}>Back to the list</Button>
        {detail && (
          <span className="saved-open__actions">
            {detail.can.share && <Button variant="secondary" onClick={() => setShowShare((open) => !open)} icon={<Share2 size={16} />} aria-expanded={showShare}>Share</Button>}
            {detail.can.write
              ? <Button onClick={() => conversation && onContinue({ conversation, messages })} icon={<MessageSquarePlus size={16} />}>Continue in chat</Button>
              : <span className="muted">You can read this conversation but not add to it.</span>}
          </span>
        )}
      </div>
      {conversation && isSharedWithMe(conversation) && (
        <p className="saved-sharedby" role="note">Shared with you by <strong>{sharedByName(conversation)}</strong>{roleText(conversation.my_role) && <> · {conversation.my_role === "editor" ? "you can view and edit this conversation" : "you can view this conversation"}</>}</p>
      )}
      {missing && <Notice tone="error">This conversation was not found, or you no longer have access to it.</Notice>}
      {error && <Notice tone="error">{error}</Notice>}
      {notice && <Notice tone={notice.tone} onDismiss={() => setNotice(null)}>{notice.text}</Notice>}
      {conversation && (renaming ? (
        <form className="saved-rename" onSubmit={(event) => void rename(event)}>
          <input aria-label="Conversation title" value={draftTitle} maxLength={200} autoFocus disabled={busy} onChange={(event) => setDraftTitle(event.target.value)} onKeyDown={(event) => { if (event.key === "Escape") setRenaming(false); }} />
          <Button type="submit" disabled={busy || !draftTitle.trim()} icon={<Check size={16} />}>Save</Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={() => setRenaming(false)} icon={<X size={16} />}>Cancel</Button>
        </form>
      ) : (
        <div className="saved-open__heading">
          <h2 className="saved-open__title">{conversation.title || "Untitled conversation"}</h2>
          {detail?.can.rename && <Button variant="ghost" onClick={() => { setDraftTitle(conversation.title); setRenaming(true); }} icon={<Pencil size={15} />} aria-label="Rename conversation">Rename</Button>}
          {detail?.can.rename && <Button variant="ghost" className="saved-delete" onClick={() => setConfirmDelete(true)} icon={<Trash2 size={15} />} aria-label="Delete conversation">Delete</Button>}
        </div>
      ))}
      {confirmDelete && conversation && (
        <div className="saved-confirm" role="alertdialog" aria-labelledby="delete-title" aria-describedby="delete-text">
          <div><strong id="delete-title">Delete “{conversation.title || "Untitled conversation"}”?</strong><p id="delete-text">Its messages are removed for you{conversation.shared ? " and for everyone it was shared with" : ""}. This can&apos;t be undone.</p></div>
          <div className="saved-confirm__actions">
            <Button variant="danger" disabled={busy} onClick={() => void remove()} icon={busy ? <LoaderCircle className="spin" size={15} /> : <Trash2 size={15} />}>{busy ? "Deleting…" : "Delete conversation"}</Button>
            <Button variant="secondary" autoFocus disabled={busy} onClick={() => setConfirmDelete(false)}>Keep it</Button>
          </div>
        </div>
      )}
      {detail?.can.share && showShare && conversation && <SharePanel conversationId={conversation.id} ownerId={conversation.owner_id} />}
      {detail?.has_earlier && messages.length > 0 && (
        <Button variant="ghost" onClick={() => void load(messages[0].seq)} disabled={loading}>Load earlier messages</Button>
      )}
      <div className="saved-messages" aria-live="polite">
        {loading && !messages.length && <p className="muted"><LoaderCircle className="spin" size={14} aria-hidden="true" /> Opening…</p>}
        {messages.map((message) => (
          <article className={`message message--${message.role}`} key={message.seq}>
            <span className="message-avatar">{message.role === "user" ? <UserRound size={17} /> : <Bot size={18} />}</span>
            <div>
              <strong>{message.role === "user" ? "Question" : "Answer"}</strong>
              {message.role === "assistant" ? <MessageContent text={message.content} /> : <p>{message.content}</p>}
              {message.role === "assistant" && <SourceList sources={sourcesFrom(message.metadata.sources)} />}
              <small>{formatDateTime(message.created_at)}</small>{message.role === "assistant" && <CopyButton text={message.content} />}{message.role === "assistant" && answerStats(message.metadata) && <small className="answer-stats">{answerStats(message.metadata)}</small>}
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
