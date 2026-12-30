"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import {
  PAGE_SIZE,
  POLL_MS,
  askedPair,
  describeChannelError,
  highestSeq,
  mergeMessages,
  sourcesOf,
  transcriptPath,
  type AskResult,
  type Channel,
  type ChannelCitation,
  type ChannelFailure,
  type ChannelMessage,
  type ChannelTranscript,
  type Workspace
} from "@/lib/channels";

/** How many pages of news one catch-up reads before it leaves the rest to the next one. */
const MAX_ROUNDS = 5;

type WorkspacesState = { status: "loading" } | { status: "ready"; items: Workspace[] } | { status: "failed"; failure: ChannelFailure };

/** The workspaces the caller is in. `disabled` is true when the deployment has none (the API answers 503). */
export function useWorkspaces() {
  const [state, setState] = useState<WorkspacesState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    apiRequest<Workspace[]>("/projects").then(
      (items) => { if (live) setState({ status: "ready", items: Array.isArray(items) ? items : [] }); },
      (caught) => { if (live) setState({ status: "failed", failure: describeChannelError(caught, "workspaces") }); }
    );
    return () => { live = false; };
  }, [attempt]);

  const retry = useCallback(() => {
    setState({ status: "loading" });
    setAttempt((count) => count + 1);
  }, []);

  const failure = state.status === "failed" ? state.failure : null;
  return { workspaces: state.status === "ready" ? state.items : [], loading: state.status === "loading", failure, disabled: failure?.kind === "disabled", retry };
}

/** The channels of one workspace that the caller is in (null: no workspace chosen), and starting a new one.
 *
 *  The answer is remembered with the workspace it answers, so choosing another workspace never shows the previous one's
 *  channels. `refresh` reads the list again without blanking it. */
export function useChannelList(projectId: string | null) {
  const [shown, setShown] = useState<{ projectId: string; channels: Channel[] } | null>(null);
  const [failed, setFailed] = useState<{ projectId: string; failure: ChannelFailure } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [creating, setCreating] = useState(false);
  const [createFailure, setCreateFailure] = useState<ChannelFailure | null>(null);

  useEffect(() => {
    if (!projectId) return;
    let live = true;
    apiRequest<Channel[]>(`/projects/${encodeURIComponent(projectId)}/channels`).then(
      (channels) => {
        if (!live) return;
        setShown({ projectId, channels });
        setFailed(null);
      },
      (caught) => { if (live) setFailed({ projectId, failure: describeChannelError(caught, "channels") }); }
    );
    return () => { live = false; };
  }, [projectId, attempt]);

  const refresh = useCallback(() => setAttempt((count) => count + 1), []);

  /** Start a channel; the new one is returned (and put first in the list), or null with `createFailure` saying why. */
  const create = useCallback(async (title: string): Promise<Channel | null> => {
    if (!projectId) return null;
    setCreating(true);
    setCreateFailure(null);
    try {
      const channel = await apiRequest<Channel>(`/projects/${encodeURIComponent(projectId)}/channels`, { method: "POST", body: JSON.stringify({ title }) });
      setShown((current) => (current?.projectId === projectId ? { projectId, channels: [channel, ...current.channels.filter((item) => item.id !== channel.id)] } : current));
      return channel;
    } catch (caught) {
      setCreateFailure(describeChannelError(caught, "create"));
      return null;
    } finally {
      setCreating(false);
    }
  }, [projectId]);

  /** A channel that was renamed elsewhere on the screen, in the list too. */
  const replace = useCallback((channel: Channel) => {
    setShown((current) => (current ? { ...current, channels: current.channels.map((item) => (item.id === channel.id ? { ...channel, can: null } : item)) } : current));
  }, []);

  /** A channel that was deleted. */
  const forget = useCallback((id: string) => {
    setShown((current) => (current ? { ...current, channels: current.channels.filter((item) => item.id !== id) } : current));
  }, []);

  const here = shown !== null && shown.projectId === projectId;
  const failure = failed !== null && failed.projectId === projectId ? failed.failure : null;
  return {
    channels: here ? shown.channels : [],
    loading: projectId !== null && !here && failure === null,
    failure,
    refresh,
    create,
    creating,
    createFailure,
    replace,
    forget
  };
}

type Opened = { channel: Channel; messages: ChannelMessage[]; hasMore: boolean };

/** A turn whose answer the server could not keep: the asker has it, the others will not. It is shown, not stored. */
export type UnsavedTurn = { key: number; question: string; answer: string; model: string; citations: ChannelCitation[] };

const sameChannel = (a: Channel, b: Channel) => JSON.stringify(a) === JSON.stringify(b);

/** One open channel: its transcript, kept up to date, and asking in it.
 *
 *  Meant to live under a `key` of the channel's id: when another channel is opened the component is made anew, so nothing
 *  of the previous one is left over.
 *
 *  Reading. The newest messages come first (`hasMore` says there are older ones, `loadEarlier` reads them). While the
 *  tab is visible the channel asks for what is new every few seconds, with `after_seq` set to the highest sequence number
 *  the *server's transcript* has given; messages are merged by `seq`, so nothing shows twice. The asker's own pair is
 *  shown at once but does not move that cursor: other people's messages that were saved before it are still fetched.
 *
 *  Asking. The question shows as `pending` straight away; the stored pair replaces it when the request returns. If the
 *  server kept nothing (`history_saved` false) the turn is kept in `unsaved` for the asker alone. */
export function useChannel(channelId: string, askerEmail: string | null = null) {
  const [opened, setOpened] = useState<Opened | null>(null);
  const [failure, setFailure] = useState<ChannelFailure | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [pending, setPending] = useState<string | null>(null);
  const [askFailure, setAskFailure] = useState<ChannelFailure | null>(null);
  const [unsaved, setUnsaved] = useState<UnsavedTurn[]>([]);
  const [updatesFailed, setUpdatesFailed] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [earlierFailure, setEarlierFailure] = useState<ChannelFailure | null>(null);
  const [saving, setSaving] = useState(false);
  const [actionFailure, setActionFailure] = useState<ChannelFailure | null>(null);

  // What asynchronous work reads: the newest transcript, the next `after_seq`, and what is in flight.
  const store = useRef<Opened | null>(null);
  const cursor = useRef(0);
  const asking = useRef(false);
  const polling = useRef(false);
  const earlierBusy = useRef(false);
  const gone = useRef(false);
  const alive = useRef(true);
  const nextKey = useRef(0);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const commit = useCallback((next: Opened) => {
    store.current = next;
    setOpened(next);
  }, []);

  useEffect(() => {
    let live = true;
    apiRequest<ChannelTranscript>(transcriptPath(channelId)).then(
      (page) => {
        if (!live) return;
        cursor.current = highestSeq(page.messages);
        commit({ channel: page.channel, messages: mergeMessages([], page.messages), hasMore: page.has_more });
        setFailure(null);
      },
      (caught) => { if (live) setFailure(describeChannelError(caught, "open")); }
    );
    return () => { live = false; };
  }, [channelId, attempt, commit]);

  const retry = useCallback(() => {
    setFailure(null);
    setAttempt((count) => count + 1);
  }, []);

  /** Read what is newer than the cursor and merge it in. Quiet: a failure only marks the updates as late, except a
   *  404, which means the caller is no longer in the channel. */
  const catchUp = useCallback(async (): Promise<void> => {
    if (polling.current || !store.current || gone.current) return;
    polling.current = true;
    try {
      for (let round = 0; round < MAX_ROUNDS; round += 1) {
        const page = await apiRequest<ChannelTranscript>(transcriptPath(channelId, { afterSeq: cursor.current }));
        const current = store.current;
        if (!alive.current || !current) return;
        setUpdatesFailed(false);
        cursor.current = Math.max(cursor.current, highestSeq(page.messages));
        if (page.messages.length || !sameChannel(page.channel, current.channel)) {
          commit({ ...current, channel: page.channel, messages: page.messages.length ? mergeMessages(current.messages, page.messages) : current.messages });
        }
        if (page.messages.length < PAGE_SIZE) return;
      }
    } catch (caught) {
      if (!alive.current) return;
      const failed = describeChannelError(caught, "open");
      if (failed.kind === "not_found") {
        gone.current = true;
        setFailure(failed);
      } else {
        setUpdatesFailed(true);
      }
    } finally {
      polling.current = false;
    }
  }, [channelId, commit]);

  // Every few seconds, only while the tab is visible (and not while this person's own question is being answered: the
  // answer brings its own catch-up). Coming back to a hidden tab reads at once.
  useEffect(() => {
    const tick = () => {
      if (document.visibilityState !== "hidden" && !asking.current) void catchUp();
    };
    const timer = setInterval(tick, POLL_MS);
    const visible = () => {
      if (document.visibilityState === "visible") tick();
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [catchUp]);

  /** Put a question to the workspace's documents. True when it was answered. The caller keeps the text on false. */
  const ask = useCallback(async (question: string): Promise<boolean> => {
    if (asking.current || !store.current) return false;
    asking.current = true;
    setPending(question);
    setAskFailure(null);
    let stored = false;
    try {
      const result = await apiRequest<AskResult>(`/channels/${encodeURIComponent(channelId)}/ask`, { method: "POST", body: JSON.stringify({ question }) });
      if (!alive.current) return true;
      const pair = askedPair(question, result, askerEmail);
      const current = store.current;
      if (pair && current) {
        commit({ ...current, messages: mergeMessages(current.messages, pair) });
        stored = true;
      } else {
        const key = (nextKey.current += 1);
        setUnsaved((turns) => [...turns, { key, question, answer: result.answer, model: result.model, citations: sourcesOf(result) }]);
      }
    } catch (caught) {
      if (alive.current) setAskFailure(describeChannelError(caught, "ask"));
      return false;
    } finally {
      asking.current = false;
      if (alive.current) setPending(null);
    }
    // The stored pair (with its real time and author) replaces the one just shown, and so does anything others said meanwhile.
    if (stored) await catchUp();
    return true;
  }, [channelId, askerEmail, commit, catchUp]);

  /** Older messages, put before the ones shown. */
  const loadEarlier = useCallback(async (): Promise<boolean> => {
    const current = store.current;
    if (!current || earlierBusy.current || !current.hasMore || !current.messages.length) return false;
    earlierBusy.current = true;
    setLoadingEarlier(true);
    setEarlierFailure(null);
    try {
      const page = await apiRequest<ChannelTranscript>(transcriptPath(channelId, { beforeSeq: current.messages[0].seq }));
      const latest = store.current;
      if (!alive.current || !latest) return false;
      commit({ ...latest, messages: mergeMessages(latest.messages, page.messages), hasMore: page.has_more });
      return true;
    } catch (caught) {
      if (alive.current) setEarlierFailure(describeChannelError(caught, "open"));
      return false;
    } finally {
      earlierBusy.current = false;
      if (alive.current) setLoadingEarlier(false);
    }
  }, [channelId, commit]);

  /** Rename the channel (only when `channel.can.manage`). The renamed channel, or null with `actionFailure` saying why. */
  const rename = useCallback(async (title: string): Promise<Channel | null> => {
    setSaving(true);
    setActionFailure(null);
    try {
      const updated = await apiRequest<Channel>(`/channels/${encodeURIComponent(channelId)}`, { method: "PATCH", body: JSON.stringify({ title }) });
      const current = store.current;
      if (current && alive.current) commit({ ...current, channel: { ...updated, can: current.channel.can } });
      return updated;
    } catch (caught) {
      if (alive.current) setActionFailure(describeChannelError(caught, "rename"));
      return null;
    } finally {
      if (alive.current) setSaving(false);
    }
  }, [channelId, commit]);

  /** Delete the channel and everything said in it (only when `channel.can.manage`). True when it is gone. */
  const remove = useCallback(async (): Promise<boolean> => {
    setSaving(true);
    setActionFailure(null);
    try {
      await apiRequest<void>(`/channels/${encodeURIComponent(channelId)}`, { method: "DELETE" });
      gone.current = true;
      return true;
    } catch (caught) {
      if (alive.current) setActionFailure(describeChannelError(caught, "delete"));
      return false;
    } finally {
      if (alive.current) setSaving(false);
    }
  }, [channelId]);

  return {
    channel: opened?.channel ?? null,
    messages: opened?.messages ?? [],
    hasMore: opened?.hasMore ?? false,
    loading: opened === null && failure === null,
    failure,
    retry,
    pending,
    unsaved,
    askFailure,
    updatesFailed,
    loadingEarlier,
    earlierFailure,
    loadEarlier,
    ask,
    rename,
    remove,
    saving,
    actionFailure
  };
}
