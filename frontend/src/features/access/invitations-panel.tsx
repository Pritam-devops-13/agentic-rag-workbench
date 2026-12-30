"use client";

import { InvitationsTable } from "@/features/access/invitations-table";
import { InviteForm } from "@/features/access/invite-form";
import { assignableRoles } from "@/features/access/person-controls";
import { Notice } from "@/components/ui/notice";
import type { useOrgInvitations } from "@/hooks/use-org-invitations";
import type { AccessRole } from "@/lib/types";

type Props = { invites: ReturnType<typeof useOrgInvitations>; roles: AccessRole[] };

/** Invite people (many at once, each with a role) and the invitations still waiting. */
export function InvitationsPanel({ invites, roles }: Props) {
  const assignable = assignableRoles(roles);
  return (
    <div className="inv-panel">
      <InviteForm roles={assignable} sending={invites.sending} sendError={invites.sendError} response={invites.response} onSend={invites.send} onDismissResponse={invites.dismissResponse} />
      <section aria-label="Open invitations" className="inv-open">
        <h2>Open invitations</h2>
        {invites.notice && <Notice tone={invites.notice.tone} onDismiss={invites.dismissNotice}>{invites.notice.text}</Notice>}
        {invites.error && <Notice tone="error">{invites.error}</Notice>}
        {invites.loading && !invites.invitations.length ? <p className="muted">Loading invitations…</p> : invites.error && !invites.invitations.length ? null : (
          <InvitationsTable invitations={invites.invitations} roles={assignable} busyId={invites.busy} onResend={(invitation) => void invites.resend(invitation)} onRevoke={(invitation) => void invites.revoke(invitation)} />
        )}
      </section>
    </div>
  );
}
