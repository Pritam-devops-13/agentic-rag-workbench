/** The snapshot of who has which DIRECT role on what (GET /org/access/matrix). The Overview map counts from it, and the
 *  Check access screen takes its lists (people, groups, workspaces) and role names from it. What a person or group can
 *  actually do is worked out by the server (GET /org/access/subject), never here. "project" is what the screen calls a
 *  Workspace. */

export type SubjectKind = "person" | "group";
export type ResourceKind = "project" | "collection";

export type MatrixPerson = { id: string; membership_id: string; name: string; email: string; org_role: string };
export type MatrixGroup = { id: string; name: string };
export type MatrixProject = { id: string; name: string };
/** A collection and the workspace it sits in (null: a legacy one, created before collections had to be in a workspace). */
export type MatrixCollection = { id: string; name: string; project_id: string | null };
export type MatrixRoleDef = { key: string; label: string };
export type MatrixGrant = { subject: { kind: SubjectKind; id: string }; resource: { kind: ResourceKind; id: string }; role: string };
export type MatrixMembership = { person_id: string; group_id: string };

export type AccessMatrixSnapshot = {
  generated_at: string;
  truncated: boolean;
  people: MatrixPerson[];
  groups: MatrixGroup[];
  projects: MatrixProject[];
  collections: MatrixCollection[];
  /** Weakest to strongest. */
  roles: { project: MatrixRoleDef[]; collection?: MatrixRoleDef[] };
  grants: MatrixGrant[];
  memberships: MatrixMembership[];
};

/** A workspace has two roles of its own now. Used only when the server's list does not name them. */
const WORKSPACE_ROLE_WORDS: Record<string, string> = { member: "Member", owner: "Owner" };

/** The role in words; a key the server did not list is shown as it is (a workspace's "member" and "owner" in capitals). */
export const roleLabel = (snapshot: AccessMatrixSnapshot, kind: ResourceKind, role: string): string =>
  snapshot.roles[kind]?.find((item) => item.key === role)?.label ?? (kind === "project" ? WORKSPACE_ROLE_WORDS[role] : undefined) ?? role;

/** What the screen works with until the snapshot arrives: nothing in it, so lists are empty and role names fall back to the plain words. */
export const EMPTY_SNAPSHOT: AccessMatrixSnapshot = { generated_at: "", truncated: false, people: [], groups: [], projects: [], collections: [], roles: { project: [] }, grants: [], memberships: [] };

/** Whether this is the real snapshot, not the empty stand-in. */
export const snapshotLoaded = (snapshot: AccessMatrixSnapshot): boolean => snapshot.generated_at !== "";
