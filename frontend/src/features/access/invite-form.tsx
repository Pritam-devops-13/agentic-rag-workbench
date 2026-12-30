"use client";

import { LoaderCircle, Plus, Send, X } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { InviteResults } from "@/features/access/invite-results";
import {
  DEFAULT_ROLE, MAX_INVITATIONS, PROBLEM_TEXT, addAddresses, newRow, rowProblems, sendableRows, withoutSent,
  type InviteResponse, type InviteRow
} from "@/lib/invitations";
import type { AccessRole } from "@/lib/types";

type Props = {
  /** The roles the API can give (`assignable`), as the access model lists them. */
  roles: AccessRole[];
  sending: boolean;
  sendError: string | null;
  response: InviteResponse | null;
  onSend: (rows: InviteRow[]) => Promise<InviteResponse | null>;
  onDismissResponse: () => void;
};

/** Invite many people at once, each with their own role. Rows that were sent leave the form; the rest stay for another try. */
export function InviteForm({ roles, sending, sendError, response, onSend, onDismissResponse }: Props) {
  const id = useId();
  const defaultRole = roles.find((role) => role.slug === DEFAULT_ROLE)?.slug ?? roles[0]?.slug ?? DEFAULT_ROLE;
  const [rows, setRows] = useState<InviteRow[]>(() => [newRow(defaultRole)]);
  const [paste, setPaste] = useState("");
  const [pasteRole, setPasteRole] = useState(defaultRole);
  const [pasteNote, setPasteNote] = useState<string | null>(null);

  const problems = rowProblems(rows);
  const ready = sendableRows(rows).length;
  const full = rows.length >= MAX_INVITATIONS;
  const update = (rowId: string, change: Partial<InviteRow>) => setRows((current) => current.map((row) => (row.id === rowId ? { ...row, ...change } : row)));
  const remove = (rowId: string) => setRows((current) => (current.length === 1 ? [newRow(defaultRole)] : current.filter((row) => row.id !== rowId)));

  function addPasted() {
    const outcome = addAddresses(rows, paste, pasteRole);
    setRows(outcome.rows);
    const parts = [`Added ${outcome.added} ${outcome.added === 1 ? "address" : "addresses"}.`];
    if (outcome.alreadyThere) parts.push(`${outcome.alreadyThere} ${outcome.alreadyThere === 1 ? "was" : "were"} already in the list.`);
    if (outcome.overflow) parts.push(`${outcome.overflow} did not fit: at most ${MAX_INVITATIONS} at a time.`);
    setPasteNote(parts.join(" "));
    setPaste("");
  }

  async function send() {
    const answer = await onSend(rows);
    if (answer) setRows((current) => withoutSent(current, answer.results));
  }

  const roleSelect = (value: string, label: string, onChange: (role: string) => void) => (
    <select aria-label={label} value={value} onChange={(event) => onChange(event.target.value)}>
      {roles.map((role) => <option key={role.slug} value={role.slug}>{role.name}</option>)}
    </select>
  );

  return (
    <section className="inv-form" aria-label="Invite people">
      <h2>Invite people</h2>
      <p className="muted">Each person gets an email with a link to join. Choose a role for each address.</p>
      {!roles.length && <Notice tone="error">The roles could not be loaded, so invitations cannot be sent yet.</Notice>}

      <div className="ao-scroll">
        <table className="ao-table inv-rows">
          <caption className="sr-only">People to invite</caption>
          <thead><tr><th scope="col">Email</th><th scope="col">Role</th><th scope="col"><span className="sr-only">Remove</span></th></tr></thead>
          <tbody>
            {rows.map((row, n) => {
              const problem = row.touched ? problems[row.id] : undefined;
              return (
                <tr key={row.id}>
                  <td>
                    <input type="email" inputMode="email" autoComplete="off" aria-label={`Email address ${n + 1}`} placeholder="name@company.com" value={row.email}
                      aria-invalid={problem ? true : undefined} aria-describedby={problem ? `${id}-${row.id}` : undefined}
                      onChange={(event) => update(row.id, { email: event.target.value })} onBlur={() => update(row.id, { touched: true })} />
                    {problem && <small id={`${id}-${row.id}`} className="field-error">{PROBLEM_TEXT[problem]}</small>}
                  </td>
                  <td>{roleSelect(row.role, `Role for address ${n + 1}`, (role) => update(row.id, { role }))}</td>
                  <td><button type="button" className="icon-button" aria-label={`Remove address ${n + 1}`} onClick={() => remove(row.id)}><X size={16} aria-hidden="true" /></button></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="inv-actions">
        <Button variant="secondary" onClick={() => setRows((current) => [...current, newRow(defaultRole)])} disabled={full} icon={<Plus size={16} />}>Add another</Button>
        <span className="muted">{rows.length} of {MAX_INVITATIONS} rows</span>
      </div>

      <div className="inv-paste">
        <div className="field">
          <label htmlFor={`${id}-paste`}>Paste several addresses</label>
          <textarea id={`${id}-paste`} rows={3} placeholder="ann@company.com, ben@company.com" value={paste} onChange={(event) => setPaste(event.target.value)} />
        </div>
        <div className="inv-paste__go">
          <div className="field"><label htmlFor={`${id}-paste-role`}>Role for the pasted addresses</label>
            <select id={`${id}-paste-role`} value={pasteRole} onChange={(event) => setPasteRole(event.target.value)}>{roles.map((role) => <option key={role.slug} value={role.slug}>{role.name}</option>)}</select>
          </div>
          <Button variant="secondary" onClick={addPasted} disabled={!paste.trim() || !roles.length}>Add to list</Button>
        </div>
        {pasteNote && <p className="muted" role="status">{pasteNote}</p>}
      </div>

      <p className="muted">You can invite people who already have an account. Someone who is new to the platform is invited by the platform supervisor: ask them, and they will arrive with the role you need.</p>
      {rows.some((row) => row.role === "admin") && <p className="inv-warn" role="note">Administrators can manage people, workspaces and access.</p>}
      {sendError && <Notice tone="error">{sendError}</Notice>}
      <div className="inv-actions">
        <Button onClick={() => void send()} disabled={!ready || sending || !roles.length} icon={sending ? <LoaderCircle className="spin" size={16} /> : <Send size={16} />}>{sending ? "Sending…" : "Send invitations"}</Button>
        {ready > 0 && <span className="muted">{ready} {ready === 1 ? "invitation" : "invitations"} ready</span>}
      </div>
      {response && <InviteResults response={response} onDismiss={onDismissResponse} />}
    </section>
  );
}
