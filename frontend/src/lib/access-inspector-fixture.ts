import type { InspectorResult } from "@/lib/access-inspector";

/** What the server says about Bob (see access-matrix-fixture.ts): in "Finance team", viewer of Finance through it, and
 *  member of the organization. Finance has one collection he can open through the workspace. The organization-wide part holds two legacy collections that are
 *  not in a workspace (one he can open, one he cannot; hidden by default). */
export const BOB_RESULT: InspectorResult = {
  subject: { kind: "person", id: "bob", name: "Bob Roy", email: "bob@example.com", org_role: "member" },
  groups: [{ id: "fin", name: "Finance team" }],
  members: [],
  summary: { workspaces_total: 2, workspaces_with_access: 1, collections_total: 4, collections_with_access: 3, groups: 1 },
  page: 1,
  page_size: 10,
  total: 2,
  filtered: false,
  items: [
    {
      id: "organization", kind: "organization", name: "Organization-wide", role: "member", direct_role: null, can: ["read"], permissions: ["organization:read"],
      sources: [{ kind: "direct", label: null, role: "member" }, { kind: "organization", label: null, role: null }], has_access: true,
      collections: [
        { id: "general", name: "General", role: null, direct_role: null, can: ["read"], permissions: ["collection:read"], sources: [{ kind: "open", label: null, role: null }], has_access: true },
        { id: "c3", name: "Board papers", role: null, direct_role: null, can: [], permissions: [], sources: [], has_access: false }
      ],
      collections_total: 2
    },
    {
      id: "p1", kind: "project", name: "Finance", role: "viewer", direct_role: null, can: ["read"], permissions: ["project:read"],
      sources: [{ kind: "group", label: "Finance team", role: "viewer" }], has_access: true,
      collections: [
        { id: "c1", name: "Payroll", role: null, direct_role: null, can: ["read"], permissions: ["collection:read"], sources: [{ kind: "workspace", label: "Finance", role: "viewer" }], has_access: true }
      ],
      collections_total: 1
    }
  ]
};

/** What the server says about the group "Finance team". */
export const FIN_RESULT: InspectorResult = {
  subject: { kind: "group", id: "fin", name: "Finance team", email: null, org_role: null },
  groups: [],
  members: [
    { id: "ada", membership_id: "om_ada", name: "Ada Lovelace", email: "ada@example.com", org_role: "admin" },
    { id: "bob", membership_id: "om_bob", name: "Bob Roy", email: "bob@example.com", org_role: "member" }
  ],
  summary: { workspaces_total: 2, workspaces_with_access: 1, collections_total: 4, collections_with_access: 1, groups: 0 },
  page: 1,
  page_size: 10,
  total: 1,
  filtered: false,
  items: [
    {
      id: "p1", kind: "project", name: "Finance", role: "viewer", direct_role: "viewer", can: ["read"], permissions: ["project:read"],
      sources: [{ kind: "direct", label: null, role: "viewer" }], has_access: true,
      collections: [{ id: "c1", name: "Payroll", role: null, direct_role: null, can: ["read"], permissions: ["collection:read"], sources: [{ kind: "workspace", label: "Finance", role: "viewer" }], has_access: true }],
      collections_total: 1
    }
  ]
};
