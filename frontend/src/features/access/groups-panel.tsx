"use client";

import { LoaderCircle, Pencil, Trash2, UserMinus, UserPlus } from "lucide-react";
import { useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import type { OrgGroupOverview, OrgMember } from "@/lib/types";

type Props = {
  groups: OrgGroupOverview[];
  people: OrgMember[];
  busyId: string | null;
  onCreate: (name: string, description: string) => Promise<boolean>;
  onRename: (group: OrgGroupOverview, name: string) => Promise<boolean>;
  onDelete: (group: OrgGroupOverview) => void;
  onAddMember: (group: OrgGroupOverview, person: OrgMember) => void;
  onRemoveMember: (group: OrgGroupOverview, person: OrgMember) => void;
};

/** Groups of the organization: create, rename, delete, and who is in each. A role given to a group reaches every member. */
export function GroupsPanel(props: Props) {
  const { groups, people, busyId, onCreate } = props;
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [nameError, setNameError] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);
  const byId = useMemo(() => new Map(people.map((person) => [person.user_id, person])), [people]);

  async function create(event: React.FormEvent) {
    event.preventDefault();
    // An empty name is explained and focused, not met with a button that is silently dead.
    if (!name.trim()) { setNameError(true); nameInput.current?.focus(); return; }
    setNameError(false);
    if (await onCreate(name.trim(), description.trim())) {
      setName("");
      setDescription("");
    }
  }

  return (
    <div className="groups">
      <form className="groups__new" onSubmit={(event) => void create(event)}>
        <div className="groups__new-name">
          <label className="field" htmlFor="group-name">
            <span>New group</span>
            <input id="group-name" ref={nameInput} value={name} maxLength={80} placeholder="For example, Finance" aria-invalid={nameError || undefined} aria-describedby={nameError ? "group-name-error" : undefined} onChange={(event) => { setName(event.target.value); if (nameError && event.target.value.trim()) setNameError(false); }} />
          </label>
          {nameError && <small id="group-name-error" className="field-error" role="alert">Enter a name for the group.</small>}
        </div>
        <label className="field" htmlFor="group-description">
          <span>Description (optional)</span>
          <input id="group-description" value={description} maxLength={200} onChange={(event) => setDescription(event.target.value)} />
        </label>
        <Button type="submit" disabled={busyId === "new"} icon={busyId === "new" ? <LoaderCircle className="spin" size={16} /> : <UserPlus size={16} />}>
          Create group
        </Button>
      </form>
      {groups.length ? (
        <ul className="group-list">
          {groups.map((group) => (
            <GroupCard key={group.id} group={group} members={group.member_ids.map((id) => byId.get(id) ?? { user_id: id, name: id, email: "", role: null })} candidates={people.filter((person) => !group.member_ids.includes(person.user_id))} busy={busyId === group.id} {...props} />
          ))}
        </ul>
      ) : (
        <p className="muted">There are no groups yet. A group lets you give a whole team access to a conversation at once, and people gain or lose it as they join or leave.</p>
      )}
    </div>
  );
}

function GroupCard({ group, members, candidates, busy, onRename, onDelete, onAddMember, onRemoveMember }: Props & { group: OrgGroupOverview; members: OrgMember[]; candidates: OrgMember[]; busy: boolean }) {
  const [renaming, setRenaming] = useState(false);
  const [draft, setDraft] = useState(group.name);
  const [confirming, setConfirming] = useState(false);
  const [choice, setChoice] = useState("");

  async function rename(event: React.FormEvent) {
    event.preventDefault();
    if (draft.trim() && draft.trim() !== group.name && (await onRename(group, draft.trim()))) setRenaming(false);
    else if (draft.trim() === group.name) setRenaming(false);
  }

  return (
    <li className="group-card" aria-label={`Group ${group.name}`}>
      <div className="group-card__head">
        {renaming ? (
          <form className="group-card__rename" onSubmit={(event) => void rename(event)}>
            <label className="sr-only" htmlFor={`rename-${group.id}`}>New name for {group.name}</label>
            <input id={`rename-${group.id}`} value={draft} maxLength={80} onChange={(event) => setDraft(event.target.value)} />
            <Button type="submit" variant="secondary" disabled={busy || !draft.trim()}>Save</Button>
            <Button variant="ghost" onClick={() => { setRenaming(false); setDraft(group.name); }}>Cancel</Button>
          </form>
        ) : (
          <>
            <h2>{group.name}</h2>
            <span className="muted">{group.member_ids.length} {group.member_ids.length === 1 ? "person" : "people"}</span>
            <span className="group-card__actions">
              <Button variant="ghost" onClick={() => setRenaming(true)} disabled={busy} icon={<Pencil size={15} />} aria-label={`Rename ${group.name}`}>Rename</Button>
              {confirming ? (
                <span role="group" aria-label={`Confirm deleting ${group.name}`}>
                  <Button variant="danger" onClick={() => { setConfirming(false); onDelete(group); }} disabled={busy}>Delete {group.name}</Button>
                  <Button variant="ghost" onClick={() => setConfirming(false)}>Cancel</Button>
                </span>
              ) : (
                <Button variant="ghost" onClick={() => setConfirming(true)} disabled={busy} icon={<Trash2 size={15} />} aria-label={`Delete ${group.name}`}>Delete</Button>
              )}
            </span>
          </>
        )}
      </div>
      {group.description && <p className="muted">{group.description}</p>}
      {members.length ? (
        <ul className="group-card__members">
          {members.map((person) => (
            <li key={person.user_id}>
              <span><strong>{person.name}</strong>{person.email && <small className="muted"> {person.email}</small>}</span>
              <Button variant="ghost" onClick={() => onRemoveMember(group, person)} disabled={busy} icon={<UserMinus size={15} />} aria-label={`Remove ${person.name} from ${group.name}`}>Remove</Button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No one is in this group yet.</p>
      )}
      <form className="group-card__add" onSubmit={(event) => { event.preventDefault(); const person = candidates.find((item) => item.user_id === choice); if (person) { onAddMember(group, person); setChoice(""); } }}>
        <label className="sr-only" htmlFor={`add-${group.id}`}>Add someone to {group.name}</label>
        <select id={`add-${group.id}`} value={choice} onChange={(event) => setChoice(event.target.value)} disabled={busy || !candidates.length}>
          <option value="">{candidates.length ? "Add someone" : "Everyone is in this group"}</option>
          {candidates.map((person) => <option key={person.user_id} value={person.user_id}>{person.name} ({person.email})</option>)}
        </select>
        <Button type="submit" variant="secondary" disabled={!choice || busy}>Add</Button>
      </form>
    </li>
  );
}
