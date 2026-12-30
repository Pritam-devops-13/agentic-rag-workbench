"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { PromptDeleted, PromptDetail, PromptDraft, PromptOptions, PromptSummary } from "@/lib/types";

export type PromptNotice = { tone: "success" | "error"; text: string };

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);
const path = (name: string, rest = "") => `/prompts/${encodeURIComponent(name)}${rest}`;

/** The prompt templates this organization can use, the one being looked at, and what an administrator can do to it. The API
 *  decides what is allowed; this only carries the calls and reports the outcome. */
export function usePromptLibrary() {
  const [prompts, setPrompts] = useState<PromptSummary[]>([]);
  const [options, setOptions] = useState<PromptOptions | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<PromptDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<PromptNotice | null>(null);
  const latestOpen = useRef(0);

  const loadList = useCallback(async () => {
    const [list, form] = await Promise.allSettled([apiRequest<PromptSummary[]>("/prompts"), apiRequest<PromptOptions>("/prompts/options")]);
    if (list.status === "fulfilled") {
      setPrompts(list.value);
      setError(null);
    } else {
      setPrompts([]);
      setError(messageOf(list.reason, "The templates could not be loaded."));
    }
    // Without the options the library can still be read; only the form's limits are then the defaults.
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

  /** Show one template (null shows none). A slower answer for a template that is no longer the one asked for is dropped. */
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
      const loaded = await apiRequest<PromptDetail>(path(name));
      if (ticket === latestOpen.current) setDetail(loaded);
    } catch (caught) {
      if (ticket === latestOpen.current) {
        setDetail(null);
        setDetailError(messageOf(caught, "The template could not be loaded."));
      }
    } finally {
      if (ticket === latestOpen.current) setDetailLoading(false);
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

  const create = useCallback(
    (name: string, draft: PromptDraft) =>
      act("new", async () => {
        const made = await apiRequest<PromptDetail>("/prompts", { method: "POST", body: JSON.stringify({ name, ...draft }) });
        latestOpen.current += 1;
        setDetail(made);
        await loadList();
        return `The template ${made.name} was created and is live.`;
      }, "The template could not be created."),
    [act, loadList]
  );

  const addVersion = useCallback(
    (name: string, draft: PromptDraft) =>
      act(name, async () => {
        const changed = await apiRequest<PromptDetail>(path(name, "/versions"), { method: "POST", body: JSON.stringify(draft) });
        latestOpen.current += 1;
        setDetail(changed);
        await loadList();
        const added = Math.max(...changed.versions.map((item) => item.version));
        return `Version ${added} was added to staging. Nothing uses it until you promote it.`;
      }, "The version could not be added."),
    [act, loadList]
  );

  const promote = useCallback(
    (name: string, version: number) =>
      act(name, async () => {
        const changed = await apiRequest<PromptDetail>(path(name, "/promote"), { method: "POST", body: JSON.stringify({ version }) });
        latestOpen.current += 1;
        setDetail(changed);
        await loadList();
        return `Version ${version} of ${name} is now live.`;
      }, "The version could not be promoted."),
    [act, loadList]
  );

  const remove = useCallback(
    (name: string) =>
      act(name, async () => {
        const gone = await apiRequest<PromptDeleted>(`${path(name)}?confirm=${encodeURIComponent(name)}`, { method: "DELETE" });
        latestOpen.current += 1;
        setDetail(null);
        await loadList();
        const back = gone.platform_template_now_used ? " The platform's template of that name is used again." : "";
        return `The template ${gone.name} was deleted (${gone.versions_deleted} ${gone.versions_deleted === 1 ? "version" : "versions"}).${back}`;
      }, "The template could not be deleted."),
    [act, loadList]
  );

  return { prompts, options, loading, error, detail, detailLoading, detailError, busy, notice, dismissNotice: () => setNotice(null), refresh, open, create, addVersion, promote, remove };
}
