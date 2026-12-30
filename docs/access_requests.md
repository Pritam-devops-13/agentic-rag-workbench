# Roles and access requests

(`docs/` is gitignored; this file is local.) Decisions of 2026-11-03 and what is built.

## Three roles

| | Administrator | Workspace owner | Member |
|---|---|---|---|
| Where it lives | WorkOS **organization** role `admin` | WorkOS **workspace** role `project-owner` on top of org role `member` | org role `member`, plus `project-member` on each workspace |
| Invite people, change roles, remove people from the organization, create/delete workspaces, move people between workspaces | yes, directly | no | no |
| Read and edit everything (all workspaces, collections, channels, agents) | yes | no, only their workspace | no, only their workspace |
| Add/remove a person in the workspace | directly | **only by request**, an administrator approves | no |
| Ask for an agent to be created or deleted | directly | **by request** | no |
| Documents in the workspace | all | all in the workspace, manage content | read, upload, create collections |
| Chat with agents, start/ask in channels | yes | yes | yes |
| Documents and agents outside a workspace | only legacy ones, administrators move them in | none | none |

"Owner" is not an organization role: a person can own workspace A and be an ordinary member of B. Everything above is
enforced in the API (`require()` and the WorkOS-backed `ResourceBackend`), not only hidden in screens.

## The request workflow

Four kinds of request, each with a **required reason** (5 to 1000 characters):

| Kind | Asked by | Needs | When approved |
|---|---|---|---|
| `add_member` | workspace owner | the person's email (and name) | a person already in the organization gets the **member** role in that workspace; someone who is not is **invited** to the organization as `member`, and the workspace role is applied when they first sign in |
| `remove_member` | workspace owner | the person (must hold their own *member* role there, not an owner) | their own role in that workspace is ended (a role held through a group is not touched) |
| `create_agent` | workspace owner | agent name and what it should do | nothing is created by approval: the request tells an administrator what to build, and building it (`POST /agents` with `request_id` and the request's workspace) marks the request done with the agent's name and the time |
| `delete_agent` | workspace owner | the agent's name (one of the workspace's agents) | nothing is deleted by approval: the administrator deletes it (`DELETE /agents/{name}?confirm=...&request_id=...`) and the request is marked done |

Lifecycle: `pending` -> `approved` or `rejected`, decided once (two administrators acting at once: the second gets 409).
A rejection grants nothing. An approval whose effect cannot be carried out (WorkOS unavailable, invitation refused) puts
the request **back to pending** so it can be retried; a rejected request can be asked again.

Audit: every row keeps the requester (id, name, email), the decider (id, name), `created_at`, `decided_at`, the decision
note, the outcome, and the invitation id. Events are also logged (`access_request_submitted/approved/rejected/applied`).
Rows are never deleted by the app.

Pending grants: for an invited newcomer the approved role is applied the first time they load their profile
(`GET /auth/me` calls `apply_pending_grants`). Their email is verified by sign-in, so matching on it is safe. If the
invitation expires or is revoked the grant never applies; the request shows "invited, waiting for sign-in".

## API

| Route | Who |
|---|---|
| `POST /projects/{id}/access-requests` | `project:manage` on that workspace (an owner; an administrator also passes) |
| `GET /access-requests/mine` | any signed-in user; only their own rows |
| `GET /access-requests?status=` | administrators |
| `POST /access-requests/{id}/approve` and `/reject` (`{note?}`) | administrators |

Screens: **My requests** (everyone; the form appears for people who manage a workspace) and **Approvals** (administrators).

## WorkOS dashboard

* Roles `project-member` and `project-owner` (lists in docs/permission_aware_rag.md); delete `project-viewer` and
  `project-editor` once nobody holds them. Org role `admin`: all ten (`project:*`, `collection:*`, `channel:*`, `agent:run`).
* Resource type `agent` (allowed parent `project`) with the permission `agent:run`; add `agent:run` to `project-member`
  (7 permissions) and `project-owner` (10) and to the organization `admin` role. **No** agent edit permission on any
  workspace role: owners ask for agents, administrators build them. The code's `agent-runner` role is never assigned and
  needs no dashboard role.

## Workspace agents

Agents stay administrator-managed (create, add a version, promote, delete). **Creating one requires a workspace**
(`project_id` in the agent's spec, stored in each version's `agent.spec` tag; 422 without it): there are no new
organization-wide agents. The platform's built-in agents, and any agent created before this rule, have no `project_id`:
they stay runnable by every member exactly as before. A workspace agent is a WorkOS `agent` resource under its workspace, so
every member and owner of that workspace (and administrators) can see and run it, and nobody else can: for everyone else it
is "not found" in lists, detail, chat and as a hand-off target (`graphs/supervisor.py` `allowed_agents`, so delegation can
never reach an agent the asker could not open). The workspace of an agent cannot change by adding a version (409). A WorkOS
error hides workspace agents, never shows them. Code: `api/agent_access.py`, `agents/admin.py`, `agents/spec.py`.

Registry agents today use only the built-in tools (calculator, date, knowledge); they do not search the workspace's
documents, so "a workspace agent answers only from its workspace's collections" is **not** a thing that exists yet.

Linking: an agent change that names a `request_id` is refused before anything changes (and before any WorkOS call) unless
the request exists (404), is approved (409), is not already carried out (409), is of the right kind (422) and, for a
create, is for the same workspace the agent is placed in, or, for a delete, names that agent (422). The request keeps
`fulfilled_agent` and `fulfilled_at`. Without a `request_id` nothing changes from before.

## Owner view of chats (misuse check)

The platform is for work, so an owner may check that members did not misuse the workspace's agents. Deliberately narrow
(`api/chat_review_routes.py`, `persistence/chat_review.py`):

* only turns **answered by one of the workspace's agents**; never a member's other chats, nor the rest of a conversation;
* the list (`GET /projects/{id}/agent-chats`) shows who, which agent, turn count and when, **no text**;
* opening one (`GET /projects/{id}/agent-chats/{conversation}`) shows those turns and is **logged first** (`chat_review_log`:
  reviewer, member, workspace, conversation, turns shown, time). If the log cannot be written, nothing is shown (503);
* a member sees who opened their chats (`GET /chat-reviews/mine`); the owner sees the workspace's log; administrators read
  everything (`GET /org/chat-reviews`); `GET /chat-review/notice` is the sentence the chat screen shows every member;
* channels are never included. Administrators pass the same check as owners.

## Administrator monitoring (all chats)

Decided: an administrator monitors everything that goes through the app. For chats: `GET /org/chats` lists **every personal
conversation** of the organization (member, title, message count, times; channels excluded) and `GET /org/chats/{id}` reads
one in full. Opening one is **logged first** in the same `chat_review_log` (`project_id` empty = organization-wide) and
the member sees it in `GET /chat-reviews/mine`; if the log cannot be written nothing is shown (503). The listing shows titles
but not the conversation, and is not itself an opening. `GET /chat-review/notice` tells every member that administrators
can read all chats and owners their chats with the workspace's agents. Everything else an administrator needs to monitor
already reads organization-wide: documents and collections (`documents`, collection permissions), channels, agents,
requests (`GET /access-requests`), and the MLflow traces behind Observability.

## Not built / open

* **Retention and erasure** of personal chats still apply (90-day retention, a person may erase their own chats): what an
  administrator can read is what has not been erased. The review log is never erased by the app.
* **Folder watcher**: files an administrator drops in a workspace's watch folder
  (`workspaces/<tenant>/<workspace id>/watch/`) are indexed into that workspace's watch collection, so nothing lands
  outside a workspace any more (docs/folder_watch.md). Workspaces made before this have no watch collection until
  `scripts/move_documents_to_workspace.py --ensure-watch-collections --apply` is run. Still open: an administrator's API
  upload with no collection (or into General) is still accepted and lands in General (the Documents screen makes an
  administrator choose a workspace); moving a document between workspaces does not move its original in the bucket.
* An invitation that is never accepted leaves its request approved and unapplied; nothing expires it.
* Everything WorkOS-side of the new roles and the `agent` type is verified only by `scripts/verify_workos_authz.py` (steps
  23-46) after the dashboard changes; the script asks B's organization role and expects an administrator to read everything.
* An administrator reading *restricted* collections through search depends on WorkOS listing resources by an
  organization-level role under each workspace; the script's steps 24/36 check `check`, not the list. Verify that live.
