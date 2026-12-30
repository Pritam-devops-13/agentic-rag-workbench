"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { apiRequest } from "@/lib/api";
import { withBookmark, withoutBookmark } from "@/lib/bookmarks";
import type { Bookmark } from "@/lib/types";

/** The questions the person bookmarked in one saved conversation (a session of chat or of the agent). They live on the server
 *  with the conversation, private to the person, so they are there again when it is reopened. A chat that is not saved has
 *  none (`conversationId` null). Adding and removing show at once and are put back if the server says no. */
export function useBookmarks(conversationId: string | null) {
  // Tagged with the conversation they belong to, so switching conversations never shows the last one's list.
  const [loaded, setLoaded] = useState<{ id: string; list: Bookmark[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const items = useMemo(() => (conversationId && loaded?.id === conversationId ? loaded.list : []), [conversationId, loaded]);

  useEffect(() => {
    if (!conversationId) return;
    let current = true;
    apiRequest<Bookmark[]>(`/conversations/${conversationId}/bookmarks`)
      // Bookmarks are a side panel: an answer that is not a list must leave it empty, never take the page down with it.
      .then((list) => { if (current) { setLoaded({ id: conversationId, list: Array.isArray(list) ? list : [] }); setError(null); } })
      .catch(() => { if (current) setError("Bookmarks could not be loaded."); });
    return () => { current = false; };
  }, [conversationId]);

  const edit = useCallback((id: string, change: (list: Bookmark[]) => Bookmark[]) => {
    setLoaded((now) => ({ id, list: change(now?.id === id ? now.list : []) }));
  }, []);

  const add = useCallback(async (seq: number, excerpt: string) => {
    if (!conversationId) return;
    setError(null);
    const placeholder: Bookmark = { seq, excerpt, created_at: new Date().toISOString() };
    edit(conversationId, (list) => withBookmark(list, placeholder));
    try {
      const saved = await apiRequest<Bookmark>(`/conversations/${conversationId}/bookmarks/${seq}`, { method: "PUT" });
      edit(conversationId, (list) => withBookmark(list, saved));
    } catch (caught) {
      edit(conversationId, (list) => withoutBookmark(list, seq));
      setError(caught instanceof Error && caught.message ? caught.message : "The bookmark could not be saved.");
    }
  }, [conversationId, edit]);

  const remove = useCallback(async (seq: number) => {
    if (!conversationId) return;
    setError(null);
    const before = items.find((item) => item.seq === seq);
    edit(conversationId, (list) => withoutBookmark(list, seq));
    try {
      await apiRequest<void>(`/conversations/${conversationId}/bookmarks/${seq}`, { method: "DELETE" });
    } catch (caught) {
      if (before) edit(conversationId, (list) => withBookmark(list, before));
      setError(caught instanceof Error && caught.message ? caught.message : "The bookmark could not be removed.");
    }
  }, [conversationId, edit, items]);

  const has = useCallback((seq: number | undefined) => seq !== undefined && items.some((item) => item.seq === seq), [items]);
  return { items, has, add, remove, error, dismissError: () => setError(null) };
}
