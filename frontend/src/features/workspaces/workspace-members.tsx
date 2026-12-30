"use client";

import { UsersRound } from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useState, type FormEvent } from "react";

import { StagedRoleSelect } from "@/features/access/role-select";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { Workspace } from "@/lib/channels";
import type { OrgMember } from "@/lib/types";
import { addCandidates, initialsOf, MEMBER_ROLES, memberName, type WorkspaceMember } from "@/lib/workspaces-admin";

import type { useWorkspacesAdmin } from "@/hooks/use-workspaces-admin";

type Admin = ReturnType<typeof useWorkspacesAdmin>;

const message = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);

/** Who holds a role of their own in a workspace, and the three things an administrator does with it: add a person, change a role
 *  (staged, saved with Save) and remove one (after a confirmation). A role someone has only through a group is shown nowhere here. */
export function MembersSection({ workspace, admin, onCount }: { workspace: Workspace; admin: Admin; onCount?: (count: number) => void }) {
  const [people, setPeople] = useState<WorkspaceMember[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const { members } = admin;

  async function reload() {
    try { const found = await members(workspace.id); const list = Array.isArray(found) ? found : []; setPeople(list); onCount?.(list.length); setFailed(null); }
    catch (caught) { setFailed(message(caught, "Members could not be loaded.")); }
  }

  useEffect(() => {
    let cancelled = false;
    members(workspace.id).then(
      (found) => { if (!cancelled) { const list = Array.isArray(found) ? found : []; setPeople(list); onCount?.(list.length); } },
      (caught: unknown) => { if (!cancelled) setFailed(message(caught, "Members could not be loaded.")); }
    );
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [members, workspace.id]);

  async function changeRole(person: WorkspaceMember, role: string | null): Promise<boolean> {
    if (role === null) return false;
    setProblem(null);
    const result = await admin.setMemberRole(workspace.id, person.user_id, role);
    if (!result.ok) { setProblem(`Could not change ${memberName(person)}. ${result.message}`); return false; }
    await reload();
    return true;
  }

  async function remove(person: WorkspaceMember) {
    setProblem(null);
    const result = await admin.removeMember(workspace.id, person.user_id);
    if (!result.ok) { setProblem(`Could not remove ${memberName(person)}. ${result.message}`); return; }
    setRemoving(null);
    await reload();
  }

  return (
    <section className="wsa-section" id="wsa-section-members" aria-label="Members">
      <div className="wsa-section__head">
        <h2>Members</h2>
        {!adding && !(people && people.length === 0 && !failed) && <Button type="button" onClick={() => { setAdding(true); setRemoving(null); setProblem(null); }}>Add person</Button>}
      </div>
      <p className="muted">People with their own role in this workspace. A role given through a group is not listed here.</p>
      {adding && <AddPerson workspace={workspace} admin={admin} current={people ?? []} onDone={async () => { setAdding(false); await reload(); }} onCancel={() => setAdding(false)} />}
      {problem && <p className="wsa-error" role="alert">{problem}</p>}
      {failed ? <p className="wsa-error" role="alert">{failed}</p> : people === null ? (
        <div role="status" aria-label="Loading members"><Skeleton /><Skeleton className="skeleton--short" /></div>
      ) : people.length === 0 ? (
        !adding && (
          <div className="wsa-empty">
            <span className="wsa-empty__tile" aria-hidden="true"><UsersRound size={22} /></span>
            <p className="muted">No direct members yet. Add the first person.</p>
            <Button type="button" onClick={() => { setAdding(true); setRemoving(null); setProblem(null); }}>Add person</Button>
          </div>
        )
      ) : (
        <ul className="wsa-people">
          {people.map((person) => {
            const name = memberName(person);
            const busy = admin.busy === `${workspace.id}:${person.user_id}`;
            return (
              <li key={person.user_id}>
                <span className="wsa-person"><span className="wsa-avatar" aria-hidden="true">{initialsOf(name)}</span><span className="wsa-person__text"><strong>{name}</strong>{person.email && person.name ? <small>{person.email}</small> : null}</span></span>
                {removing === person.user_id ? (
                  <span className="wsa-inline" role="group" aria-label={`Remove ${name}`}>
                    <span>Remove <strong>{name}</strong> from this workspace? They lose the access it gives them, unless they also get it through a group.</span>
                    <Button variant="danger" type="button" disabled={busy} onClick={() => void remove(person)}>Remove person</Button>
                    <Button variant="ghost" type="button" onClick={() => setRemoving(null)}>Cancel</Button>
                  </span>
                ) : (
                  <span className="wsa-member__actions">
                    <StagedRoleSelect label={`Role of ${name} in ${workspace.name}`} options={MEMBER_ROLES} value={person.role} busy={busy} onSave={(role) => changeRole(person, role)} />
                    <Button variant="ghost" type="button" disabled={busy} aria-label={`Remove ${name}`} onClick={() => { setRemoving(person.user_id); setProblem(null); }}>Remove</Button>
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <p className="muted">Roles through groups, and roles across workspaces, are in <Link href="/app/access">Members</Link> and <Link href="/app/access-overview">Access overview</Link>.</p>
    </section>
  );
}

function AddPerson({ workspace, admin, current, onDone, onCancel }: { workspace: Workspace; admin: Admin; current: WorkspaceMember[]; onDone: () => Promise<void>; onCancel: () => void }) {
  const id = useId();
  const [everyone, setEveryone] = useState<OrgMember[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [chosen, setChosen] = useState<string | null>(null);
  const [role, setRole] = useState("member");
  const [problem, setProblem] = useState<string | null>(null);
  const { organizationPeople } = admin;

  useEffect(() => {
    let cancelled = false;
    organizationPeople().then(
      (found) => { if (!cancelled) setEveryone(Array.isArray(found) ? found : []); },
      (caught: unknown) => { if (!cancelled) setLoadError(message(caught, "People could not be loaded.")); }
    );
    return () => { cancelled = true; };
  }, [organizationPeople]);

  const candidates = everyone ? addCandidates(everyone, current, search) : [];
  const busy = admin.busy === `${workspace.id}:${chosen}`;

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!chosen) { setProblem("Choose a person to add."); return; }
    setProblem(null);
    const result = await admin.setMemberRole(workspace.id, chosen, role);
    if (!result.ok) { setProblem(result.message); return; }
    await onDone();
  }

  return (
    <form className="wsa-add" aria-label={`Add a person to ${workspace.name}`} onSubmit={(event) => void save(event)} noValidate>
      <label className="field" htmlFor={`${id}-search`}>
        <span>Find a person</span>
        <input id={`${id}-search`} type="search" value={search} autoComplete="off" placeholder="Search by name or e-mail" onChange={(event) => setSearch(event.target.value)} />
      </label>
      {loadError ? <p className="wsa-error" role="alert">{loadError}</p> : everyone === null ? (
        <div role="status" aria-label="Loading people"><Skeleton /><Skeleton className="skeleton--short" /></div>
      ) : candidates.length === 0 ? (
        <p className="muted">{search.trim() ? "No one matches." : "Everyone in the organization already has a role here."}</p>
      ) : (
        <fieldset className="wsa-add__list">
          <legend className="sr-only">People who can be added</legend>
          {candidates.slice(0, 50).map((person) => (
            <label key={person.user_id} className={`wsa-add__person ${chosen === person.user_id ? "is-chosen" : ""}`}>
              <input type="radio" name={`${id}-person`} value={person.user_id} checked={chosen === person.user_id} onChange={() => { setChosen(person.user_id); setProblem(null); }} />
              <span><strong>{person.name || person.email || person.user_id}</strong>{person.name && person.email ? <small>{person.email}</small> : null}</span>
            </label>
          ))}
          {candidates.length > 50 && <small className="muted">Showing 50 of {candidates.length}. Search to narrow.</small>}
        </fieldset>
      )}
      <label className="field" htmlFor={`${id}-role`}>
        <span>Role</span>
        <select id={`${id}-role`} value={role} onChange={(event) => setRole(event.target.value)}>
          {MEMBER_ROLES.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
        </select>
      </label>
      <ul className="wsa-add__help">
        {MEMBER_ROLES.map((item) => <li key={item.key}><strong>{item.label}:</strong> {item.help}</li>)}
      </ul>
      {problem && <p className="wsa-error" role="alert">{problem}</p>}
      <div className="wsa-actions">
        <Button type="submit" disabled={busy}>Save</Button>
        <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}
