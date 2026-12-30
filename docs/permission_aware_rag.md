# Workspaces, collections and permission-aware retrieval

The agent answers only from documents the person asking may read. This is how that is modelled, what to set up in WorkOS,
and what is and is not verified. (`docs/` is gitignored; this file is local.)

## The model

```
Organization (org role: admin / member)                  people, roles, invitations, requests
├── Workspace "Finance" (role: member / owner)           <- WorkOS resource type `project`
│   ├── collections (documents)                          <- type `collection`
│   ├── channels (shared Q&A about them)                 <- type `channel`
│   └── agents (placed by an administrator)              <- type `agent`
└── Workspace "HR" ...
Personal chats are the only thing outside a workspace (owner-only, shared by the owner).
```

**Documents and agents always belong to a workspace** (decided 2026-11-03; before that there was a default "General"
collection and organization-wide collections and agents).

* A **collection** is a set of documents inside a workspace. Whoever is in the workspace reads and writes all of its
  collections (a member is a contributor, an owner manages); an administrator reads and edits everything. There is **no
  narrower audience** inside a workspace and **no role on a single collection**: for fewer people, make another workspace.
  (WorkOS inheritance only adds access, so a collection could not hide anything from its workspace's members anyway.)
* A **workspace** groups a team's collections, channels and agents. A role on it carries down to all of them.
* A document belongs to exactly one collection. Documents live in PostgreSQL; only workspaces, collections, channels and
  agents are WorkOS resources (WorkOS recommends keeping high-volume rows out of it).
* Who may do what to an existing workspace or collection is **WorkOS's decision**, never the role table's. The role table
  only says who may *create* a workspace (administrators) and who may list them.
* **Material for the whole company** lives in an ordinary workspace (for example "Company"): give an AuthKit group with
  everyone in it the `member` role there, so no per-person grants.
* **Built-in agents** provided by the platform are the one exception: they are not in a workspace and every member runs them.
* **Each workspace has a watch collection** ("Watched files - <workspace>", made with the workspace, restricted like any
  collection of it) and two folders in the document bucket: `watch/` (administrators drop files; indexed automatically
  into that collection) and `uploads/` (originals of Documents-screen uploads). Members and owners search what lands in
  the watch collection through their workspace role; they cannot write to the watch folder. The collection cannot be
  renamed, deleted or moved; deleting the workspace removes it when empty. See docs/folder_watch.md.
* **Legacy data:** documents in the old default "General" collection, and collections created directly under the
  organization, stay readable until `scripts/move_documents_to_workspace.py` moves them into a workspace (report first, then
  `--apply`; repeatable). Until then only an administrator can upload to them. Existing organization-wide agents stay
  runnable by everyone, but cannot be moved into a workspace (a new version cannot change an agent's workspace).

## Roles and permissions (WorkOS dashboard)

Slugs cannot be changed after creation. Names in this table are what the code expects.

| Resource type | Allowed parents | Permissions |
|---|---|---|
| `project` | organization | `project:read`, `project:edit`, `project:manage` |
| `collection` | project (and `organization` only while legacy collections exist; drop it after the move script has run) | `collection:read`, `collection:write`, `collection:manage` |
| `channel` | project | `channel:read`, `channel:post`, `channel:manage` (see docs/channels.md) |
| `agent` | project | `agent:run` (workspace agents: docs/access_requests.md) |

| Role | Permissions |
|---|---|
| `project-member` | `project:read`, `project:edit`, `collection:read`, `collection:write`, `channel:read`, `channel:post`, `agent:run` |
| `project-owner` | member's + `project:manage`, `collection:manage`, `channel:manage` (10 permissions with `agent:run`) |

Roles are flat in WorkOS: a role lists **every** permission it needs, lower rungs and child types included (an owner holds
`project:read` as well as `project:manage`). The role's *scope* in the dashboard is its own type (`collection-*` are scoped
`collection`, `project-*` are scoped `project`); a wrong scope fails with `authorization_resource_type_mismatch`.

Organization role `admin` holds **all ten** workspace, collection, channel and agent permissions (`project:*`, `collection:*`,
`channel:*`, `agent:run`): an administrator sees and edits everything in every workspace (decided 2026-11-03; before that an
administrator managed access without reading restricted content). `member` holds none of them: a member reaches what a
workspace or a collection gives them. There are **two workspace roles**: `project-member` (read, chat, upload, create
collections and chats) and `project-owner` (also manage the content, and ask an administrator to change who is in the
workspace: docs/access_requests.md). The inspector's explanation of an organization role mirrors this
(`authz/resource_access.py: ORG_ROLE_PERMISSIONS`, `CHILD_PERMISSIONS`); keep them in step with the dashboard.

`collection-reader`, `collection-contributor` and `collection-owner` are **not used** any more (no role on a single
collection): delete them if you created them. Then set `WORKSPACES_ENABLED=true` (needs `AUTH_ENABLED`) and restart the API.
While it is off no collection can be created and retrieval searches only the legacy open collections.

## What each action needs

| Action | Needs |
|---|---|
| Create a workspace | administrator |
| Create a collection (always in a workspace) | `project:edit` on it (every member and owner; an administrator) |
| Read / list a collection's documents | `collection:read` (through the workspace role), or the legacy open collections |
| Upload into a collection, or replace a document with a new version | `collection:write` (every member and owner of the workspace) |
| Delete a document (take it out of search for everyone; its version history is kept) | **administrator only**, in any collection. A workspace owner or editor is refused (403); someone who cannot see a restricted collection is told "not found" (404) |
| Upload with no collection (default General) or into a legacy organization-level collection | **administrator only** |
| Drop a file in a workspace's watch folder | **administrator only** (whoever holds the bucket keys); it is indexed into the workspace's watch collection |
| Publish, purge, move a document out, rename or delete the collection, move it to another workspace | `collection:manage` (a workspace owner) |
| See who is in a workspace, rename or delete it | `project:manage` (a workspace owner) |
| Put people or groups in a workspace, change their role, take them out | **administrator only** (the role table). An owner asks: docs/access_requests.md |

A denial for someone who cannot even read the resource is "not found" (404); for someone who can read it, "forbidden" (403).

## Inviting people

Administrators invite from People & access → Invitations (`POST /org/invitations`): many people at once, each with their
own role (`admin` or `member`). WorkOS sends the email. The response has one result per address (sent, already a member,
already invited, duplicate, failed), so one bad address never costs the others. Open and expired invitations are listed and
can be resent or revoked. The app records who invited whom, and with which role, in `org_invitation_ledger` (WorkOS does
not return the role); it never stores or returns the invitation link, because whoever holds the link can join.

**What a new member can do at first** (no workspace yet): chat (their own, private), and the organization-wide space: the
General collection and any open collection. They see no workspace and no restricted collection until a workspace role (or
a collection role) is given, by an administrator or a workspace owner. Giving it through a *group* is the easiest: adding
the person to "Finance team" is all onboarding takes. Agents are not yet scoped to workspaces, so every member can still
run every agent; scoping them is the next step toward "nothing but chat until assigned".

WorkOS can only assign a resource role to someone who has accepted, so workspace access cannot be granted in the invite
itself; it is granted after the first sign-in.

## Moving people between workspaces

Only administrators put people and groups into a workspace, change their role there, or take them out. A person can be in
several workspaces at once, each with its own role. A workspace owner can see who is in theirs but not change it; for a
change they ask an administrator. (Granting a role on a single *collection* is still a collection owner's, `collection:manage`;
say if that should be administrators-only too.)

## Changing access later

Giving someone a role again replaces their previous one (one per person per resource); removing it is felt on their next
request; moving a collection into or out of a workspace changes who can read it at once. A role held through a group is
changed on the group. A person's effective access is the union of their own roles and their groups'.

## Retrieval

`/rag/query`, `/rag/documents` and the collection list go through `scoped_store`: open collections need no question; for
restricted ones WorkOS is asked once per parent (the organization, each workspace) that holds a restricted collection.
Nothing is cached. If WorkOS cannot answer, only open collections are searched (fail closed). An organization with no
restricted collection never calls WorkOS. The answer reports `collections_searched`.

Cost grows with the number of workspaces that hold restricted collections. Narrowing it to the workspaces the person has
a role in is the next planned change.

## Access inspector and overview

`GET /org/access/subject` (administrators): one person or group, workspace by workspace and collection by collection, with
the strongest role, what it allows, and every source. `GET /org/access/matrix` is the snapshot behind the overview map.
Both are read on demand; the snapshot is capped at 300 people.

## Verified against real WorkOS (Staging)

`scripts/verify_workos_authz.py`, steps 1-41, all passing (2026-11-03): grant and removal effects, one role not two, group
roles through `check`, leaving/joining a group, the 409 `cannot_remove_group_sourced_role` (tolerated), group role left
behind by a resource delete (cleared first), parent-scoped listing under the organization, effective permissions;
collections and channels under a workspace, inheritance of a workspace role (check AND parent-scoped listing, which does
include inherited access), re-parenting a collection (access moves at once), direct collection roles with no workspace,
and an organization admin without a workspace role cannot read a channel.

Findings to know:

* A **role given to a group is not honoured on the very first check** after the group is created and a member added; it
  was honoured after about 3 seconds. A person added to a team may wait a few seconds for access (removal is immediate).
* Every role must list **all** permissions it needs, lower rungs and child types included (WorkOS has no implication
  between permissions or roles). An incomplete project role made the listing under a workspace come back empty, which
  looked like "inherited access is not listed"; it is listed.
* A role's resource type scope in the Dashboard must be its own type (`collection-*` scoped `collection`, not
  `organization`), or assigning it fails with `authorization_resource_type_mismatch`.
