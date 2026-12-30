"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import { createLimiter } from "@/lib/limiter";
import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";
import type { OrgMember, RegistryAgent } from "@/lib/types";
import type { WorkspaceMember } from "@/lib/workspaces-admin";

import type { Outcome } from "./use-collections";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);
const path = (id: string, tail = "") => `/projects/${encodeURIComponent(id)}${tail}`;
const collectionPath = (id: string) => `/rag/collections/${encodeURIComponent(id)}`;

/** The workspaces an administrator manages, with the collections and agents that give each card its counts. Every change passes the
 *  server's own message on when it refuses (a name taken, a workspace that still holds collections or channels). The agents are read
 *  quietly: a deployment that cannot list them just shows no counts. */
export function useWorkspacesAdmin() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [collections, setCollections] = useState<Collection[]>([]);
  const [agents, setAgents] = useState<RegistryAgent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const newest = useRef(0);
  // The people with a direct role in each workspace, read in the background a few at a time. undefined: still loading, null: could not be read.
  const [memberCounts, setMemberCounts] = useState<Record<string, number | null>>({});
  const asked = useRef(new Set<string>());
  const limiter = useRef(createLimiter(3));

  const load = useCallback(async () => {
    const ticket = ++newest.current;
    setLoading(true);
    const [spaces, listed, registry] = await Promise.allSettled([apiRequest<Workspace[]>("/projects"), apiRequest<Collection[]>("/rag/collections"), apiRequest<RegistryAgent[]>("/agents")]);
    if (ticket !== newest.current) return;
    if (spaces.status === "fulfilled") { setWorkspaces(Array.isArray(spaces.value) ? spaces.value : []); setError(null); }
    else setError(messageOf(spaces.reason, "Workspaces could not be loaded."));
    setCollections(listed.status === "fulfilled" && Array.isArray(listed.value) ? listed.value : []);
    setAgents(registry.status === "fulfilled" && Array.isArray(registry.value) ? registry.value : []);
    setLoading(false);
  }, []);

  useEffect(() => { queueMicrotask(() => void load()); }, [load]);

  useEffect(() => {
    for (const workspace of workspaces) {
      if (asked.current.has(workspace.id)) continue;
      asked.current.add(workspace.id);
      limiter.current(() => apiRequest<WorkspaceMember[]>(path(workspace.id, "/members"))).then(
        (found) => setMemberCounts((current) => ({ ...current, [workspace.id]: Array.isArray(found) ? found.length : null })),
        () => setMemberCounts((current) => ({ ...current, [workspace.id]: null }))
      );
    }
  }, [workspaces]);
  const setMemberCount = useCallback((id: string, count: number) => setMemberCounts((current) => (current[id] === count ? current : { ...current, [id]: count })), []);

  const run = useCallback(async <T,>(key: string, fallback: string, work: () => Promise<T>, after?: () => Promise<void>): Promise<Outcome<T>> => {
    setBusy(key);
    try {
      const value = await work();
      if (after) await after();
      return { ok: true, value };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, fallback) };
    } finally { setBusy(null); }
  }, []);

  const create = useCallback((name: string, description: string) =>
    run("new", "The workspace could not be created.", () => apiRequest<Workspace>("/projects", { method: "POST", body: JSON.stringify({ name: name.trim(), description: description.trim() }) }), load), [run, load]);

  const update = useCallback((id: string, patch: { name?: string; description?: string }) =>
    run(id, "The workspace could not be saved.", () => apiRequest<Workspace>(path(id), { method: "PATCH", body: JSON.stringify(patch) }), load), [run, load]);

  const remove = useCallback((id: string) =>
    run(id, "The workspace could not be deleted.", () => apiRequest<void>(path(id), { method: "DELETE" }), load), [run, load]);

  const renameCollection = useCallback((collection: Collection, name: string) =>
    run(collection.id, "The folder could not be renamed.", () => apiRequest<Collection>(collectionPath(collection.id), { method: "PATCH", body: JSON.stringify({ name: name.trim() }) }), load), [run, load]);

  const deleteCollection = useCallback((collection: Collection) =>
    run(collection.id, "The folder could not be deleted.", () => apiRequest<void>(collectionPath(collection.id), { method: "DELETE" }), load), [run, load]);

  /** Who holds a role in one workspace. Read when a workspace is opened, not for every card. */
  const members = useCallback((id: string): Promise<WorkspaceMember[]> => apiRequest<WorkspaceMember[]>(path(id, "/members")), []);

  /** Everyone in the organization, for the "Add person" picker. Read when the picker is first opened. */
  const organizationPeople = useCallback((): Promise<OrgMember[]> => apiRequest<OrgMember[]>("/org/members"), []);

  /** Give a person their own role in the workspace, or change it (one role per person). */
  const setMemberRole = useCallback((id: string, userId: string, role: string) =>
    run(`${id}:${userId}`, "The role could not be saved.", () => apiRequest<WorkspaceMember>(path(id, "/members"), { method: "POST", body: JSON.stringify({ user_id: userId, role }) })), [run]);

  /** End a person's own role in the workspace (a role they hold through a group is not touched). */
  const removeMember = useCallback((id: string, userId: string) =>
    run(`${id}:${userId}`, "The person could not be removed.", () => apiRequest<void>(path(id, `/members/${encodeURIComponent(userId)}`), { method: "DELETE" })), [run]);

  return { workspaces, collections, agents, memberCounts, setMemberCount, loading, error, busy, reload: load, create, update, remove, renameCollection, deleteCollection, members, organizationPeople, setMemberRole, removeMember };
}
