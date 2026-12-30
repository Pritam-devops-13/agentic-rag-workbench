"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { UsagePeriod } from "@/lib/org-usage";
import type { OrganizationDetail, PlatformUsage } from "@/lib/platform-usage";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);

/** One read of the platform's usage API: the latest request wins, so switching period or organization quickly never shows an
 *  older answer. ``path`` is null while nothing is selected. */
function useUsageRead<T>(path: string | null, failure: string) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [error, setError] = useState<string | null>(null);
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
      if (ticket !== newest.current) return;
      setError(messageOf(caught, failure));
    } finally {
      if (ticket === newest.current) setLoading(false);
    }
  }, [path, failure]);

  useEffect(() => {
    if (path === null) { newest.current++; queueMicrotask(() => { setData(null); setLoading(false); setError(null); }); return; }
    queueMicrotask(() => void load());
  }, [path, load]);

  return { data, loading, error, refresh: load };
}

/** Every organization's use, cost and month projection for a period. */
export const usePlatformUsage = (period: UsagePeriod) => useUsageRead<PlatformUsage>(`/platform/usage?period=${encodeURIComponent(period)}`, "Usage could not be loaded.");

/** One organization's use and cost, by day, model, workspace and person. Nothing is read while ``tenantId`` is null. */
export const useOrganizationUsage = (tenantId: string | null, period: UsagePeriod) =>
  useUsageRead<OrganizationDetail>(tenantId === null ? null : `/platform/organizations/${encodeURIComponent(tenantId)}/usage?period=${encodeURIComponent(period)}`, "This organization's usage could not be loaded.");
