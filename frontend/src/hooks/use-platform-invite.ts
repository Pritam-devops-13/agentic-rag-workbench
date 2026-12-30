"use client";

import { useCallback, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { InviteResponse } from "@/lib/invitations";

/** The platform supervisor invites people to an organization they choose, including people who have no account yet. The organization
 *  goes in the path; one role applies to every address in a request. */
export function usePlatformInvite() {
  const [sending, setSending] = useState(false);
  const [response, setResponse] = useState<InviteResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  /** The server's answer, or null when the whole request failed (the reason is in ``error``). Each person has a role of their own. */
  const inviteEach = useCallback(async (tenantId: string, invitations: Array<{ email: string; role: string }>): Promise<InviteResponse | null> => {
    setSending(true);
    setError(null);
    setResponse(null);
    try {
      const answer = await apiRequest<InviteResponse>(`/platform/organizations/${encodeURIComponent(tenantId)}/invitations`, { method: "POST", body: JSON.stringify({ invitations }) });
      setResponse(answer);
      return answer;
    } catch (caught) {
      setError(caught instanceof Error && caught.message ? caught.message : "The invitations could not be sent.");
      return null;
    } finally {
      setSending(false);
    }
  }, []);

  /** The same, with one role for every address. */
  const invite = useCallback((tenantId: string, emails: string[], role: string) => inviteEach(tenantId, emails.map((email) => ({ email, role }))), [inviteEach]);

  const dismiss = useCallback(() => setResponse(null), []);
  return { sending, response, error, invite, inviteEach, dismiss };
}
