# Sharing a saved conversation with colleagues

A saved conversation (docs/chat_history.md) is private to its owner, administrators included. The owner can give named
people in the **same organization** access, and take it away again. The decision is made by WorkOS fine-grained
authorization (resource roles); everything else in the application stays on the role table.

## What a share allows

| Access | Read it | Continue it through `/chat` and `/chat/agent` | Rename, delete, share it on |
|---|---|---|---|
| Owner | yes | yes | yes |
| Editor | yes | yes (their turns are stored under their own user id) | no |
| Viewer | yes | no | no |
| Anyone else, administrators included | no (`404`) | no | no (an administrator may still delete, as before) |

## How it works

* **The owner is a column in PostgreSQL** (`chat_conversations.owner_id`) and never depends on WorkOS. A WorkOS outage
  cannot lock an owner out; it can only stop a guest from getting in.
* **A share is a WorkOS resource role.** The first time a conversation is shared it becomes a WorkOS resource (type
  `conversation`, external id = the conversation id) and the person's organization membership is given
  `conversation-viewer` or `conversation-editor` on it. `chat_conversations.shared_at` records that it has a resource.
* **Nothing is cached.** Every check by a guest asks WorkOS, so removing a person applies to their next request. A
  conversation that was never shared is not looked up at all.
* **Fail closed, and quiet.** A WorkOS error or timeout denies, and answers `404` like any conversation that is not
  yours, so an outage does not reveal which ids are real. The log line says what failed.
* **Same organization only.** The person must be an active member of the sharer's organization (checked against WorkOS
  when sharing), the conversation row is read under the sharer's organization, and the seam refuses another
  organization's resource before any backend is asked.

## WorkOS setup (once per environment, in the dashboard)

1. **Resource type**: slug `conversation`.
2. **Permissions**: `conversation:read` and `conversation:write`.
3. **Roles** (environment roles for the `conversation` resource type):
   `conversation-viewer` with `conversation:read`; `conversation-editor` with `conversation:read` and `conversation:write`.
4. Set `CONVERSATION_SHARING_ENABLED=true` (needs `AUTH_ENABLED=true`) and rebuild `api` and `api-2`.

Until step 4 the share routes answer `503 Sharing conversations is not enabled`, and nothing changes for anyone.

## API

| Method and path | Who | What it does |
|---|---|---|
| `POST /conversations/{id}/members` `{"user_id", "role": "viewer"\|"editor"}` | owner | Share, or change the role. `422` for yourself or a person who is not an active member; `409` past `CONVERSATION_MAX_SHARES` |
| `GET /conversations/{id}/members` | owner | Who it is shared with: user id, name, email, role |
| `DELETE /conversations/{id}/members/{user_id}` | owner | Take the access away |
| `POST /conversations/{id}/groups` `{"group_id", "role"}` | owner | Share with every member of a WorkOS group in my organization (`422` for any other group). Counts toward `CONVERSATION_MAX_SHARES` together with people |
| `GET /conversations/{id}/groups` | owner | The groups it is shared with, with their role |
| `DELETE /conversations/{id}/groups/{group_id}` | owner | Take the group's access away. Members who were also shared with directly keep that |
| `GET /conversations?scope=shared` | anyone | The conversations others shared with me, directly or through a group. `scope=mine` (default) is unchanged |
| `GET /org/members` | any member | The people of **my** organization (the token's, never a parameter): user id, name, email. Administrators also see roles. Cached for a minute. Changing roles and removing people is in [access_admin.md](access_admin.md) |

Every conversation response now carries `owner_id` and `shared`. Every share and unshare is logged
(`conversation_shared`, `conversation_unshared`) with actor, target, role and conversation id.

## What a guest sees

A guest reads the same text the owner stored. Stored text is not redacted unless `CHAT_HISTORY_REDACT_STORED` is on,
and each message's `metadata` (token counts, model, trace and run ids) is returned as stored. Sharing is therefore a
decision about the owner's whole conversation, including turns added later. Each stored turn says which user asked it.

## Deleting, retention and leftovers

Deleting a shared conversation (or erasing mine) removes the row first and then the WorkOS resource, which clears its
role assignments. The idle-expiry purge removes rows only. A leftover resource is harmless (the row is gone, so nobody
can open it) but it is clutter. Find and remove it per organization:

```bash
python scripts/reconcile_conversation_shares.py --tenant org_01ABC            # report only
python scripts/reconcile_conversation_shares.py --tenant org_01ABC --apply    # remove leftovers
```

It also reports a conversation marked shared whose WorkOS resource is gone (its shares are lost; share it again).

## Checking it against a real WorkOS environment

The unit tests use a fake WorkOS. Before relying on removal being immediate, in a staging environment: share a
conversation with a colleague, open it as them, remove them, and open it again (it must be `404`); then delete the
conversation and confirm the WorkOS resource is gone. If a removal is not seen on the very next request, the check has
a consistency delay that this design does not hide.

## Not built

A screen for any of this (the Chat page does not list saved conversations yet), sharing documents or jobs, making
conversations visible to administrators, transferring ownership.
