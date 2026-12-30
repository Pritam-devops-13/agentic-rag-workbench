"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { AccessMatrixSnapshot } from "@/lib/access-matrix";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** The snapshot of direct roles and memberships (for the Overview counts and the lists and role names of Check access).
 *
 *  `loading` is only the very first read. A later read (`refresh`) keeps the old snapshot on screen: `reloading` is for the
 *  Refresh button only, and `refresh(true)` (after a change made elsewhere) does not even set that. */
export function useAccessMatrix() {
  const [snapshot, setSnapshot] = useState<AccessMatrixSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [reloading, setReloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Only the newest read is applied, so a slow old answer can never replace a newer one.
  const newest = useRef(0);

  const load = useCallback(async (quiet: boolean) => {
    const ticket = ++newest.current;
    if (!quiet) setReloading(true);
    try {
      const next = await apiRequest<AccessMatrixSnapshot>("/org/access/matrix");
      if (ticket !== newest.current) return;
      setSnapshot(next);
      setError(null);
    } catch (caught) {
      if (ticket !== newest.current) return;
      setError(messageOf(caught, "The access overview could not be loaded."));
    } finally {
      if (ticket === newest.current) {
        setLoading(false);
        setReloading(false);
      }
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => void load(false));
  }, [load]);

  return { snapshot, loading, reloading, error, refresh: (quiet = false) => load(quiet) };
}
