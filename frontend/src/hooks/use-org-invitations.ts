"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { AccessNotice } from "@/hooks/use-org-access";
import { apiRequest } from "@/lib/api";
import { buildRequest, type InviteResponse, type InviteRow, type Invitation } from "@/lib/invitations";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** The open invitations, and what an administrator can do: invite several people at once, resend, revoke.
 *
 *  After each action the list is read again QUIETLY: the rows stay on screen and nothing shows a loading state. `loading`
 *  is only the very first read. */
export function useOrgInvitations() {
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<AccessNotice | null>(null);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [response, setResponse] = useState<InviteResponse | null>(null);
  // Only the newest read is applied.
  const newest = useRef(0);

  const load = useCallback(async () => {
    const ticket = ++newest.current;
    try {
      const found = await apiRequest<Invitation[]>("/org/invitations");
      if (ticket !== newest.current) return;
      setInvitations(Array.isArray(found) ? found : []);
      setError(null);
    } catch (caught) {
      if (ticket !== newest.current) return;
      setError(messageOf(caught, "The open invitations could not be loaded."));
    } finally {
      if (ticket === newest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  /** Send what is valid in the rows. Returns the answer, or null when nothing was sent (the reason is in `sendError`). */
  const send = useCallback(
    async (rows: InviteRow[]): Promise<InviteResponse | null> => {
      setSending(true);
      setSendError(null);
      setResponse(null);
      try {
        const answer = await apiRequest<InviteResponse>("/org/invitations", { method: "POST", body: JSON.stringify(buildRequest(rows)) });
        setResponse(answer);
        if (answer.sent > 0) await load();
        return answer;
      } catch (caught) {
        setSendError(messageOf(caught, "The invitations could not be sent."));
        return null;
      } finally {
        setSending(false);
      }
    },
    [load]
  );

  const resend = useCallback(
    async (invitation: Invitation) => {
      setBusy(invitation.id);
      setNotice(null);
      try {
        await apiRequest<Invitation>(`/org/invitations/${encodeURIComponent(invitation.id)}/resend`, { method: "POST" });
        setNotice({ tone: "success", text: `The invitation to ${invitation.email} was sent again.` });
      } catch (caught) {
        setNotice({ tone: "error", text: messageOf(caught, "The invitation could not be resent.") });
      }
      await load(); // either way: an invitation that no longer exists should disappear
      setBusy(null);
    },
    [load]
  );

  const revoke = useCallback(
    async (invitation: Invitation) => {
      setBusy(invitation.id);
      setNotice(null);
      try {
        await apiRequest<void>(`/org/invitations/${encodeURIComponent(invitation.id)}`, { method: "DELETE" });
        setNotice({ tone: "success", text: `The invitation to ${invitation.email} was revoked.` });
      } catch (caught) {
        setNotice({ tone: "error", text: messageOf(caught, "The invitation could not be revoked.") });
      }
      await load();
      setBusy(null);
    },
    [load]
  );

  return { invitations, loading, error, busy, notice, sending, sendError, response, refresh: load, send, resend, revoke, dismissNotice: () => setNotice(null), dismissResponse: () => setResponse(null) };
}
