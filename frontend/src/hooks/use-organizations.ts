"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { Account, AddResponse, Member, OrganizationItem, PendingInvitation } from "@/lib/organizations";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);

export type Outcome = { ok: true } | { ok: false; message: string };

/** One read that can be repeated; the latest answer wins. ``path`` null reads nothing. */
function useRead<T>(path: string | null, failure: string) {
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
      if (ticket === newest.current) setError(messageOf(caught, failure));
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

/** Every organization, by name. */
export function useOrganizations() {
  return useRead<OrganizationItem[]>("/platform/organizations", "The organizations could not be loaded.");
}

/** Creating an organization, with its optional domains. They are added as pending: they grant nothing until verified in WorkOS. */
export function useCreateOrganization() {
  const [creating, setCreating] = useState(false);

  const create = useCallback(async (name: string, domains: string[]): Promise<Outcome & { created?: OrganizationItem }> => {
    setCreating(true);
    try {
      const created = await apiRequest<OrganizationItem>("/platform/organizations", { method: "POST", body: JSON.stringify(domains.length > 0 ? { name, domains } : { name }) });
      return { ok: true, created };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, "The organization could not be created.") };
    } finally {
      setCreating(false);
    }
  }, []);

  return { creating, create };
}

/** The people of one organization and its open invitations, and removing a person. */
export function usePeople(tenantId: string) {
  const base = `/platform/organizations/${encodeURIComponent(tenantId)}`;
  const members = useRead<Member[]>(`${base}/members`, "The people of this organization could not be loaded.");
  const invitations = useRead<PendingInvitation[]>(`${base}/invitations`, "The invitations could not be loaded.");
  const { refresh: refreshMembers } = members;
  const { refresh: refreshInvitations } = invitations;
  const [removing, setRemoving] = useState<string | null>(null);

  const remove = useCallback(async (userId: string): Promise<Outcome> => {
    setRemoving(userId);
    try {
      await apiRequest<void>(`${base}/members/${encodeURIComponent(userId)}`, { method: "DELETE" });
      await refreshMembers();
      return { ok: true };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, "The person could not be removed.") };
    } finally {
      setRemoving(null);
    }
  }, [base, refreshMembers]);

  const refresh = useCallback(async () => { await Promise.all([refreshMembers(), refreshInvitations()]); }, [refreshMembers, refreshInvitations]);
  return { members, invitations, removing, remove, refresh };
}

/** Existing WorkOS accounts: look one up by address, and add accounts straight into an organization (no invitation to accept). */
export function useAccounts() {
  const lookup = useCallback(async (email: string): Promise<{ ok: true; account: Account } | { ok: false; message: string }> => {
    try {
      return { ok: true, account: await apiRequest<Account>("/platform/accounts/lookup", { method: "POST", body: JSON.stringify({ email }) }) };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, "The account could not be looked up.") };
    }
  }, []);

  /** The server's answer, or null when the whole request failed. */
  const addMembers = useCallback(async (tenantId: string, members: Array<{ email: string; role: string }>): Promise<AddResponse | null> => {
    try {
      return await apiRequest<AddResponse>(`/platform/organizations/${encodeURIComponent(tenantId)}/members`, { method: "POST", body: JSON.stringify({ members }) });
    } catch {
      return null;
    }
  }, []);

  return { lookup, addMembers };
}
