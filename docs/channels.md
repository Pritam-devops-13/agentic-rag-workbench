# Channels: a shared conversation inside a workspace

A channel is where the people of a workspace ask questions of the workspace's documents together. It is **not a chat between
people**: every message is a question put to the documents, answered with citations, and kept in the channel so the others
can read it. (`docs/` is gitignored; this file is local.)

## Who is in a channel

Everyone with a role on the workspace, directly or through a group, and nobody else. There is no membership list to keep:
adding a person to the workspace (an administrator's action) puts them in all its channels, and removing them takes them
out on their next request. Chats stay personal; a channel is the only shared conversation a workspace has.

| Action | Needs |
|---|---|
| See the workspace's channels, read one | `channel:read` (every workspace role) |
| Ask a question | `channel:post` (every workspace role, viewers included) |
| Start a channel | `project:edit` on the workspace (editor, owner) |
| Rename or delete one | `channel:manage` (workspace owner) |

A person who cannot read a channel gets "not found" for it, so its existence is not revealed.

**Why a channel permission and not just the workspace's.** An administrator holds `project:read` organization-wide so they can
see workspaces. If reading a channel were `project:read`, every administrator would read every team's conversations, which
is exactly what the access model avoids. So `channel:read` exists, the workspace roles carry it, and no organization role does.

## What the answers draw on

Only the collections **inside the workspace** that the asker may read. Not the default collection, not the open collections of
the organization, not another workspace's, not restricted collections elsewhere that the asker happens to be able to read.
The answer is read by everyone in the channel, so it must never use the asker's wider access. If the workspace has nothing the
asker may read, asking answers 409. If WorkOS cannot answer, only the workspace's open collections remain (fail closed).

The citations (file, location, document, version, page) are stored with the answer; excerpts are not.

## How it is stored

The same two tables as personal chats, with `chat_conversations.project_id` set. A channel is invisible to the personal
conversation routes: `ChatStore.get_conversation` does not find it, listings leave it out, so no route written for a personal
conversation can reach one. Each question row records who asked (`user_id`, `user_email`); the transcript shows the address.

* **Erasure** ("erase my data") deletes a person's personal conversations. Channels belong to the workspace and stay, but their
  questions lose the author and a channel they created loses its creator (`owner_id = 'erased'`).
* **Retention:** channels are not expired for being idle (their workspace owns them); a workspace owner deletes one. A channel
  holds at most `CHAT_HISTORY_MAX_MESSAGES` messages (400 by default: 200 questions); then it answers 409 "start a new channel".
* A workspace that still has channels cannot be deleted.

## What to set up in WorkOS (Dashboard)

1. Resource type `channel`, allowed parent: `project`. Permissions `channel:read`, `channel:post`, `channel:manage`.
2. Add `channel:read` and `channel:post` to the roles `project-viewer`, `project-editor`, `project-owner`, and `channel:manage` to
   `project-owner`. (Slugs of permissions cannot be changed; check the spelling.)
3. Nobody is ever given a role *on a channel*, so no `channel-*` roles are needed. If the Dashboard insists on a role for a type,
   create `channel-reader`, `channel-poster`, `channel-owner` and leave them unassigned.
4. Do not add any `channel:` permission to the organization `admin` role.

`python scripts/verify_workos_authz.py --org org_...` checks it (steps 35-41): creation under a workspace, no role refused,
workspace viewer reads and posts, viewer cannot manage, owner manages, listing, and removal taking effect at once.

## API

| | |
|---|---|
| `POST /projects/{id}/channels` | start a channel `{title}` |
| `GET /projects/{id}/channels` | the channels of the workspace the caller is in |
| `GET /channels/{id}` | transcript and `can`; `?after_seq=` for only what is new, `?before_seq=` for older |
| `POST /channels/{id}/ask` | `{question, top_k?, model?}`: answer, citations, `history_saved` |
| `PATCH /channels/{id}` / `DELETE /channels/{id}` | rename / delete (the WorkOS resource goes first) |

## Not verified or not built

* WorkOS-side behaviour is verified live (script steps 35-41, 2026-11-03). Not yet tried: two people in a browser at `/app/channels`.
* The model sees each question alone: a channel keeps the transcript for people, but earlier turns are not sent to the model
  (as `/rag/query` has never done). Follow-up questions have to stand on their own.
* No live updates: a screen polls with `after_seq`.
* A turn is saved with `source = 'chat'` (the column's check constraint allows only `chat` and `agent`); `metadata.channel = true`
  tells them apart in usage queries.
* Token usage of channel answers is counted by the token budget, but the answer row has no token columns.
