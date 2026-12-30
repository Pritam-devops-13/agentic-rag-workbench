"use client";

import { Building2, LoaderCircle, Plus, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState, type FormEvent } from "react";

import { InviteResults } from "@/features/access/invite-results";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { useAccounts, useCreateOrganization } from "@/hooks/use-organizations";
import { usePlatformInvite } from "@/hooks/use-platform-invite";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { isValidEmail, MAX_INVITATIONS, normalizeEmail, parseAddresses, type InviteResponse, type InviteResult } from "@/lib/invitations";
import { domainProblem, initialsOf, MAX_DOMAINS, nameProblem, NAME_MAX, normalizeDomain, roleLabel, type OrganizationItem, type PersonToAdd } from "@/lib/organizations";

const ROLES = ["member", "admin"];
type Mode = "invite" | "existing";

/** Create an organization (platform supervisor only): its name, optional e-mail domains, and the first people. People are either
 *  invited by e-mail (they may have no account yet and accept by e-mail) or an existing WorkOS account added straight in. The
 *  organization is created first, then the accounts are added and the invitations sent to it. Models and limits are not chosen
 *  here: a new organization gets the platform defaults and no limits, and the supervisor sets them on its page, where every
 *  change is recorded. */
export default function OrganizationCreatePage() {
  const user = useWorkspaceUser();
  if (user.platform == null) {
    return <div className="empty-state empty-state--small" role="alert"><h3>Only the platform supervisor can create organizations</h3><p>An organization&apos;s own administrators manage its people under Members.</p></div>;
  }
  return <Form />;
}

const successful = (status: string) => status === "sent" || status === "added";

function Form() {
  const id = useId();
  const router = useRouter();
  const { creating, create } = useCreateOrganization();
  const { lookup, addMembers } = useAccounts();
  const invites = usePlatformInvite();

  const [name, setName] = useState("");
  const [domains, setDomains] = useState<string[]>([]);
  const [domainText, setDomainText] = useState("");
  const [domainIssue, setDomainIssue] = useState<string | null>(null);
  const [people, setPeople] = useState<PersonToAdd[]>([]);
  const [mode, setMode] = useState<Mode>("invite");
  const [emailText, setEmailText] = useState("");
  const [emailRole, setEmailRole] = useState("member");
  const [emailIssue, setEmailIssue] = useState<string | null>(null);
  const [looking, setLooking] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  // Set once the organization exists, so a second press can never create another one.
  const [created, setCreated] = useState<OrganizationItem | null>(null);
  const [outcome, setOutcome] = useState<{ response: InviteResponse; title: string; error: string | null } | null>(null);

  const nameIssue = name.trim() === "" ? null : nameProblem(name);
  const busy = creating || working || invites.sending || looking;
  const admins = people.filter((person) => person.role === "admin").length;
  const toInvite = people.filter((person) => person.kind === "invite").length;
  const toAdd = people.length - toInvite;

  function addDomain() {
    const clean = normalizeDomain(domainText);
    if (clean === "") return;
    const problem = domainProblem(clean) ?? (domains.includes(clean) ? "That domain is already in the list." : domains.length >= MAX_DOMAINS ? `At most ${MAX_DOMAINS} domains.` : null);
    setDomainIssue(problem);
    if (problem) return;
    setDomains([...domains, clean]);
    setDomainText("");
  }

  function switchMode(next: Mode) {
    setMode(next);
    setEmailIssue(null);
  }

  async function addPeople() {
    const wanted = parseAddresses(emailText);
    if (wanted.length === 0) return;
    const have = new Set(people.map((person) => person.email));
    const bad = wanted.filter((email) => !isValidEmail(email));
    const fresh = wanted.filter((email) => isValidEmail(email) && !have.has(normalizeEmail(email)));
    if (people.length + fresh.length > MAX_INVITATIONS) { setEmailIssue(`Add at most ${MAX_INVITATIONS} people at a time.`); return; }

    const added: PersonToAdd[] = [];
    const missing: string[] = [];
    if (mode === "invite") {
      added.push(...fresh.map((email) => ({ email: normalizeEmail(email), role: emailRole, kind: "invite" as const })));
    } else {
      // An existing account is looked up now, so a typo or a person with no account is found before anything is created.
      setLooking(true);
      let refused: string | null = null;
      for (const email of fresh) {
        const found = await lookup(email);
        if (found.ok) added.push({ email: normalizeEmail(found.account.email), name: found.account.name, role: emailRole, kind: "existing" });
        else { missing.push(email); refused = found.message; }
      }
      setLooking(false);
      if (missing.length > 0 && refused) setEmailIssue(missing.length === 1 ? `${missing[0]}: ${refused}` : `No account for ${missing.join(", ")}. Invite them by email instead.`);
    }
    setPeople((current) => [...current, ...added]);
    const left = [...bad, ...missing];
    setEmailText(left.join(", "));
    if (bad.length > 0) setEmailIssue((previous) => `Not a valid address: ${bad.join(", ")}${previous ? ` · ${previous}` : ""}`);
    else if (missing.length === 0) setEmailIssue(null);
  }

  const openIt = (organization: OrganizationItem) => router.push(`/app/organizations?org=${encodeURIComponent(organization.tenant_id)}&created=1`);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || created || name.trim() === "" || nameIssue) return;
    setFailure(null);
    const made = await create(name, domains);
    if (!made.ok || !made.created) { setFailure(made.ok ? "The organization could not be created." : made.message); return; }
    const organization = made.created;
    setCreated(organization);
    if (people.length === 0) { openIt(organization); return; }

    setWorking(true);
    const results: InviteResult[] = [];
    const errors: string[] = [];
    const existing = people.filter((person) => person.kind === "existing");
    const invited = people.filter((person) => person.kind === "invite");
    if (existing.length > 0) {
      const answer = await addMembers(organization.tenant_id, existing.map(({ email, role }) => ({ email, role })));
      if (answer) results.push(...answer.results.map((result) => ({ email: result.email, role: result.role, status: result.status, detail: result.detail, invitation_id: null })));
      else errors.push("The existing accounts could not be added.");
    }
    if (invited.length > 0) {
      const answer = await invites.inviteEach(organization.tenant_id, invited.map(({ email, role }) => ({ email, role })));
      if (answer) results.push(...answer.results);
      else errors.push("The invitations could not be sent.");
    }
    setWorking(false);
    const done = results.filter((result) => successful(result.status)).length;
    if (errors.length === 0 && results.every((result) => successful(result.status))) { openIt(organization); return; }
    setOutcome({ response: { results, sent: done }, title: `${done} of ${people.length} ${people.length === 1 ? "person" : "people"} added or invited`, error: errors.join(" ") || null });
  }

  if (created && outcome) {
    return (
      <div className="page-stack analytics-page org-page org-create">
        <header className="page-heading"><div><h1>{created.name ?? "Organization"} was created</h1><p>The organization exists. Not everyone was added or invited: see below.</p></div></header>
        {outcome.error && <Notice tone="error">{outcome.error}</Notice>}
        {invites.error && <Notice tone="error">{invites.error}</Notice>}
        {outcome.response.results.length > 0 && <InviteResults response={outcome.response} title={outcome.title} onDismiss={() => setOutcome({ ...outcome, response: { results: [], sent: 0 } })} />}
        <p className="analytics-note">Nothing is lost: the organization is there, and anyone who was not added can be invited from its page.</p>
        <div><Button onClick={() => openIt(created)}>Open {created.name ?? "organization"}</Button></div>
      </div>
    );
  }

  const ready = name.trim() !== "" && !nameIssue;
  return (
    <div className="page-stack analytics-page org-page org-create">
      <nav aria-label="Breadcrumb" className="org-crumbs"><Link href="/app/organizations">Organizations</Link><span aria-hidden="true"> / </span><span>New</span></nav>
      <header className="page-heading"><div><h1>Create organization</h1><p>Name the organization, then invite its first people. You can change both later.</p></div></header>

      <form className="org-create__grid" aria-label="Create organization" onSubmit={(event) => void submit(event)}>
        <div className="org-create__main">
          <section className="org-card" aria-labelledby={`${id}-details`}>
            <div><h2 id={`${id}-details`}>Details</h2><p className="muted">Shown across the dashboard and in invitation e-mails.</p></div>
            <div className="field">
              <label htmlFor={`${id}-name`}>Name</label>
              <input id={`${id}-name`} value={name} maxLength={NAME_MAX + 20} onChange={(event) => setName(event.target.value)} placeholder="Acme Ltd" disabled={busy} />
              {nameIssue && <p className="chat-error" role="alert">{nameIssue}</p>}
            </div>

            <div className="field">
              <label htmlFor={`${id}-domain`}>Domains</label>
              <div className="org-add">
                <input id={`${id}-domain`} value={domainText} onChange={(event) => { setDomainText(event.target.value); setDomainIssue(null); }} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); addDomain(); } }} placeholder="acme.com" autoComplete="off" spellCheck={false} disabled={busy} aria-describedby={`${id}-domain-hint`} />
                <Button type="button" variant="secondary" onClick={addDomain} disabled={busy || domainText.trim() === ""}>Add domain</Button>
              </div>
              <small id={`${id}-domain-hint`} className="muted">E-mail domains that belong to this organization. They are added as pending and grant nothing until you verify them in the WorkOS portal.</small>
              {domainIssue && <p className="chat-error" role="alert">{domainIssue}</p>}
              {domains.length > 0 && (
                <ul className="ao-chips" aria-label="Added domains">
                  {domains.map((domain) => <li key={domain} className="ao-chip">{domain}<button type="button" aria-label={`Remove ${domain}`} disabled={busy} onClick={() => setDomains(domains.filter((item) => item !== domain))}><X size={14} aria-hidden="true" /></button></li>)}
                </ul>
              )}
            </div>
          </section>

          <section className="org-card" aria-labelledby={`${id}-people`}>
            <div><h2 id={`${id}-people`}>People</h2><p className="muted">Invited people get an e-mail once the organization is created. Existing accounts are added right away.</p></div>
            <div className="org-seg" role="group" aria-label="How to add people">
              <button type="button" aria-pressed={mode === "invite"} onClick={() => switchMode("invite")} disabled={busy}>Invite by email</button>
              <button type="button" aria-pressed={mode === "existing"} onClick={() => switchMode("existing")} disabled={busy}>Add existing account</button>
            </div>
            <div className="field">
              <label htmlFor={`${id}-email`}>{mode === "invite" ? "Email address" : "Email of the existing account"}</label>
              <div className="org-add">
                <input id={`${id}-email`} value={emailText} onChange={(event) => { setEmailText(event.target.value); setEmailIssue(null); }} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); void addPeople(); } }} placeholder="name@company.com" autoComplete="off" disabled={busy} />
                <select aria-label="Role for the person being added" value={emailRole} onChange={(event) => setEmailRole(event.target.value)} disabled={busy}>{ROLES.map((role) => <option key={role} value={role}>{roleLabel(role)}</option>)}</select>
                <Button type="button" variant="secondary" onClick={() => void addPeople()} disabled={busy || emailText.trim() === ""}>{looking ? "Looking up…" : "Add"}</Button>
              </div>
              {mode === "existing" && <small className="muted">The account is looked up now. It joins as soon as the organization is created, with nothing to accept.</small>}
              {emailIssue && <p className="chat-error" role="alert">{emailIssue}</p>}
            </div>
            {people.length > 0 && (
              <ul className="org-people" aria-label="People to add">
                {people.map((person) => (
                  <li key={person.email}>
                    <span className="org-avatar" aria-hidden="true">{initialsOf(person.name ?? person.email)}</span>
                    <span className="org-people__who"><span className="org-people__email">{person.email}</span><small className="muted">{person.kind === "existing" ? `Existing account${person.name && person.name !== person.email ? ` · ${person.name}` : ""}` : "Invitation by e-mail"}</small></span>
                    <select aria-label={`Role of ${person.email}`} value={person.role} onChange={(event) => setPeople(people.map((item) => item.email === person.email ? { ...item, role: event.target.value } : item))} disabled={busy}>{ROLES.map((role) => <option key={role} value={role}>{roleLabel(role)}</option>)}</select>
                    <button type="button" className="icon-button" aria-label={`Remove ${person.email}`} disabled={busy} onClick={() => setPeople(people.filter((item) => item.email !== person.email))}><X size={18} aria-hidden="true" /></button>
                  </li>
                ))}
              </ul>
            )}
            {people.length === 0
              ? <p className="analytics-note">No one is added yet. Until someone is, nobody can sign in to this organization: add its first administrator from its page afterwards.</p>
              : admins === 0 && <p className="inv-warn" role="note">No one is added as an administrator. Nobody will be able to manage the organization until you add one.</p>}
          </section>
        </div>

        <aside className="org-card org-summary" aria-label="Summary">
          <div className="org-summary__head">
            <span className="org-summary__icon" aria-hidden="true"><Building2 size={22} /></span>
            <div><strong>{name.trim() === "" ? "New organization" : name.trim().replace(/\s+/g, " ")}</strong><small>New organization</small></div>
          </div>
          <dl>
            <div><dt>Domains</dt><dd>{domains.length === 0 ? "None" : domains.join(", ")}</dd></div>
            <div><dt>People</dt><dd>{people.length === 0 ? "None yet" : [toInvite > 0 ? `${toInvite} to invite` : null, toAdd > 0 ? `${toAdd} to add` : null].filter(Boolean).join(" · ")}</dd></div>
            <div><dt>Models</dt><dd>Platform defaults</dd></div>
            <div><dt>Limits</dt><dd>None</dd></div>
          </dl>
          {failure && <Notice tone="error">{failure}</Notice>}
          <Button type="submit" disabled={busy || !ready} icon={busy ? <LoaderCircle className="spin" size={16} /> : <Plus size={16} />}>{creating ? "Creating…" : working || invites.sending ? "Adding people…" : "Create organization"}</Button>
          <Link href="/app/organizations" className="org-summary__cancel" aria-disabled={busy}>Cancel</Link>
          <p className="muted org-summary__note">Models and limits are set on the organization&apos;s page once it exists. Every change is recorded with your id.</p>
        </aside>
      </form>
    </div>
  );
}
