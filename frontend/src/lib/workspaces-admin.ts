import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";
import type { OrgMember, RegistryAgent } from "@/lib/types";

export const NAME_MAX = 80;
export const DESCRIPTION_MAX = 500;

/** A person's role in one workspace, as `GET /projects/{id}/members` lists it. */
export type WorkspaceMember = { user_id: string; name?: string | null; email?: string | null; role: string };

export const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

/** What is wrong with a name, or null. The server enforces the same bounds; this only saves a round trip. */
export function nameProblem(raw: string): string | null {
  const name = raw.trim();
  if (!name) return "Give the workspace a name.";
  if (name.length > NAME_MAX) return `A name is at most ${NAME_MAX} characters.`;
  return null;
}

export function descriptionProblem(raw: string): string | null {
  return raw.trim().length > DESCRIPTION_MAX ? `A description is at most ${DESCRIPTION_MAX} characters.` : null;
}

/** The workspaces whose name or description contains the search text, case-insensitively. */
export function filterWorkspaces(workspaces: Workspace[], search: string): Workspace[] {
  const needle = search.trim().toLowerCase();
  if (!needle) return workspaces;
  return workspaces.filter((item) => item.name.toLowerCase().includes(needle) || (item.description ?? "").toLowerCase().includes(needle));
}

/** How many agents an administrator placed in each workspace. */
export function agentCounts(agents: RegistryAgent[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const agent of agents) if (agent.project_id) counts.set(agent.project_id, (counts.get(agent.project_id) ?? 0) + 1);
  return counts;
}

export const collectionsOf = (collections: Collection[], projectId: string): Collection[] =>
  collections.filter((item) => item.project_id === projectId).sort((a, b) => a.name.localeCompare(b.name));

export const isWatched = (workspace: Workspace, collection: Pick<Collection, "id">): boolean => workspace.watch_collection_id === collection.id;

/** A collection may be renamed unless it is the workspace's watched one (the server refuses that too). */
export const canRenameCollection = (workspace: Workspace, collection: Collection): boolean => !isWatched(workspace, collection);

/** A collection may be deleted only when it is empty and is not the watched one. */
export const canDeleteCollection = (workspace: Workspace, collection: Collection): boolean => !isWatched(workspace, collection) && collection.document_count === 0;

export const roleLabel = (role: string): string => (role === "owner" ? "Owner" : role === "member" ? "Member" : role.charAt(0).toUpperCase() + role.slice(1));

export const memberName = (member: WorkspaceMember): string => member.name || member.email || member.user_id;

export const documentsLine = (count: number): string => plural(count, "document");

/** Two letters for a person's avatar circle. */
export const initialsOf = (label: string): string => {
  const parts = label.replace(/@.*$/, "").split(/[\s._-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "?") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
};

/** The two roles a person can hold in a workspace, with what each allows. */
export const MEMBER_ROLES: Array<{ key: string; label: string; help: string }> = [
  { key: "member", label: "Member", help: "reads, chats, uploads and creates folders and channels." },
  { key: "owner", label: "Owner", help: "also manages the workspace's content and can request changes from an administrator." }
];

/** The people who could still be added: in the organization, with no role of their own here yet, matching the search text
 *  (name or e-mail, case-insensitively). Sorted by name. */
export function addCandidates(people: OrgMember[], members: WorkspaceMember[], search: string): OrgMember[] {
  const held = new Set(members.map((member) => member.user_id));
  const needle = search.trim().toLowerCase();
  return people
    .filter((person) => !held.has(person.user_id))
    .filter((person) => !needle || (person.name ?? "").toLowerCase().includes(needle) || (person.email ?? "").toLowerCase().includes(needle))
    .sort((a, b) => (a.name || a.email || a.user_id).localeCompare(b.name || b.email || b.user_id));
}
