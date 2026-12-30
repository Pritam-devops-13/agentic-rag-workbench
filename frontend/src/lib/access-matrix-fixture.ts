import type { AccessMatrixSnapshot } from "@/lib/access-matrix";

/** A small organization for tests, built so that every kind of cell appears.
 *
 *  People:  ada (admin), bob, cara, dan.   Groups: fin "Finance team" (ada, bob, dan), ops "Operations" (cara).
 *  Workspace p1 Finance, p2 Engineering.   Collections: c1 Payroll (in p1), c2 Runbooks (in p2); c3 Board papers and general
 *  are legacy ones that are not in a workspace yet.
 *
 *  On workspace p1:  ada editor (direct); bob viewer through fin; cara viewer direct but owner through ops (stronger wins);
 *                    dan viewer direct AND through fin (equal: direct is shown).
 *  On workspace p2:  ops editor, so cara is editor through ops.
 *  A collection has no grants of its own: whoever reaches its workspace reaches it. */
export const SNAPSHOT: AccessMatrixSnapshot = {
  generated_at: "2026-11-02T10:00:00Z",
  truncated: false,
  people: [
    { id: "ada", membership_id: "om_ada", name: "Ada Lovelace", email: "ada@example.com", org_role: "admin" },
    { id: "bob", membership_id: "om_bob", name: "Bob Roy", email: "bob@example.com", org_role: "member" },
    { id: "cara", membership_id: "om_cara", name: "Cara Lee", email: "cara@example.com", org_role: "member" },
    { id: "dan", membership_id: "om_dan", name: "Dan Poe", email: "dan@example.com", org_role: "member" }
  ],
  groups: [{ id: "fin", name: "Finance team" }, { id: "ops", name: "Operations" }],
  projects: [{ id: "p1", name: "Finance" }, { id: "p2", name: "Engineering" }],
  collections: [
    { id: "c1", name: "Payroll", project_id: "p1" },
    { id: "c2", name: "Runbooks", project_id: "p2" },
    { id: "c3", name: "Board papers", project_id: null },
    { id: "general", name: "General", project_id: null }
  ],
  roles: {
    project: [{ key: "viewer", label: "Viewer" }, { key: "editor", label: "Editor" }, { key: "owner", label: "Owner" }]
  },
  grants: [
    { subject: { kind: "person", id: "ada" }, resource: { kind: "project", id: "p1" }, role: "editor" },
    { subject: { kind: "group", id: "fin" }, resource: { kind: "project", id: "p1" }, role: "viewer" },
    { subject: { kind: "person", id: "cara" }, resource: { kind: "project", id: "p1" }, role: "viewer" },
    { subject: { kind: "group", id: "ops" }, resource: { kind: "project", id: "p1" }, role: "owner" },
    { subject: { kind: "person", id: "dan" }, resource: { kind: "project", id: "p1" }, role: "viewer" },
    { subject: { kind: "group", id: "ops" }, resource: { kind: "project", id: "p2" }, role: "editor" }
  ],
  memberships: [
    { person_id: "ada", group_id: "fin" },
    { person_id: "bob", group_id: "fin" },
    { person_id: "dan", group_id: "fin" },
    { person_id: "cara", group_id: "ops" }
  ]
};
