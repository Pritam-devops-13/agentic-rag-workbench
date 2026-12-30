"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import type { Names, OrgUsage, UsagePeriod } from "@/lib/org-usage";
import type { OrgMember } from "@/lib/types";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);

/** The organization's token use for a period (administrators only: the API refuses anyone else). The latest request wins, so
 *  switching period quickly never shows an older answer. */
export function useOrgUsage(period: UsagePeriod) {
  const [usage, setUsage] = useState<OrgUsage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const newest = useRef(0);

  const load = useCallback(async () => {
    const ticket = ++newest.current;
    setLoading(true);
    try {
      const found = await apiRequest<OrgUsage>(`/org/usage?period=${encodeURIComponent(period)}`);
      if (ticket !== newest.current) return;
      setUsage(found);
      setError(null);
    } catch (caught) {
      if (ticket !== newest.current) return;
      setError(messageOf(caught, "Usage could not be loaded."));
    } finally {
      if (ticket === newest.current) setLoading(false);
    }
  }, [period]);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  return { usage, loading, error, refresh: load };
}

/** What the ledger calls ids, as names: the people and the workspaces of the organization. Read quietly: when either list cannot
 *  be had, the screen still shows its numbers, with the ids shortened, and says so. */
export function useUsageNames(): { names: Names; complete: boolean } {
  const [names, setNames] = useState<Names>({ people: new Map(), workspaces: new Map() });
  const [complete, setComplete] = useState(true);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const [members, workspaces] = await Promise.allSettled([apiRequest<OrgMember[]>("/org/members"), apiRequest<Workspace[]>("/projects")]);
      if (cancelled) return;
      const people = new Map<string, { name: string; email: string }>();
      if (members.status === "fulfilled" && Array.isArray(members.value)) for (const person of members.value) people.set(person.user_id, { name: person.name, email: person.email });
      const spaces = new Map<string, string>();
      if (workspaces.status === "fulfilled" && Array.isArray(workspaces.value)) for (const space of workspaces.value) spaces.set(space.id, space.name);
      setNames({ people, workspaces: spaces });
      setComplete(members.status === "fulfilled" && workspaces.status === "fulfilled");
    })();
    return () => { cancelled = true; };
  }, []);

  return { names, complete };
}
