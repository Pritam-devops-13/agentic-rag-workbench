"use client";

import { LoaderCircle, UserMinus } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { AccessRole, OrgMember } from "@/lib/types";

/** The roles that may be given as an organization role: the server decides (`assignable`), the screen only lists them. */
export const assignableRoles = (roles: AccessRole[]) => roles.filter((role) => role.resource_type === "organization" && role.assignable);

const SELF_HINT = "You cannot change your own access. Ask another administrator.";

export function RoleSelect({ person, roles, isSelf, busy, onChange }: { person: OrgMember; roles: AccessRole[]; isSelf: boolean; busy: boolean; onChange: (role: string) => void }) {
  const options = assignableRoles(roles);
  // Without the model there is nothing to choose from: show the role as text rather than a select that cannot work.
  if (!options.length) return <span>{person.role ?? "No role"}</span>;
  const known = options.some((role) => role.slug === person.role);
  return (
    <>
      <label className="sr-only" htmlFor={`role-${person.user_id}`}>Role of {person.name}</label>
      <select
        id={`role-${person.user_id}`}
        value={person.role ?? ""}
        disabled={isSelf || busy}
        title={isSelf ? SELF_HINT : undefined}
        onChange={(event) => onChange(event.target.value)}
      >
        {!known && <option value={person.role ?? ""} disabled>{person.role ? `${person.role} (not assignable)` : "No role"}</option>}
        {options.map((role) => <option key={role.slug} value={role.slug}>{role.name}</option>)}
      </select>
    </>
  );
}

/** Remove with a second step, because it cannot be undone from here. */
export function RemoveControl({ person, isSelf, busy, onRemove }: { person: OrgMember; isSelf: boolean; busy: boolean; onRemove: () => void }) {
  const [confirming, setConfirming] = useState(false);
  if (confirming) {
    return (
      <span className="remove-confirm" role="group" aria-label={`Confirm removing ${person.name}`}>
        <Button variant="danger" onClick={() => { setConfirming(false); onRemove(); }} disabled={busy}>Remove {person.name}</Button>
        <Button variant="ghost" onClick={() => setConfirming(false)}>Cancel</Button>
      </span>
    );
  }
  return (
    <Button
      variant="ghost"
      onClick={() => setConfirming(true)}
      disabled={isSelf || busy}
      title={isSelf ? SELF_HINT : undefined}
      icon={busy ? <LoaderCircle className="spin" size={15} /> : <UserMinus size={15} />}
      aria-label={`Remove ${person.name}`}
    >
      Remove
    </Button>
  );
}
