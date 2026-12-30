"use client";

import { BookOpen, ChevronRight, LoaderCircle, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { SearchField } from "@/components/ui/search-field";
import { Skeleton } from "@/components/ui/skeleton";
import { useHistoryPage } from "@/hooks/use-history-page";
import { apiRequest } from "@/lib/api";
import { formatDateTime, formatRelative, groupByDay } from "@/lib/format";
import type { Conversation } from "@/lib/types";

type Props = {
  /** The conversation open on the other tab, marked here. */
  openId: string | null;
  /** Opening is the screen's job (it reads the messages and switches tabs); this only says which. */
  onOpen: (conversation: Conversation) => void;
  /** After one was deleted, so the screen can clear it if it was the open one. */
  onDeleted: (id: string) => void;
  /** The id being opened right now, so its row can say so. */
  opening: string | null;
};

/** The person's past questions to their documents, newest first: only theirs, and only those about documents (chats and agent
 *  runs have their own History on the chat screen). Opening one continues it on the question tab. It is shown only while the
 *  History tab is, so it reads the list afresh each time the tab is opened. */
export function DocumentHistory({ openId, onOpen, onDeleted, opening }: Props) {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [confirming, setConfirming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => { const timer = setTimeout(() => setSearch(query.trim()), 300); return () => clearTimeout(timer); }, [query]);

  const page = useHistoryPage<Conversation>(`/conversations/page?scope=mine&kind=documents${search ? `&query=${encodeURIComponent(search)}` : ""}`);

  async function remove(item: Conversation) {
    if (deleting) return;
    setDeleting(item.id); setNotice(null);
    try {
      await apiRequest(`/conversations/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      setConfirming(null);
      onDeleted(item.id);
      void page.refresh();
    } catch (caught) {
      setNotice(caught instanceof Error ? caught.message : "The conversation could not be deleted.");
      setConfirming(null);
    } finally { setDeleting(null); }
  }

  // The server lists only documents conversations for `kind=documents`. This is the second lock: a server that does not know the
  // kind yet (an API not restarted since it was added) would answer with every chat, and a chat must never be shown here, where
  // opening it would continue it as a document question.
  const items = useMemo(() => page.items.filter((item) => item.origin === "documents"), [page.items]);
  const groups = groupByDay(items);
  const searching = search !== "";

  return (
    <section className="document-history" aria-label="Past questions about your documents">
      <div className="document-history__tools">
        <SearchField label="Search past questions" value={query} onChange={setQuery} />
        <Button variant="ghost" onClick={() => void page.refresh()} disabled={page.loading} icon={<RefreshCw className={page.loading ? "spin" : ""} size={15} />} aria-label="Refresh the list">Refresh</Button>
      </div>
      {(notice || page.error) && <Notice tone="error" onDismiss={notice ? () => setNotice(null) : undefined}>{notice ?? page.error ?? ""}</Notice>}
      {page.loading && !items.length ? (
        <div className="document-skeletons" role="status" aria-label="Loading past questions">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : items.length ? (
        <div className="saved-groups" aria-busy={page.loading}>
          {groups.map((group) => (
            <section key={group.label} aria-label={group.label}>
              <h3 className="saved-group">{group.label}</h3>
              <ul className="saved-items">
                {group.items.map((item) => {
                  const title = item.title || "Untitled conversation";
                  const questions = Math.max(1, Math.floor(item.message_count / 2));
                  return (
                    <li key={item.id}>
                      {confirming === item.id ? (
                        <div className="saved-confirm" role="alertdialog" aria-label={`Delete ${title}`}>
                          <div><strong>Delete “{title}”?</strong><p>Its questions and answers are removed. This cannot be undone.</p></div>
                          <div className="saved-confirm__actions">
                            <Button variant="danger" disabled={deleting === item.id} onClick={() => void remove(item)} icon={deleting === item.id ? <LoaderCircle className="spin" size={15} /> : <Trash2 size={15} />}>{deleting === item.id ? "Deleting…" : "Delete"}</Button>
                            <Button variant="secondary" autoFocus disabled={deleting === item.id} onClick={() => setConfirming(null)}>Keep it</Button>
                          </div>
                        </div>
                      ) : (
                        <div className="document-history__row">
                          <button className={`saved-item${openId === item.id ? " saved-item--open" : ""}`} onClick={() => onOpen(item)} disabled={opening !== null} aria-current={openId === item.id ? "true" : undefined}>
                            <span className="saved-item__icon" aria-hidden="true"><BookOpen size={18} /></span>
                            <span className="saved-item__body">
                              <span className="saved-item__title">{title}</span>
                              <span className="saved-item__meta">
                                {questions} {questions === 1 ? "question" : "questions"} · <time dateTime={item.updated_at} title={formatDateTime(item.updated_at)}>{formatRelative(item.updated_at)}</time>
                                {opening === item.id && <> · Opening…</>}
                              </span>
                            </span>
                            <ChevronRight className="saved-item__chevron" size={18} aria-hidden="true" />
                          </button>
                          <Button variant="ghost" className="document-history__delete" onClick={() => setConfirming(item.id)} disabled={opening !== null} icon={<Trash2 size={16} />} aria-label={`Delete ${title}`} title="Delete this conversation" />
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      ) : page.error ? null : (
        <div className="empty-state empty-state--small">
          <span><BookOpen size={27} /></span>
          <h3>{searching ? "No questions match your search" : "No saved questions yet"}</h3>
          <p>{searching ? `Nothing you asked about your documents matches “${search}”. Try a different word.` : "Questions you ask about your documents are saved here. Only you can see them."}</p>
          {searching && <Button variant="secondary" onClick={() => setQuery("")}>Clear search</Button>}
        </div>
      )}
      {page.hasMore && <Button variant="secondary" className="saved-more" disabled={page.loading} onClick={() => void page.loadMore()}>{page.loading ? "Loading…" : "Load more conversations"}</Button>}
    </section>
  );
}
