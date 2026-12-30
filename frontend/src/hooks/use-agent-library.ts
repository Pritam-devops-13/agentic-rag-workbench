"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { AgentDeleted, AgentDraft, AgentOptions, RegistryAgent, RegistryAgentDetail } from "@/lib/types";

export type LibraryNotice = { tone: "success" | "error"; text: string };

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);
/** What a new agent carries besides its draft: the workspace it belongs to (always: the API refuses one without), and the
 *  approved request it is built for. */
export type CreateExtra = { project_id: string | null | undefined; request_id?: string | null };

const path = (name: string, rest = "") => `/agents/${encodeURIComponent(name)}${rest}`;

/** The agents this organization can run, what the form may offer, the one agent being looked at, and what an
 *  administrator can do to it. The API decides what is allowed; this only carries the calls and reports the outcome. */
export function useAgentLibrary() {
  const [agents, setAgents] = useState<RegistryAgent[]>([]);
  const [options, setOptions] = useState<AgentOptions | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<RegistryAgentDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<LibraryNotice | null>(null);
  const latestOpen = useRef(0);

  const loadList = useCallback(async () => {
    const [list, form] = await Promise.allSettled([apiRequest<RegistryAgent[]>("/agents"), apiRequest<AgentOptions>("/agents/options")]);
    if (list.status === "fulfilled") {
      setAgents(list.value);
      setError(null);
    } else {
      setAgents([]);
      setError(messageOf(list.reason, "The agents could not be loaded."));
    }
    // Without the options the library can still be read and run; only the form needs them.
    setOptions(form.status === "fulfilled" ? form.value : null);
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      await loadList();
    } finally {
      setLoading(false);
    }
  }, [loadList]);

  useEffect(() => {
    queueMicrotask(() => void refresh());
  }, [refresh]);

  /** Show one agent (null shows none). A slower answer for an agent that is no longer the one asked for is dropped. */
  const open = useCallback(async (name: string | null) => {
    const ticket = ++latestOpen.current;
    setDetailError(null);
    if (name === null) {
      setDetail(null);
      setDetailLoading(false);
      return;
    }
    setDetailLoading(true);
    try {
      const loaded = await apiRequest<RegistryAgentDetail>(path(name));
      if (ticket === latestOpen.current) setDetail(loaded);
    } catch (caught) {
      if (ticket === latestOpen.current) {
        setDetail(null);
        setDetailError(messageOf(caught, "The agent could not be loaded."));
      }
    } finally {
      if (ticket === latestOpen.current) setDetailLoading(false);
    }
  }, []);

  /** Fetch the agent again without the loading state, so the screen stays as it is (a score arrived, say). */
  const reload = useCallback(async (name: string) => {
    const ticket = latestOpen.current;
    try {
      const loaded = await apiRequest<RegistryAgentDetail>(path(name));
      if (ticket === latestOpen.current) setDetail(loaded);
    } catch {
      // The screen keeps what it has; the next open or refresh shows any real problem.
    }
  }, []);

  // One place for "mark busy, run, report": each action below differs only in the call and what it says afterwards.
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

  /** Make an agent live in a workspace (`extra.project_id`, required: an agent belongs to one); `extra.request_id` says which
   *  approved request it is built for. Without a workspace nothing is sent. */
  const create = useCallback(
    (name: string, draft: AgentDraft, extra: CreateExtra) =>
      act("new", async () => {
        if (!extra.project_id) throw new Error("An agent belongs to a workspace: choose which one.");
        const body = { name, ...draft, project_id: extra.project_id, ...(extra.request_id ? { request_id: extra.request_id } : {}) };
        const made = await apiRequest<RegistryAgentDetail>("/agents", { method: "POST", body: JSON.stringify(body) });
        latestOpen.current += 1;
        setDetail(made);
        await loadList();
        return `The agent ${made.name} was created and is live.`;
      }, "The agent could not be created."),
    [act, loadList]
  );

  const addVersion = useCallback(
    (name: string, draft: AgentDraft) =>
      act(name, async () => {
        const changed = await apiRequest<RegistryAgentDetail>(path(name, "/versions"), { method: "POST", body: JSON.stringify(draft) });
        latestOpen.current += 1;
        setDetail(changed);
        await loadList();
        const added = Math.max(...changed.versions.map((item) => item.version));
        return `Version ${added} was added to staging. It runs for nobody until you promote it.`;
      }, "The version could not be added."),
    [act, loadList]
  );

  /** Make a version live. ``overrideReason`` is why a version that does not pass the server's evaluation gate goes live anyway
   *  (the server records it); it is sent only when there is one. A refusal is shown, and the agent is fetched again: the gate is
   *  answered from what the screen last loaded, which may be out of date by now (an evaluation that has since gone stale). */
  const promote = useCallback(
    async (name: string, version: number, overrideReason?: string) => {
      const done = await act(name, async () => {
        const body = overrideReason ? { version, override_reason: overrideReason } : { version };
        const changed = await apiRequest<RegistryAgentDetail>(path(name, "/promote"), { method: "POST", body: JSON.stringify(body) });
        latestOpen.current += 1;
        setDetail(changed);
        await loadList();
        return `Version ${version} of ${name} is now live.${overrideReason ? " Your reason is recorded on the version." : ""}`;
      }, "The version could not be promoted.");
      if (!done) await reload(name);
      return done;
    },
    [act, loadList, reload]
  );

  const remove = useCallback(
    (name: string, requestId?: string | null) =>
      act(name, async () => {
        const gone = await apiRequest<AgentDeleted>(`${path(name)}?confirm=${encodeURIComponent(name)}${requestId ? `&request_id=${encodeURIComponent(requestId)}` : ""}`, { method: "DELETE" });
        latestOpen.current += 1;
        setDetail(null);
        await loadList();
        const notes = [
          gone.referenced_by.length ? ` ${gone.referenced_by.join(", ")} still ${gone.referenced_by.length === 1 ? "lists" : "list"} it as a hand-off and will skip it.` : "",
          gone.platform_agent_now_used ? " The platform's agent of that name is used again." : ""
        ];
        return `The agent ${gone.name} was deleted (${gone.versions_deleted} ${gone.versions_deleted === 1 ? "version" : "versions"}).${notes.join("")}`;
      }, "The agent could not be deleted."),
    [act, loadList]
  );

  return { agents, options, loading, error, detail, detailLoading, detailError, busy, notice, dismissNotice: () => setNotice(null), refresh, open, reload, create, addVersion, promote, remove };
}
