"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, apiRequest } from "@/lib/api";
import type { AuditLine, LimitsBody, OrgBudget, PlatformDefaults, SupervisorLimits } from "@/lib/limits";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);

export type Saved = { ok: true } | { ok: false; message: string };

/** One GET that can be repeated, and one PUT that reports the server's own words when it refuses. The latest read wins. */
function useLimitsResource<T>(path: string | null, failure: string) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const newest = useRef(0);

  const load = useCallback(async () => {
    if (path === null) return;
    const ticket = ++newest.current;
    setLoading(true);
    try {
      const found = await apiRequest<T>(path);
      if (ticket !== newest.current) return;
      setData(found);
      setError(null);
    } catch (caught) {
      if (ticket === newest.current) setError(messageOf(caught, failure));
    } finally {
      if (ticket === newest.current) setLoading(false);
    }
  }, [path, failure]);

  useEffect(() => {
    if (path === null) { newest.current++; queueMicrotask(() => { setData(null); setLoading(false); setError(null); }); return; }
    queueMicrotask(() => void load());
  }, [path, load]);

  const save = useCallback(async (savePath: string, body: unknown, refused: string): Promise<Saved> => {
    setSaving(true);
    try {
      const saved = await apiRequest<T>(savePath, { method: "PUT", body: JSON.stringify(body) });
      newest.current++;
      setData(saved);
      setError(null);
      return { ok: true };
    } catch (caught) {
      return { ok: false, message: caught instanceof ApiError || caught instanceof Error ? messageOf(caught, refused) : refused };
    } finally {
      setSaving(false);
    }
  }, []);

  return { data, loading, error, saving, refresh: load, save };
}

/** The supervisor's view of one organization's limits, and saving them. */
export function useOrganizationLimits(tenantId: string) {
  const base = `/platform/organizations/${encodeURIComponent(tenantId)}/limits`;
  const resource = useLimitsResource<SupervisorLimits>(base, "This organization's limits could not be loaded.");
  const { save } = resource;
  const saveLimits = useCallback((body: LimitsBody) => save(base, body, "The limits could not be saved."), [save, base]);
  return { ...resource, saveLimits };
}

/** The models organizations get unless the supervisor gave them a list of their own, and changing that. */
export function usePlatformDefaults() {
  const resource = useLimitsResource<PlatformDefaults>("/platform/limits/defaults", "The default models could not be loaded.");
  const { save } = resource;
  const saveDefaults = useCallback((models: string[] | null) => save("/platform/limits/defaults", { default_models: models }, "The default models could not be saved."), [save]);
  return { ...resource, saveDefaults };
}

/** An administrator's view of their own organization's budget, and saving the split. */
export function useOrgBudget() {
  const resource = useLimitsResource<OrgBudget>("/org/budget", "The budget could not be loaded.");
  const { save } = resource;
  const saveShares = useCallback((shares: Array<{ project_id: string | null; amount_usd: number }>) => save("/org/budget/shares", { shares }, "The split could not be saved."), [save]);
  return { ...resource, saveShares };
}

/** Older changes to an organization's limits, a page at a time after the ones already in hand. ``before`` is the id of the oldest line shown. */
export function useOlderChanges(tenantId: string) {
  const [lines, setLines] = useState<AuditLine[]>([]);
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadMore = useCallback(async (before: number) => {
    setLoading(true);
    setError(null);
    try {
      const page = await apiRequest<AuditLine[]>(`/platform/organizations/${encodeURIComponent(tenantId)}/limits/audit?limit=${CHANGES_PAGE}&before=${before}`);
      setLines((current) => [...current, ...page]);
      if (page.length < CHANGES_PAGE) setDone(true);
    } catch (caught) {
      setError(messageOf(caught, "Older changes could not be loaded."));
    } finally {
      setLoading(false);
    }
  }, [tenantId]);

  return { lines, loading, done, error, loadMore };
}

export const CHANGES_PAGE = 25;
