"use client";

import { useCallback, useEffect, useState } from "react";

import { apiRequest } from "@/lib/api";
import { manageable } from "@/lib/access-requests";
import { NOTICE_PATH, describeReviewError, noticeText, type ReviewAction, type ReviewFailure } from "@/lib/chat-review";
import type { Workspace } from "@/lib/channels";

/** The sentence the organization tells its members about who may read their chats, or null when there is none to tell
 *  (switched off, not answered, or not understood). Quiet: it never blocks anything and never shows an error. */
export function useReviewNotice(): string | null {
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    apiRequest<unknown>(NOTICE_PATH).then(
      (raw) => { if (live) setText(noticeText(raw)); },
      () => { if (live) setText(null); }
    );
    return () => { live = false; };
  }, []);
  return text;
}

type Shown<T> = { key: string; items: T[] };

/** One page of rows from `path` (null: nothing to read yet, so no call is made). The rows are remembered with the path they
 *  answer, so a new page or filter never shows the old rows. `refresh` reads again without blanking the list. */
export function useReadList<T>(path: string | null, action: ReviewAction) {
  const [shown, setShown] = useState<Shown<T> | null>(null);
  const [failed, setFailed] = useState<{ key: string; failure: ReviewFailure } | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (path === null) return;
    let live = true;
    apiRequest<T[]>(path).then(
      (items) => {
        if (!live) return;
        setShown({ key: path, items: Array.isArray(items) ? items : [] });
        setFailed(null);
      },
      (caught) => { if (live) setFailed({ key: path, failure: describeReviewError(caught, action) }); }
    );
    return () => { live = false; };
  }, [path, action, attempt]);

  const refresh = useCallback(() => setAttempt((count) => count + 1), []);
  const here = path !== null && shown?.key === path;
  const failure = path !== null && failed?.key === path ? failed.failure : null;
  return { items: here ? shown.items : [], loaded: here, loading: path !== null && !here && failure === null, failure, refresh };
}

/** One chat, read from `path` only once there is a path: the caller passes null until the person has confirmed that the
 *  opening will be logged. The answer is remembered with its path. `retry` asks again. */
export function useOpenedChat<T>(path: string | null, action: ReviewAction) {
  const [shown, setShown] = useState<{ key: string; chat: T } | null>(null);
  const [failed, setFailed] = useState<{ key: string; failure: ReviewFailure } | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (path === null) return;
    let live = true;
    apiRequest<T>(path).then(
      (chat) => { if (live) { setShown({ key: path, chat }); setFailed(null); } },
      (caught) => { if (live) setFailed({ key: path, failure: describeReviewError(caught, action) }); }
    );
    return () => { live = false; };
  }, [path, action, attempt]);

  const retry = useCallback(() => {
    setFailed(null);
    setAttempt((count) => count + 1);
  }, []);
  const here = path !== null && shown?.key === path;
  const failure = path !== null && failed?.key === path ? failed.failure : null;
  return { chat: here ? shown.chat : null, loading: path !== null && !here && failure === null, failure, retry };
}

type MyWorkspaces = { status: "idle" | "loading" | "failed" } | { status: "ready"; count: number; owns: boolean };

/** The caller's workspaces (GET /projects), asked once for the navigation: whether there is any (the gate for a member who
 *  has not been added anywhere yet) and whether one is owned (the Workspace chats entry). Nothing is asked when `enabled` is
 *  false (an administrator needs no answer). `retry` asks again; `checking` is true while it does, without blanking a
 *  settled answer. A failure is "failed", never "none": it must not be read as "not in a workspace". */
export function useMyWorkspaces(enabled: boolean) {
  const [state, setState] = useState<MyWorkspaces>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [checking, setChecking] = useState(false);
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    apiRequest<Workspace[]>("/projects").then(
      (items) => {
        if (!live) return;
        const list = Array.isArray(items) ? items : [];
        setState({ status: "ready", count: list.length, owns: manageable(list).length > 0 });
        setChecking(false);
      },
      () => { if (live) { setState({ status: "failed" }); setChecking(false); } }
    );
    return () => { live = false; };
  }, [enabled, attempt]);
  const retry = useCallback(() => {
    setChecking(true);
    setState((now) => (now.status === "failed" ? { status: "loading" } : now));
    setAttempt((count) => count + 1);
  }, []);
  return { state: enabled ? state : ({ status: "idle" } as MyWorkspaces), checking, retry };
}

/** Whether the caller owns at least one workspace (GET /projects), for the navigation. Quiet: a failure counts as no.
 *  Nothing is asked when `enabled` is false (an administrator needs no answer). */
export function useOwnsWorkspace(enabled: boolean): boolean {
  const { state } = useMyWorkspaces(enabled);
  return enabled && state.status === "ready" && state.owns;
}
