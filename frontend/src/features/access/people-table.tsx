"use client";

import { Search } from "lucide-react";
import { useMemo, useState } from "react";

import { RemoveControl, RoleSelect } from "@/features/access/person-controls";
import { Skeleton } from "@/components/ui/skeleton";
import type { PersonWorkspace, WorkspaceColumn } from "@/lib/people-workspaces";
import type { AccessRole, OrgMember } from "@/lib/types";

const SHOWN = 2;

const workspaceText = (workspace: PersonWorkspace) => `${workspace.name} (${workspace.roleLabel.toLowerCase()}${workspace.via ? `, via ${workspace.via}` : ""})`;

/** Where a person is: the first few workspaces with their role, the rest behind "+N more". */
function WorkspacesCell({ person, column }: { person: OrgMember; column: WorkspaceColumn }) {
  const [open, setOpen] = useState(false);
  if (column.state === "loading") return <Skeleton className="skeleton--short" />;
  if (column.state === "unavailable") return <span className="muted">Unavailable</span>;
  if (person.role === "admin") return <span className="people-table__workspaces"><span className="people-table__workspace">All workspaces</span></span>;
  if (!column.known.has(person.user_id)) return <span className="muted">Not shown</span>;
  const all = column.byPerson.get(person.user_id) ?? [];
  if (!all.length) return <span className="muted">No workspace yet</span>;
  const visible = open ? all : all.slice(0, SHOWN);
  const hidden = all.length - visible.length;
  return (
    <span className="people-table__workspaces" title={all.map(workspaceText).join("\n")}>
      {visible.map((workspace) => <span key={workspace.id} className="people-table__workspace">{workspaceText(workspace)}</span>)}
      {hidden > 0 && <button type="button" className="link-button" aria-expanded={false} onClick={() => setOpen(true)}>{`+${hidden} more`}</button>}
      {open && all.length > SHOWN && <button type="button" className="link-button" aria-expanded={true} onClick={() => setOpen(false)}>Show fewer</button>}
    </span>
  );
}

/** Everyone in the organization with the controls an administrator has: change the role, remove. */
export function PeopleTable({ people, roles, selfId, busyId, onChangeRole, onRemove, workspaces, hint, emptyText }: { people: OrgMember[]; roles: AccessRole[]; selfId: string; busyId: string | null; onChangeRole: (person: OrgMember, role: string) => void; onRemove: (person: OrgMember) => void; workspaces?: WorkspaceColumn; hint?: string; emptyText?: string }) {
  const [query, setQuery] = useState("");
  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return needle ? people.filter((person) => `${person.name} ${person.email}`.toLowerCase().includes(needle)) : people;
  }, [people, query]);

  return (
    <div className="people">
      {hint && <p className="muted">{hint}</p>}
      {workspaces?.state === "ready" && workspaces.truncated && <p className="muted">Workspaces are shown for the first people only; this organization is larger than the overview reads.</p>}
      <label className="people__search" htmlFor="people-search">
        <Search size={16} aria-hidden="true" />
        <span className="sr-only">Search people</span>
        <input id="people-search" type="search" placeholder="Search by name or email" value={query} onChange={(event) => setQuery(event.target.value)} />
      </label>
      {shown.length ? (
        <table className="people-table">
          <thead>
            <tr><th scope="col">Person</th><th scope="col">Role</th>{workspaces && <th scope="col">Workspaces</th>}<th scope="col"><span className="sr-only">Actions</span></th></tr>
          </thead>
          <tbody>
            {shown.map((person) => {
              const isSelf = person.user_id === selfId;
              const busy = busyId === person.user_id;
              return (
                <tr key={person.user_id}>
                  <td>
                    <strong>{person.name}</strong>{isSelf && <span className="people-table__you"> (you)</span>}
                    <small className="muted">{person.email}</small>
                  </td>
                  <td><RoleSelect person={person} roles={roles} isSelf={isSelf} busy={busy} onChange={(role) => onChangeRole(person, role)} /></td>
                  {workspaces && <td><WorkspacesCell person={person} column={workspaces} /></td>}
                  <td className="people-table__actions"><RemoveControl person={person} isSelf={isSelf} busy={busy} onRemove={() => onRemove(person)} /></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : (
        <p className="muted">{people.length ? "No one matches that search." : (emptyText ?? "There is no one in this organization yet.")}</p>
      )}
    </div>
  );
}
