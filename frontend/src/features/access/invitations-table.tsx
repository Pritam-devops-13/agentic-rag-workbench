"use client";

import { LoaderCircle, RotateCw, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { formatDate } from "@/lib/format";
import type { Invitation } from "@/lib/invitations";
import type { AccessRole } from "@/lib/types";

type Props = { invitations: Invitation[]; roles: AccessRole[]; busyId: string | null; onResend: (invitation: Invitation) => void; onRevoke: (invitation: Invitation) => void };

/** The invitations that have not been accepted: when they were sent and run out, and the two things to do with one. */
export function InvitationsTable({ invitations, roles, busyId, onResend, onRevoke }: Props) {
  if (!invitations.length) return <p className="muted">No open invitations.</p>;
  const roleName = (slug: string) => roles.find((role) => role.slug === slug)?.name ?? slug;
  return (
    <div className="ao-scroll">
      <table className="ao-table">
        <caption className="sr-only">Open invitations</caption>
        <thead><tr><th scope="col">Email</th><th scope="col">Role</th><th scope="col">Status</th><th scope="col">Expires</th><th scope="col">Sent</th><th scope="col"><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>
          {invitations.map((invitation) => (
            <tr key={invitation.id}>
              <th scope="row">{invitation.email}</th>
              <td>{invitation.role ? roleName(invitation.role) : <span className="muted" title="Sent from the WorkOS dashboard">Unknown</span>}</td>
              <td><span className="inv-status" data-status={invitation.state}>{invitation.state === "expired" ? "Expired" : "Pending"}</span></td>
              <td>{formatDate(invitation.expires_at)}</td>
              <td>{formatDate(invitation.created_at)}</td>
              <td className="inv-row-actions"><RowActions invitation={invitation} busy={busyId === invitation.id} onResend={onResend} onRevoke={onRevoke} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RowActions({ invitation, busy, onResend, onRevoke }: { invitation: Invitation; busy: boolean; onResend: Props["onResend"]; onRevoke: Props["onRevoke"] }) {
  const [confirming, setConfirming] = useState(false);
  if (confirming) {
    return (
      <span className="remove-confirm" role="group" aria-label={`Confirm revoking the invitation to ${invitation.email}`}>
        <Button variant="danger" onClick={() => { setConfirming(false); onRevoke(invitation); }} disabled={busy}>Revoke invitation</Button>
        <Button variant="ghost" onClick={() => setConfirming(false)}>Cancel</Button>
      </span>
    );
  }
  return (
    <span className="remove-confirm">
      <Button variant="ghost" onClick={() => onResend(invitation)} disabled={busy} icon={busy ? <LoaderCircle className="spin" size={15} /> : <RotateCw size={15} />} aria-label={`Resend invitation to ${invitation.email}`}>Resend</Button>
      <Button variant="ghost" onClick={() => setConfirming(true)} disabled={busy} icon={<Trash2 size={15} />} aria-label={`Revoke invitation to ${invitation.email}`}>Revoke</Button>
    </span>
  );
}
