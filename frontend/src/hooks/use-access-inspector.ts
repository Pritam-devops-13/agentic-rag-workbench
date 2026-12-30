"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { grantRequest, type InspectorResult } from "@/lib/access-inspector";
import { apiRequest } from "@/lib/api";
import { createLimiter } from "@/lib/limiter";

/** Lookups of several people shown together wait their turn two at a time, so five cards do not send five lookups at once. */
export const inspectorQueue = createLimiter(2);

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** What one person or group can do, for the request `path` (null: nobody chosen yet).
 *
 *  Each answer is remembered with the request it answers. While the next request is on its way the previous answer stays
 *  on screen (`pending` says it is not the one asked for), so choosing another page or person never blanks the screen.
 *  After a change the same request is read again quietly: the cell stays `busy` until the new answer is in. */
export function useAccessInspector(path: string | null) {
  const [shown, setShown] = useState<{ path: string; result: InspectorResult } | null>(null);
  const [failed, setFailed] = useState<{ path: string; message: string } | null>(null);
  const [busy, setBusy] = useState<string[]>([]);
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  const newest = useRef(0);

  const load = useCallback(async (target: string, quiet: boolean) => {
    const ticket = ++newest.current;
    try {
      const result = await (quiet ? apiRequest<InspectorResult>(target) : inspectorQueue(() => apiRequest<InspectorResult>(target)));
      if (ticket !== newest.current) return;
      setShown({ path: target, result });
      setFailed(null);
    } catch (caught) {
      if (ticket !== newest.current) return;
      const detail = messageOf(caught, "");
      setFailed({ path: target, message: quiet ? `The change was saved, but the page could not be refreshed. ${detail || "Reload to see it."}` : detail || "Access could not be loaded." });
    }
  }, []);

  useEffect(() => {
    if (path) queueMicrotask(() => void load(path, false));
  }, [path, load]);

  /** Make `role` the direct role on a workspace (null: remove it). Collections have no roles to change. `summary` is for the message if it fails. */
  const change = useCallback(
    async (resource: { kind: "project"; id: string }, role: string | null, summary: string): Promise<boolean> => {
      const subject = shown?.result.subject;
      if (!path || !subject) return false;
      const key = `${resource.kind}:${resource.id}`;
      setFailure(null);
      setBusy((current) => [...current, key]);
      let saved = false;
      try {
        const request = grantRequest(subject, resource, role);
        await apiRequest<void>(request.path, { method: request.method, ...(request.body ? { body: JSON.stringify(request.body) } : {}) });
        saved = true;
      } catch (caught) {
        setFailure({ key, message: `Could not change ${summary}. ${messageOf(caught, "Try again.")}` });
      }
      if (saved) await load(path, true);
      setBusy((current) => {
        const at = current.indexOf(key);
        return at < 0 ? current : current.filter((_, position) => position !== at);
      });
      return saved;
    },
    [path, shown, load]
  );

  const refused = path !== null && failed?.path === path ? failed : null;
  const settled = path !== null && (shown?.path === path || refused !== null);
  return {
    /** The newest answer received, unless the request now asked for was refused (then nothing, rather than someone else's). */
    result: refused && shown?.path !== path ? null : (shown?.result ?? null),
    pending: path !== null && !settled,
    error: refused?.message ?? null,
    busy,
    failure,
    change,
    /** Ask again for the same request (after it failed). */
    retry: () => { if (path) void load(path, false); },
    dismissFailure: () => setFailure(null)
  };
}
