import { roleLabel, type AccessMatrixSnapshot } from "@/lib/access-matrix";

/** One workspace a person is in, and how: a role of their own, or the role a group they belong to holds there. */
export type PersonWorkspace = { id: string; name: string; role: string; roleLabel: string; via: string | null };

/** The workspaces of everyone in the snapshot, worked out from its direct grants and group memberships (the same data the
 *  Overview counts from). Where a person reaches a workspace twice, the stronger role wins, and their own beats a group's
 *  when equal. Sorted by workspace name. */
export function workspacesByPerson(snapshot: AccessMatrixSnapshot): Map<string, PersonWorkspace[]> {
  const order = snapshot.roles.project?.map((role) => role.key) ?? [];
  const strength = (role: string) => {
    const at = order.indexOf(role);
    return at >= 0 ? at : role === "owner" ? order.length : -1;
  };
  const projects = new Map(snapshot.projects.map((project) => [project.id, project.name]));
  const groups = new Map(snapshot.groups.map((group) => [group.id, group.name]));
  const membersOf = new Map<string, string[]>();
  for (const link of snapshot.memberships) membersOf.set(link.group_id, [...(membersOf.get(link.group_id) ?? []), link.person_id]);

  const found = new Map<string, Map<string, PersonWorkspace>>();
  const offer = (personId: string, projectId: string, role: string, via: string | null) => {
    const name = projects.get(projectId);
    if (name === undefined) return;
    const mine = found.get(personId) ?? new Map<string, PersonWorkspace>();
    const known = mine.get(projectId);
    if (!known || strength(role) > strength(known.role)) mine.set(projectId, { id: projectId, name, role, roleLabel: roleLabel(snapshot, "project", role), via });
    found.set(personId, mine);
  };
  // Their own roles first, so an equal role through a group never replaces one they hold themselves.
  const grants = snapshot.grants.filter((grant) => grant.resource.kind === "project");
  for (const grant of grants) if (grant.subject.kind === "person") offer(grant.subject.id, grant.resource.id, grant.role, null);
  for (const grant of grants) {
    if (grant.subject.kind !== "group") continue;
    const via = groups.get(grant.subject.id) ?? grant.subject.id;
    for (const personId of membersOf.get(grant.subject.id) ?? []) offer(personId, grant.resource.id, grant.role, via);
  }
  return new Map([...found].map(([personId, mine]) => [personId, [...mine.values()].sort((a, b) => a.name.localeCompare(b.name))]));
}

/** What the People table knows about workspaces: still loading, not available, or the map. */
export type WorkspaceColumn =
  | { state: "loading" }
  | { state: "unavailable" }
  | { state: "ready"; byPerson: Map<string, PersonWorkspace[]>; known: Set<string>; truncated: boolean };

const usable = (snapshot: AccessMatrixSnapshot | null | undefined): snapshot is AccessMatrixSnapshot =>
  !!snapshot && !!snapshot.roles && [snapshot.people, snapshot.groups, snapshot.projects, snapshot.grants, snapshot.memberships].every(Array.isArray);

/** The column for what the server answered: the people with their workspaces, or "unavailable" while it has not loaded and
 *  when the answer is not a snapshot (the column is extra and never blocks the screen). */
export function columnFor(snapshot: AccessMatrixSnapshot | null | undefined, loading: boolean): WorkspaceColumn {
  if (usable(snapshot)) return workspaceColumn(snapshot);
  return loading ? { state: "loading" } : { state: "unavailable" };
}

/** The column for a loaded snapshot. People the snapshot did not reach (it is capped) are not judged either way. */
export function workspaceColumn(snapshot: AccessMatrixSnapshot): WorkspaceColumn {
  return { state: "ready", byPerson: workspacesByPerson(snapshot), known: new Set(snapshot.people.map((person) => person.id)), truncated: snapshot.truncated };
}

/** A member (not an administrator) who is in no workspace, directly or through a group: they can use Chat only. */
export const isWaiting = (person: { user_id: string; role: string | null }, column: WorkspaceColumn): boolean =>
  column.state === "ready" && person.role === "member" && column.known.has(person.user_id) && !column.byPerson.get(person.user_id)?.length;
