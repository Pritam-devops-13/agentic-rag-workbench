"use client";

import { MessageSquare, Plus, RefreshCw, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { SearchField } from "@/components/ui/search-field";
import { Skeleton } from "@/components/ui/skeleton";
import { useHistoryPage } from "@/hooks/use-history-page";
import { formatRelative } from "@/lib/format";
import type { Conversation } from "@/lib/types";

/** The caller's conversations beside the chat. `activeId` marks the one that is open or being continued. */
export function ConversationRail({ onOpen, onNew, disabled, refreshKey, activeId = null }: { onOpen: (id: string) => void; onNew: () => void; disabled: boolean; refreshKey: string | null; activeId?: string | null }) {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  useEffect(() => { const timer = setTimeout(() => setSearch(query.trim()), 300); return () => clearTimeout(timer); }, [query]);
  const { items: shown, loading, error, hasMore, refresh, loadMore } = useHistoryPage<Conversation>(`/conversations/page?scope=mine&query=${encodeURIComponent(search)}`, refreshKey);
  return <aside className="conversation-rail" aria-label="Conversations">
    <div className="section-heading"><h2>Conversations</h2><Button variant="ghost" onClick={onNew} disabled={disabled} icon={<Plus size={16} />}>New chat</Button></div>
    <SearchField label="Search conversations" value={query} onChange={setQuery} />
    {error && <p className="chat-error" role="alert">{error}</p>}
    {loading && !shown.length ? <div className="rail-skeletons" role="status" aria-label="Loading conversations">{[0, 1, 2, 3, 4].map((n) => <div key={n}><Skeleton /><Skeleton className="skeleton--short" /></div>)}</div> : shown.length ? <ul className="saved-list" aria-busy={loading}>{shown.map((item) => <li key={item.id}><button className={`saved-row ${item.id === activeId ? "is-active" : ""}`} aria-current={item.id === activeId ? "true" : undefined} disabled={disabled} onClick={() => onOpen(item.id)}><span className="rail-row__title"><MessageSquare size={15} aria-hidden="true" /><strong>{item.title || "Untitled conversation"}</strong></span><small>{item.message_count} {item.message_count === 1 ? "message" : "messages"} · {formatRelative(item.updated_at)}{item.shared && <span className="rail-row__shared"><Users size={11} aria-hidden="true" /> Shared</span>}</small></button></li>)}</ul> : error ? null : <div className="rail-empty"><MessageSquare size={20} aria-hidden="true" /><p>{search ? `No conversations match “${search}”.` : "No conversations yet. Send a message and keep “Save to my history” on."}</p></div>}
    {hasMore && <Button variant="secondary" disabled={loading} onClick={() => void loadMore()}>{loading ? "Loading…" : "Load more conversations"}</Button>}
    <Button variant="ghost" onClick={() => void refresh()} disabled={loading} icon={<RefreshCw size={15} />}>Refresh conversations</Button>
  </aside>;
}
