"""The closed vocabulary of actions and resource types the seam understands.

Every permission check names an ``Action``. Anything not listed here is
denied by ``authorize()`` (default-deny), so a typo in a call site can never
silently turn into an allow.
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType


class ResourceType(StrEnum):
    DOCUMENT = "document"
    HITL_THREAD = "hitl_thread"
    BUDGET = "budget"
    JOB = "job"
    CONVERSATION = "conversation"
    PROJECT = "project"  # a workspace (docs/permission_aware_rag.md)
    COLLECTION = "collection"  # a set of documents that is readable by everyone or only by those given access
    CHANNEL = "channel"  # a shared conversation inside a workspace (docs/channels.md)
    AGENT = "agent"  # a registry agent placed in a workspace (agents/spec.py ``project_id``)


class Action(StrEnum):
    CHAT_CREATE = "chat:create"
    AGENT_RUN = "agent:run"
    PROMPT_RUN = "prompt:run"
    # Agents defined in the MLflow registry (docs: src/ai_engineer_lab/agents). Everyone may list the agents they can run;
    # only administrators create one, add a version, or promote a version to production.
    AGENT_READ = "agent:read"
    AGENT_MANAGE = "agent:manage"
    # Running ONE agent that an administrator placed in a workspace: WorkOS says yes to everyone with a role on that
    # workspace (the roles carry ``agent:run`` down to it). An agent in no workspace is run under ``AGENT_RUN`` alone.
    AGENT_USE = "agent:use"
    # Prompt templates in the MLflow registry (src/ai_engineer_lab/prompts/admin.py). Everyone may read the templates they can
    # use; only administrators write a template, add a version, promote one to production, or delete one.
    PROMPT_READ = "prompt:read"
    PROMPT_MANAGE = "prompt:manage"
    # Using an agent tool that sends text to a third party or spends money (graphs/tools.py ``Tool.requires``). The agent's
    # own permission is not enough: an organization can take web search away from a role and its agents still answer, they just
    # are not offered it. Held by every role today, so nothing changed when it was added; it is the switch to flip.
    TOOL_WEB_SEARCH = "tool:web_search"

    DOCUMENT_UPLOAD = "document:upload"
    DOCUMENT_READ = "document:read"
    DOCUMENT_QUERY = "document:query"
    DOCUMENT_DELETE = "document:delete"
    # Versioned documents (docs/document_versioning.md). Uploading a file whose name already exists makes a new
    # version of that document, which changes what the agent answers: it needs DOCUMENT_UPDATE on it.
    DOCUMENT_UPDATE = "document:update"
    DOCUMENT_PUBLISH = "document:publish"  # publish a draft, roll back, preview a draft in a query
    DOCUMENT_HISTORY_READ = "document:history_read"  # versions, diffs, originals, the change ledger
    DOCUMENT_PURGE = "document:purge"  # erase a document and all its history

    # Background jobs (src/ai_engineer_lab/api/job_routes.py). Creating one also requires the action of its type (an evaluation
    # needs EVAL_RUN): JOB_CREATE alone lets nobody start anything.
    JOB_CREATE = "job:create"
    JOB_LIST = "job:list"  # the endpoint; what it returns is filtered by JOB_READ
    JOB_READ = "job:read"
    JOB_CANCEL = "job:cancel"
    JOB_REPLAY = "job:replay"  # run a failed job again: an operator's decision

    EVAL_RUN = "eval:run"
    EVAL_FEEDBACK = "eval:feedback"
    EVAL_DATASET_SYNC = "eval:dataset_sync"

    # Saved chat conversations (docs/chat_history.md). Private to their owner unless shared with named colleagues:
    # reading and writing are OWN for everyone, administrators included; an administrator may delete any
    # (compliance requests) but not read it.
    CONVERSATION_CREATE = "conversation:create"
    CONVERSATION_LIST = "conversation:list"  # the endpoint; it only ever lists the caller's own
    CONVERSATION_READ = "conversation:read"
    CONVERSATION_WRITE = "conversation:write"  # rename, and add a turn through /chat
    CONVERSATION_DELETE = "conversation:delete"
    CONVERSATION_ERASE_MINE = "conversation:erase_mine"  # delete every conversation the caller owns
    # Sharing (docs/conversation_sharing.md). Both are the owner's alone: an editor may continue a shared conversation
    # (CONVERSATION_WRITE) but cannot rename it, and nobody but the owner decides who else can see it.
    CONVERSATION_RENAME = "conversation:rename"
    CONVERSATION_SHARE = "conversation:share"  # add, list and remove the people it is shared with

    # The people of the caller's own organization, for pickers. Never another organization's.
    ORG_MEMBERS_READ = "org:members_read"
    # Administrators only (docs/access_admin.md): change a person's organization role, remove them, and read the
    # access model (roles, permissions, counts) that the "People & access" canvas draws.
    ORG_MEMBERS_MANAGE = "org:members_manage"
    ORG_MODEL_READ = "org:model_read"
    # Groups (AuthKit Groups in WorkOS): everyone may list their organization's groups to share with one; only
    # administrators create, rename, delete them and change who is in them.
    ORG_GROUPS_READ = "org:groups_read"
    ORG_GROUPS_MANAGE = "org:groups_manage"
    # Administrators only: invite people to the organization with a role, see the invitations still open, resend or
    # revoke one. An invitation can grant the administrator role, so it is the same power as changing a role.
    ORG_INVITES_MANAGE = "org:invites_manage"
    # Administrators only: how many tokens the organization spent, per workspace, per person and per model, from the
    # usage ledger (docs/usage_ledger.md). Counts, never what was asked or answered.
    ORG_USAGE_READ = "org:usage_read"
    # Administrators only: read the organization's budget and spend, and split the monthly budget the platform set into
    # shares for the workspaces (docs/limits.md). They cannot change the budget itself, only how it is divided.
    ORG_BUDGET_MANAGE = "org:budget_manage"
    # Requests a workspace owner makes of an administrator (add or remove a person, ask for an agent;
    # docs/access_requests.md). Anyone may list their own; only administrators see all of them and decide. Submitting one
    # is ``PROJECT_MANAGE`` on the workspace (WorkOS says who is an owner), so it has no entry here.
    ACCESS_REQUEST_MINE = "access_request:mine"
    ACCESS_REQUEST_DECIDE = "access_request:decide"

    # Workspaces and collections (docs/permission_aware_rag.md). Creating one is the role table's decision (administrators);
    # everything on an existing one is WorkOS's: a role assignment on that resource, or on the workspace above it.
    PROJECT_CREATE = "project:create"
    PROJECT_LIST = "project:list"  # the endpoint; what it returns is filtered by PROJECT_READ
    PROJECT_READ = "project:read"  # see the workspace and who is in it
    PROJECT_EDIT = "project:edit"  # create collections (and later agents) inside it
    PROJECT_MANAGE = "project:manage"  # rename, delete, and see who is in it
    # Putting people and groups in a workspace, changing their role there, or taking them out. Administrators only (the
    # role table, not WorkOS): moving people between workspaces is an organization-level decision, so a workspace owner
    # sees who is in theirs but cannot change it.
    PROJECT_MEMBERS_MANAGE = "project:members_manage"
    COLLECTION_CREATE = "collection:create"
    COLLECTION_LIST = (
        "collection:list"  # the endpoint; what it returns is filtered by COLLECTION_READ
    )
    COLLECTION_READ = "collection:read"
    COLLECTION_WRITE = "collection:write"  # upload into it, replace and delete its documents
    COLLECTION_MANAGE = (
        "collection:manage"  # rename, move, publish, purge, and delete (audience follows workspace)
    )
    # Channels: shared conversations inside a workspace, in which every member of the workspace asks questions of its
    # documents. Creating one is ``PROJECT_EDIT`` on the workspace; everything on an existing one is WorkOS's answer on
    # the channel (the workspace's roles carry the channel permissions down to it).
    CHANNEL_LIST = "channel:list"  # the endpoint; what it returns is filtered by CHANNEL_READ
    CHANNEL_READ = "channel:read"  # read the conversation
    CHANNEL_ASK = "channel:ask"  # put a question to the workspace's documents
    CHANNEL_MANAGE = "channel:manage"  # rename and delete
    # Administrators only: who holds which role on which workspace and collection (the access matrix).
    ORG_ACCESS_READ = "org:access_read"

    BUDGET_READ = "budget:read"

    HITL_PROPOSE = "hitl:propose"
    HITL_APPROVE = "hitl:approve"
    HITL_REWIND = "hitl:rewind"
    HITL_READ = "hitl:read"
    HITL_DELETE = "hitl:delete"  # removing one's own run: owner-only for everyone, like approving it
    # The ledger of approval threads (docs/hitl_time_travel.md). Everyone lists their own; an administrator may list
    # (and read) the organization's, but acts only on their own: approving and rewinding are owner-only for everyone.
    HITL_LIST = "hitl:list"
    HITL_LIST_ALL = "hitl:list_all"

    SLO_READ = "slo:read"


# Actions that operate on one specific existing resource. ``authorize()``
# requires a ``Resource`` of exactly this type for them; the FastAPI adapter
# refuses to build a route dependency for them without a resource loader.
# Actions absent from this map are tenant-level (list, create, query, ...).
ACTION_RESOURCE_TYPE: MappingProxyType[Action, ResourceType] = MappingProxyType(
    {
        Action.DOCUMENT_DELETE: ResourceType.DOCUMENT,
        Action.DOCUMENT_UPDATE: ResourceType.DOCUMENT,
        Action.DOCUMENT_PUBLISH: ResourceType.DOCUMENT,
        Action.DOCUMENT_HISTORY_READ: ResourceType.DOCUMENT,
        Action.DOCUMENT_PURGE: ResourceType.DOCUMENT,
        Action.JOB_READ: ResourceType.JOB,
        Action.JOB_CANCEL: ResourceType.JOB,
        Action.JOB_REPLAY: ResourceType.JOB,
        Action.CONVERSATION_READ: ResourceType.CONVERSATION,
        Action.CONVERSATION_WRITE: ResourceType.CONVERSATION,
        Action.CONVERSATION_DELETE: ResourceType.CONVERSATION,
        Action.CONVERSATION_RENAME: ResourceType.CONVERSATION,
        Action.CONVERSATION_SHARE: ResourceType.CONVERSATION,
        Action.PROJECT_READ: ResourceType.PROJECT,
        Action.PROJECT_EDIT: ResourceType.PROJECT,
        Action.PROJECT_MANAGE: ResourceType.PROJECT,
        Action.COLLECTION_READ: ResourceType.COLLECTION,
        Action.COLLECTION_WRITE: ResourceType.COLLECTION,
        Action.COLLECTION_MANAGE: ResourceType.COLLECTION,
        Action.CHANNEL_READ: ResourceType.CHANNEL,
        Action.CHANNEL_ASK: ResourceType.CHANNEL,
        Action.CHANNEL_MANAGE: ResourceType.CHANNEL,
        Action.AGENT_USE: ResourceType.AGENT,
        Action.BUDGET_READ: ResourceType.BUDGET,
        Action.HITL_APPROVE: ResourceType.HITL_THREAD,
        Action.HITL_REWIND: ResourceType.HITL_THREAD,
        Action.HITL_READ: ResourceType.HITL_THREAD,
        Action.HITL_DELETE: ResourceType.HITL_THREAD,
    }
)
