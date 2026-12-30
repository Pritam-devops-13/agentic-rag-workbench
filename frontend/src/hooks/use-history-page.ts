"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { apiRequest } from "@/lib/api";

type Page<T> = { items: T[]; next_cursor: string | null; has_more: boolean };

export function useHistoryPage<T>(path: string, refreshKey?: string | null) {
  const [items, setItems] = useState<T[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const loadedPath = useRef<string | null>(null);
  const load = useCallback(async (next?: string) => {
    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    setLoading(true); setError(null);
    // A refresh of the same list keeps what is on screen until the new page arrives; a different list starts empty.
    if (!next && loadedPath.current !== path) { setItems([]); setCursor(null); }
    try {
      const page = await apiRequest<Page<T>>(`${path}&limit=25${next ? `&cursor=${encodeURIComponent(next)}` : ""}`, { signal: request.signal });
      if (!request.signal.aborted) {
        loadedPath.current = path;
        setItems(previous => next ? [...previous, ...page.items] : page.items);
        setCursor(page.next_cursor);
      }
    } catch (caught) {
      if (!request.signal.aborted) setError(caught instanceof Error ? caught.message : "History could not be loaded.");
    } finally { if (!request.signal.aborted) setLoading(false); }
  }, [path]);
  useEffect(() => {
    let active = true;
    queueMicrotask(() => { if (active) void load(); });
    return () => { active = false; controller.current?.abort(); };
  }, [load, refreshKey]);
  return { items, loading, error, hasMore: Boolean(cursor), refresh: () => load(), loadMore: () => cursor && load(cursor) };
}
