"use client";

import { LoaderCircle, Send, UserPlus } from "lucide-react";
import { useId, useState } from "react";

import { InviteResults } from "@/features/access/invite-results";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { useAccounts } from "@/hooks/use-organizations";
import { usePlatformInvite } from "@/hooks/use-platform-invite";
import { MAX_INVITATIONS, parseAddresses, type InviteResponse } from "@/lib/invitations";
import { organizationName } from "@/lib/organizations";

const ROLES = [{ slug: "member", name: "Member" }, { slug: "admin", name: "Administrator" }];

export type InviteTarget = { tenant_id: string; name: string | null };
type Mode = "invite" | "existing";

/** Add people to one organization that already exists, with a role: invite them by e-mail (people who have no account yet too: an
 *  organization's own administrators can only invite people who already have one), or add an existing account straight in, with
 *  nothing for the person to accept. The organization is the one being looked at: there is no way to add to one that has not been
 *  created. ``onSent`` runs after a request, so the lists of people and invitations can refresh. */
export function InvitePanel({ organization, onSent }: { organization: InviteTarget; onSent?: () => void }) {
  const id = useId();
  const { sending, response, error, invite, dismiss } = usePlatformInvite();
  const { addMembers } = useAccounts();
  const [mode, setMode] = useState<Mode>("invite");
  const [text, setText] = useState("");
  const [role, setRole] = useState("member");
  const [adding, setAdding] = useState(false);
  const [added, setAdded] = useState<{ response: InviteResponse; title: string } | null>(null);
  const [addError, setAddError] = useState<string | null>(null);

  const addresses = parseAddresses(text);
  const problem = addresses.length === 0 ? "Enter at least one e-mail address."
    : addresses.length > MAX_INVITATIONS ? `${mode === "invite" ? "Invite" : "Add"} at most ${MAX_INVITATIONS} people at a time.` : null;
  const busy = sending || adding;

  // What went through is done; any other address stays in the box so it can be fixed and tried again.
  function keepUnfinished(results: Array<{ email: string; status: string }>, done: string[]) {
    const finished = new Set(results.filter((result) => done.includes(result.status)).map((result) => result.email.toLowerCase()));
    setText(addresses.filter((email) => !finished.has(email.toLowerCase())).join(", "));
  }

  async function send() {
    const answer = await invite(organization.tenant_id, addresses, role);
    if (!answer) return;
    keepUnfinished(answer.results, ["sent"]);
    onSent?.();
  }

  async function addExisting() {
    setAdding(true);
    setAddError(null);
    setAdded(null);
    const answer = await addMembers(organization.tenant_id, addresses.map((email) => ({ email, role })));
    setAdding(false);
    if (!answer) { setAddError("The accounts could not be added. Try again shortly."); return; }
    const results = answer.results.map((result) => ({ email: result.email, role: result.role, status: result.status, detail: result.detail, invitation_id: null }));
    setAdded({ response: { results, sent: answer.added }, title: `${answer.added} of ${results.length} ${results.length === 1 ? "person" : "people"} added` });
    keepUnfinished(answer.results, ["added"]);
    onSent?.();
  }

  function switchMode(next: Mode) {
    setMode(next);
    dismiss();
    setAdded(null);
    setAddError(null);
  }

  const shownError = mode === "invite" ? error : addError;
  return (
    <section className="org-card" aria-labelledby={`${id}-title`}>
      <header className="org-card__head"><span className="org-card__icon" aria-hidden="true"><UserPlus size={18} /></span><div><h2 id={`${id}-title`}>Add people</h2><p className="muted">Invite by e-mail, or add someone who already has an account.</p></div></header>
      <div className="org-seg" role="group" aria-label="How to add people">
        <button type="button" aria-pressed={mode === "invite"} onClick={() => switchMode("invite")} disabled={busy}>Invite by email</button>
        <button type="button" aria-pressed={mode === "existing"} onClick={() => switchMode("existing")} disabled={busy}>Add existing account</button>
      </div>
      <form className="limits-form" aria-label={mode === "invite" ? "Invite people to this organization" : "Add existing accounts to this organization"} onSubmit={(event) => { event.preventDefault(); if (problem) return; void (mode === "invite" ? send() : addExisting()); }}>
        <p className="analytics-note">{mode === "invite"
          ? "Anyone new to the platform is invited here. An organization's own administrators can only invite people who already have an account."
          : "They join at once, with nothing to accept, and can choose this organization the next time they sign in. Only people who already have an account can be added."}</p>
        <label className="field" htmlFor={`${id}-emails`}>E-mail addresses
          <textarea id={`${id}-emails`} rows={3} value={text} onChange={(event) => setText(event.target.value)} placeholder="ann@company.com, ben@company.com" disabled={busy} />
        </label>
        <label className="field" htmlFor={`${id}-role`}>Role in the organization
          <select id={`${id}-role`} value={role} onChange={(event) => setRole(event.target.value)} disabled={busy}>{ROLES.map((item) => <option key={item.slug} value={item.slug}>{item.name}</option>)}</select>
        </label>
        {role === "admin" && <p className="inv-warn" role="note">An administrator manages people, workspaces and access in that organization.</p>}
        {problem && text.trim() !== "" && <p className="chat-error" role="alert">{problem}</p>}
        {shownError && <Notice tone="error">{shownError}</Notice>}
        <div className="workflow-form__footer">
          <span>{problem ? "" : `${addresses.length} ${addresses.length === 1 ? "person" : "people"} to ${organizationName(organization)}`}</span>
          {mode === "invite"
            ? <Button type="submit" disabled={busy || problem !== null} icon={sending ? <LoaderCircle className="spin" size={16} /> : <Send size={16} />}>{sending ? "Sending…" : "Send invitations"}</Button>
            : <Button type="submit" disabled={busy || problem !== null} icon={adding ? <LoaderCircle className="spin" size={16} /> : <UserPlus size={16} />}>{adding ? "Adding…" : "Add to organization"}</Button>}
        </div>
      </form>
      {mode === "invite" && response && <InviteResults response={response} onDismiss={dismiss} />}
      {mode === "existing" && added && <InviteResults response={added.response} title={added.title} onDismiss={() => setAdded(null)} />}
    </section>
  );
}
