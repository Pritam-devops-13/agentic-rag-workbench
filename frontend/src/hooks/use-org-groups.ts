"use client";

import { useCallback, useEffect, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { OrgGroup, OrgGroupOverview, OrgMember } from "@/lib/types";

import type { AccessNotice } from "@/hooks/use-org-access";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** The organization's groups with their members, and what an administrator can do to them. */
export function useOrgGroups() {
  const [groups, setGroups] = useState<OrgGroupOverview[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<AccessNotice | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setGroups(await apiRequest<OrgGroupOverview[]>("/org/groups/overview"));
    } catch (caught) {
      setGroups([]);
      setError(messageOf(caught, "The groups could not be loaded."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => void refresh());
  }, [refresh]);

  // One place for "mark busy, run, report": every action below differs only in the call and what it changes locally.
  const act = useCallback(async (key: string, work: () => Promise<string>, failure: string): Promise<boolean> => {
    setBusy(key);
    setNotice(null);
    try {
      setNotice({ tone: "success", text: await work() });
      return true;
    } catch (caught) {
      setNotice({ tone: "error", text: messageOf(caught, failure) });
      return false;
    } finally {
      setBusy(null);
    }
  }, []);

  const create = useCallback(
    (name: string, description: string) =>
      act("new", async () => {
        const made = await apiRequest<OrgGroup>("/org/groups", { method: "POST", body: JSON.stringify({ name, description }) });
        setGroups((current) => [...current, { ...made, member_ids: [] }].sort((a, b) => a.name.localeCompare(b.name)));
        return `The group ${made.name} was created.`;
      }, "The group could not be created."),
    [act]
  );

  const rename = useCallback(
    (group: OrgGroup, name: string) =>
      act(group.id, async () => {
        const changed = await apiRequest<OrgGroup>(`/org/groups/${encodeURIComponent(group.id)}`, { method: "PATCH", body: JSON.stringify({ name }) });
        setGroups((current) => current.map((item) => (item.id === group.id ? { ...item, name: changed.name, description: changed.description } : item)));
        return `The group is now called ${changed.name}.`;
      }, "The group could not be renamed."),
    [act]
  );

  const remove = useCallback(
    (group: OrgGroup) =>
      act(group.id, async () => {
        await apiRequest<void>(`/org/groups/${encodeURIComponent(group.id)}`, { method: "DELETE" });
        setGroups((current) => current.filter((item) => item.id !== group.id));
        return `The group ${group.name} was deleted. Whatever it was given access to is no longer open to its members.`;
      }, "The group could not be deleted."),
    [act]
  );

  const addMember = useCallback(
    (group: OrgGroup, person: OrgMember) =>
      act(group.id, async () => {
        await apiRequest<void>(`/org/groups/${encodeURIComponent(group.id)}/members/${encodeURIComponent(person.user_id)}`, { method: "PUT" });
        setGroups((current) => current.map((item) => (item.id === group.id && !item.member_ids.includes(person.user_id) ? { ...item, member_ids: [...item.member_ids, person.user_id] } : item)));
        return `${person.name} is now in ${group.name} and has what the group was given.`;
      }, "The person could not be added to the group."),
    [act]
  );

  const removeMember = useCallback(
    (group: OrgGroup, person: OrgMember) =>
      act(group.id, async () => {
        await apiRequest<void>(`/org/groups/${encodeURIComponent(group.id)}/members/${encodeURIComponent(person.user_id)}`, { method: "DELETE" });
        setGroups((current) => current.map((item) => (item.id === group.id ? { ...item, member_ids: item.member_ids.filter((id) => id !== person.user_id) } : item)));
        return `${person.name} was removed from ${group.name} and no longer has what only the group gave them.`;
      }, "The person could not be removed from the group."),
    [act]
  );

  return { groups, loading, error, busy, notice, dismissNotice: () => setNotice(null), refresh, create, rename, remove, addMember, removeMember };
}
