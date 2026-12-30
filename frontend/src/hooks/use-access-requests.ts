"use client";

import { useCallback, useEffect, useState } from "react";

import { apiRequest } from "@/lib/api";
import {
  AGENTS_PATH,
  MINE_PATH,
  buildRequest,
  decidePath,
  describeRequestError,
  listPath,
  membersPath,
  noteBody,
  submitPath,
  type AccessRequest,
  type RequestDraft,
  type RequestFailure,
  type StatusFilter,
  type WorkspaceMember
} from "@/lib/access-requests";

/** Said by the approvals screen after a decision, so the count in the navigation reads the list again. */
export const APPROVALS_CHANGED = "ai-lab:approvals-changed";

type ListState = { key: string; items: AccessRequest[] } | null;

/** One list of requests from `path`, remembered with the path it answers so a new filter never shows the old rows.
 *  `refresh` reads it again without blanking it. */
function useRequestList(path: string, action: "mine" | "list") {
  const [shown, setShown] = useState<ListState>(null);
  const [failed, setFailed] = useState<{ key: string; failure: RequestFailure } | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    apiRequest<AccessRequest[]>(path).then(
      (items) => {
        if (!live) return;
        setShown({ key: path, items });
        setFailed(null);
      },
      (caught) => { if (live) setFailed({ key: path, failure: describeRequestError(caught, action) }); }
    );
    return () => { live = false; };
  }, [path, action, attempt]);

  const refresh = useCallback(() => setAttempt((count) => count + 1), []);
  const here = shown?.key === path;
  const failure = failed?.key === path ? failed.failure : null;
  return { requests: here ? shown.items : [], loaded: here, loading: !here && failure === null, failure, refresh };
}

/** The caller's own requests, newest first. */
export function useMyRequests() {
  return useRequestList(MINE_PATH, "mine");
}

/** Every request with the given status (administrators only); "all" asks for no status. */
export function useAdminRequests(filter: StatusFilter) {
  return useRequestList(listPath(filter), "list");
}

/** How many requests wait for a decision, for the navigation. Quiet: a failure shows no count. Reads again when the
 *  approvals screen announces a decision. */
export function usePendingApprovals(enabled: boolean): number | null {
  const [count, setCount] = useState<number | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    let live = true;
    apiRequest<AccessRequest[]>(listPath("pending")).then(
      (items) => { if (live) setCount(items.length); },
      () => { if (live) setCount(null); }
    );
    return () => { live = false; };
  }, [enabled, attempt]);

  useEffect(() => {
    const again = () => setAttempt((n) => n + 1);
    window.addEventListener(APPROVALS_CHANGED, again);
    return () => window.removeEventListener(APPROVALS_CHANGED, again);
  }, []);

  return enabled ? count : null;
}

/** The people of one workspace (null: none chosen). Read only when asked for, since only "remove a person" needs it. */
export function useWorkspaceMembers(projectId: string | null) {
  const [shown, setShown] = useState<{ projectId: string; members: WorkspaceMember[] } | null>(null);
  const [failed, setFailed] = useState<{ projectId: string; failure: RequestFailure } | null>(null);

  useEffect(() => {
    if (!projectId) return;
    let live = true;
    apiRequest<WorkspaceMember[]>(membersPath(projectId)).then(
      (members) => { if (live) { setShown({ projectId, members }); setFailed(null); } },
      (caught) => { if (live) setFailed({ projectId, failure: describeRequestError(caught, "members") }); }
    );
    return () => { live = false; };
  }, [projectId]);

  const here = projectId !== null && shown?.projectId === projectId;
  const failure = projectId !== null && failed?.projectId === projectId ? failed.failure : null;
  return { members: here ? shown.members : [], loading: projectId !== null && !here && failure === null, failure };
}

/** The names of the agents that belong to one workspace (null: none chosen), for the form that asks to delete one. They come from
 *  the agent list, where a workspace agent carries its workspace's id; read when a workspace is chosen. */
export function useWorkspaceAgents(projectId: string | null) {
  const enabled = projectId !== null;
  const [all, setAll] = useState<Array<{ name: string; project_id?: string | null }> | null>(null);
  const [failure, setFailure] = useState<RequestFailure | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let live = true;
    apiRequest<Array<{ name: string; project_id?: string | null }>>(AGENTS_PATH).then(
      (agents) => { if (live) { setAll(Array.isArray(agents) ? agents : []); setFailure(null); } },
      (caught) => { if (live) setFailure(describeRequestError(caught, "agents")); }
    );
    return () => { live = false; };
  }, [enabled]);

  const agents = projectId !== null && all ? all.filter((agent) => agent.project_id === projectId).map((agent) => agent.name).sort() : [];
  return { agents, loading: enabled && all === null && failure === null, failure: enabled ? failure : null };
}

/** Make a request. The stored request comes back, or null with `failure` saying why. */
export function useSubmitRequest() {
  const [submitting, setSubmitting] = useState(false);
  const [failure, setFailure] = useState<RequestFailure | null>(null);

  const submit = useCallback(async (draft: RequestDraft): Promise<AccessRequest | null> => {
    setSubmitting(true);
    setFailure(null);
    try {
      return await apiRequest<AccessRequest>(submitPath(draft.projectId), { method: "POST", body: JSON.stringify(buildRequest(draft)) });
    } catch (caught) {
      setFailure(describeRequestError(caught, "submit"));
      return null;
    } finally {
      setSubmitting(false);
    }
  }, []);

  const clear = useCallback(() => setFailure(null), []);
  return { submit, submitting, failure, clear };
}

/** Approve or reject one request, with an optional note. Only one decision is in flight at a time (`busyId`). */
export function useDecide() {
  const [busyId, setBusyId] = useState<string | null>(null);

  /** The decided request, or the failure (a 409 means someone else got there first). */
  const decide = useCallback(async (id: string, action: "approve" | "reject", note: string): Promise<{ request: AccessRequest } | { failure: RequestFailure }> => {
    setBusyId(id);
    try {
      const body = noteBody(note);
      const request = await apiRequest<AccessRequest>(decidePath(id, action), { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) });
      if (typeof window !== "undefined") window.dispatchEvent(new Event(APPROVALS_CHANGED));
      return { request };
    } catch (caught) {
      const failure = describeRequestError(caught, "decide");
      if (failure.kind === "conflict" && typeof window !== "undefined") window.dispatchEvent(new Event(APPROVALS_CHANGED));
      return { failure };
    } finally {
      setBusyId(null);
    }
  }, []);

  return { decide, busyId };
}
