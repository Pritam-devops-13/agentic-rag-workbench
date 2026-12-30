# People & access (administrators)

An administrator can see everyone in the organization, change a person's role, remove them, and view the access model
(organization roles, conversation roles, permissions) as an access map. Open **People & access** in the menu; it appears
only for roles that hold `org:members_manage` (today: `admin`). Everything is enforced by the API; the menu follows
`/auth/me` → `features.access_admin`.

## What an administrator can and cannot do

| Can | Cannot |
|---|---|
| Change someone's organization role to `admin` or `member` | Change or remove themselves |
| Remove someone from the organization | Remove or demote the last administrator (`409`) |
| See roles, permissions and how many conversations are shared | Give a role the API has no rules for (`student`, a typo): `422`, because that person would be denied everything |
| | See, share or open other people's conversations. Sharing stays with each conversation's owner |

The organization is always the caller's own (from the verified token). A person outside it is a `404`, so one
organization's administrator cannot touch another's people.

## API

| Method and path | Who | What it does |
|---|---|---|
| `GET /org/members` | any member | Picker list. Only administrators see the `role` of each person |
| `PATCH /org/members/{user_id}` `{"role"}` | administrator | Change the organization role. Same role again changes nothing |
| `DELETE /org/members/{user_id}` | administrator | Remove the person from the organization (`204`) |
| `GET /org/model` | administrator | Resource types, WorkOS roles with permissions and `assignable`, and the number of shared conversations (a count, never titles or owners) |

Role changes and removals read the member list **fresh** from WorkOS, not the one-minute cache, because the last-admin
check must not rest on stale data. Each change is logged (`org_member_role_changed`, `org_member_removed`) with actor,
target, and the role before and after. A WorkOS failure is a `503` with `Retry-After: 5` and no detail.

## Groups

A group is a native **WorkOS AuthKit group**: a named set of organization memberships. We keep nothing about groups in
PostgreSQL. A role given to a group reaches every member automatically, and leaving the group (or the group being
deleted) takes it away on the next request, so there is nothing to keep in step.

| Method and path | Who | What it does |
|---|---|---|
| `GET /org/groups` | any member | The organization's groups by name (to choose who to share with). Never lists who is in them |
| `GET /org/groups/overview` | administrator | Every group with the user ids in it |
| `POST /org/groups` `{"name", "description"}` | administrator | Create. Names are unique per organization ignoring case (`409`); at most 50 groups (`409`) |
| `PATCH /org/groups/{id}` | administrator | Rename or change the description |
| `DELETE /org/groups/{id}` | administrator | Delete. Every role it holds, on conversations included, goes with it |
| `PUT /org/groups/{id}/members/{user_id}` | administrator | Add an active member of the organization (adding twice is fine; anyone else is `422`) |
| `DELETE /org/groups/{id}/members/{user_id}` | administrator | Remove them from the group. Their own roles are untouched |

Sharing a conversation with a group is the owner's, from the Share panel (`POST/GET /conversations/{id}/groups`,
`DELETE /conversations/{id}/groups/{group_id}`, see [conversation_sharing.md](conversation_sharing.md)). Only groups of the
caller's own organization are accepted; another organization's group id is a `422` (share) or `404` (unshare).

**Why raw HTTP.** The pinned `workos` SDK (5.46) predates Groups, which arrive in SDK 8; moving a major version would
rewrite every WorkOS call in the app. `authz/workos_http.py` is a small client for the few group endpoints; it sends the
key as a bearer token, never puts a WorkOS response body in an error or a log, and percent-encodes every id that becomes a
path segment. Everything that uses it sits behind `OrgGroups` and `ConversationAccess`, so swapping it for the SDK later
changes one module.

**Cost to know about.** WorkOS has no "which groups hold a role on this resource" call. Showing a conversation's groups, and
"Shared with me" for someone in several groups, ask WorkOS once per group (five at a time). That is why an organization
is limited to 50 groups.

## The access map

The **Access map** tab draws Organization → roles → people as a tree, with the read-only `conversation` roles below it and the
selected person's controls on the right. **Map** and **Matrix** switch between that tree and a table of which role holds which
permission; **Find a person** narrows the people shown (the counts do not change); **Technical names** shows the WorkOS slugs
instead of friendly names such as "View documents". Move someone by dragging them onto a role, with the arrow button on their
card (**Move to**), or with the role selector in the side panel: all three make the same request. A change is saved as soon as it
is chosen. Nobody can drag or move themselves, and a role the server does not mark `assignable` is not a drop target.
The conversation roles are display only on purpose.

Groups are managed on the **Groups** tab; the map does not draw them.

WorkOS resource types are configured in its dashboard and cannot be listed through the API, so the shape
(organization → conversation) is a constant in `api/access_model.py`. Roles and permissions come from WorkOS. The map is plain
HTML and CSS (no canvas library), so it works with the keyboard and a screen reader and the page needs no extra dependency.

## Things to know

* A role change or removal takes full effect when the person's session refreshes (access tokens last about five
  minutes). The screen says so.
* Removing someone from the organization does not delete the conversations they own; retention removes them later.
* Two administrators demoting each other at the same moment could leave none. The guard reads fresh data but is not a
  transaction. If it ever happens, set a role in the WorkOS dashboard.
* **Not built:** inviting new people.

## Not verified

The WorkOS calls (`update_organization_membership`, `delete_organization_membership`, `list_environment_roles`) and every
group endpoint have only been exercised against fakes and a fake HTTP server written from the documentation. The access map
(drag and drop, phone width) has not run in a real browser. On Staging, check in this order:

1. Create a group, add a member, rename, remove the member, delete the group.
2. Share a conversation with the group as `viewer`; the member can open it, a non-member cannot (`404`).
3. Remove the member from the group; their next request is `404`. Add them back; it works again with no action by the owner.
4. Give the group `editor` after `viewer`; confirm the group holds one role, not both.
5. Give someone a direct role **and** put them in a group holding another; remove the group and confirm they keep the direct one.
6. Delete a conversation shared with a group and confirm the WorkOS resource and the group's assignment on it are gone
   (`scripts/reconcile_conversation_shares.py` reports a leftover). Not confirmed: whether `cascade_delete` removes group
   assignments.
7. Whether groups are included in your WorkOS plan. A `403` or `404` on `POST /org/groups` means they are not.
