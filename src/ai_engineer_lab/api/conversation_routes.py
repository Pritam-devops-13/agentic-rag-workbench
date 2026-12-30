"""Saved chat conversations: list, read, rename, share, bookmark, and delete (docs/chat_history.md).

Adding a turn happens through ``POST /chat`` or ``POST /rag/query`` (``conversation_id`` / ``save_history``).
Personal conversations can be shared with viewers or editors (except ``documents`` conversations), administrators may
delete any conversation or read conversations via ``chat_review_routes.py``, and workspace owners may review turns
answered by their workspace's agents. The UI never touches the database directly: it comes here.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import conversation_resource
from ai_engineer_lab.api.chat_review_log import record_admin_deletion
from ai_engineer_lab.api.dependencies import (
    chat_store_dependency,
    conversation_access_dependency,
    org_directory_dependency,
    org_groups_dependency,
    settings_dependency,
)
from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.api.org_groups import OrgGroups
from ai_engineer_lab.api.pagination import decode_cursor, encode_cursor
from ai_engineer_lab.api.workos_errors import call_workos
from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz.conversation_access import ConversationAccess, Grant
from ai_engineer_lab.authz.conversation_cleanup import remove_shared_conversation
from ai_engineer_lab.authz.sync import can_sync, run_sync
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.chat_review import ChatReview
from ai_engineer_lab.persistence.chat_store import (
    DOCUMENTS,
    MAX_BOOKMARKS,
    Bookmark,
    BookmarkLimit,
    ChatStore,
    Conversation,
    StoredMessage,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["conversations"])

Store = Annotated[ChatStore, Depends(chat_store_dependency)]
Access = Annotated[ConversationAccess, Depends(conversation_access_dependency)]
Directory = Annotated[OrgDirectory, Depends(org_directory_dependency)]
Groups = Annotated[OrgGroups, Depends(org_groups_dependency)]
Config = Annotated[Settings, Depends(settings_dependency)]

# Which conversations a list shows. The chat screen lists "chat" (chat and agent runs); the Documents screen lists
# "documents". The two are kept apart: a conversation about documents never appears among the chats, and the reverse.
Kind = Annotated[
    Literal["chat", "documents"],
    Query(description="chat: chat and agent conversations (default). documents: conversations about the document library."),
]
NO_DOCUMENT_SHARING = "Conversations about documents are private to you and cannot be shared."
NOT_FOUND = "Not found."


class ConversationResponse(BaseModel):
    id: str
    title: str
    # Which API its first turn came through ("chat", "agent" or "documents"); null while it is empty. A chat conversation
    # can mix chat and agent turns (each message says which); a "documents" one holds only questions about documents and is
    # listed apart (``kind=documents``).
    origin: str | None = None
    message_count: int
    created_at: datetime
    updated_at: datetime
    # Who started it, and whether anyone besides the owner was given access (docs/conversation_sharing.md).
    owner_id: str = ""
    shared: bool = False
    # Only on a conversation someone else shared with the caller: who owns it (name and email, same organization) and what
    # the caller may do (viewer reads, editor may also continue it). None on the caller's own conversations.
    owner_name: str | None = None
    owner_email: str | None = None
    my_role: Literal["viewer", "editor"] | None = None


class MessageResponse(BaseModel):
    seq: int
    role: str
    content: str
    source: str  # "chat", "agent" or "documents": the API this turn came through
    agent: str | None = None  # which agent answered, for an agent turn
    metadata: dict[str, Any]
    created_at: datetime


class ConversationCan(BaseModel):
    """What the caller may do with this conversation. The server decides; a screen shows only what will work."""

    write: bool  # continue it through /chat
    share: bool  # add and remove the people it is shared with
    rename: bool


class ConversationDetailResponse(BaseModel):
    conversation: ConversationResponse
    can: ConversationCan
    messages: list[MessageResponse]
    # True when earlier messages exist: ask again with ``before_seq`` set to the first message's ``seq``.
    has_earlier: bool


class CreateConversationRequest(BaseModel):
    title: str = Field(default="", max_length=200)


class RenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class EraseResponse(BaseModel):
    deleted: int


def _response(conversation: Conversation) -> ConversationResponse:
    return ConversationResponse(
        id=conversation.id,
        title=conversation.title,
        origin=conversation.origin,
        message_count=conversation.message_count,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        owner_id=conversation.owner_id,
        shared=conversation.shared,
    )


def _directory_if_any(request: Request) -> Any:
    """The people directory, or None when WorkOS authentication is off: names are a convenience, never required."""
    return getattr(request.app.state, "org_directory", None)


def _shared_by_others(
    rows: list[Conversation], user: AuthenticatedUser, request: Request
) -> list[ConversationResponse]:
    """``_response`` for each row; a conversation owned by someone else also says who and what the caller may do.
    A directory failure only costs the names; a failed check leaves the role out."""
    out = [_response(c) for c in rows]
    foreign = [(c, r) for c, r in zip(rows, out, strict=True) if c.owner_id != user.user_id]
    if foreign:
        directory = _directory_if_any(request)
        named = _people(directory, user.tenant_id) if directory is not None else {}
        for conversation, response in foreign:
            owner = named.get(conversation.owner_id)
            if owner is not None:
                response.owner_name = owner.name
                response.owner_email = owner.email
            response.my_role = _my_role(user, conversation)
    return out


def _my_role(
    user: AuthenticatedUser, conversation: Conversation, can_write: bool | None = None
) -> Literal["viewer", "editor"] | None:
    if can_write is None:
        resource = Resource(
            ResourceType.CONVERSATION,
            conversation.id,
            user.tenant_id,
            conversation.owner_id,
            shared=conversation.shared,
        )
        can_write = can_sync(user, Action.CONVERSATION_WRITE, resource)
    return "editor" if can_write else "viewer"


def _message(message: StoredMessage) -> MessageResponse:
    return MessageResponse(
        seq=message.seq,
        role=message.role,
        content=message.content,
        source=message.source,
        agent=message.agent,
        metadata=message.metadata,
        created_at=message.created_at,
    )


def _workos(call: Any) -> Any:
    """Run a WorkOS call; a failure is a 503 with a retry hint and no detail (the log has the type)."""
    return call_workos(
        call,
        "Sharing is temporarily unavailable. Try again shortly.",
        log_prefix="conversation sharing call",
    )


def forget_shares(request: Request, tenant_id: str, conversation_id: str) -> None:
    """After a shared conversation is deleted, drop its WorkOS resource (and with it every share).

    Best effort: the row is already gone, so nobody can open it whatever WorkOS still holds; a leftover is found
    and removed by ``scripts/reconcile_conversation_shares.py``."""
    access = getattr(request.app.state, "conversation_access", None)
    if access is None:
        return
    groups = getattr(request.app.state, "org_groups", None)
    try:
        run_sync(remove_shared_conversation, access, groups, tenant_id, conversation_id)
    except Exception as exc:
        logger.warning("conversation share cleanup deferred: %s", type(exc).__name__)


@router.post("", response_model=ConversationResponse, status_code=201)
def create_conversation(
    body: CreateConversationRequest,
    user: Annotated[AuthenticatedUser, Depends(require(Action.CONVERSATION_CREATE))],
    store: Store,
) -> ConversationResponse:
    return _response(store.create_conversation(user.user_id, body.title))


@router.get("/page")
def conversation_page(
    user: Annotated[AuthenticatedUser, Depends(require(Action.CONVERSATION_LIST))],
    store: Store,
    request: Request,
    scope: Literal["mine", "shared"] = "mine",
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    query: Annotated[str, Query(max_length=200)] = "",
    kind: Kind = "chat",
) -> dict[str, Any]:
    context = f"conversations:{scope}:{kind}:{query}"
    before, before_id = decode_cursor(cursor, context)
    if scope == "shared" and kind == "documents":
        # Conversations about documents are never shared, so there is nothing to ask WorkOS about.
        return {"items": [], "has_more": False, "next_cursor": None}
    ids = None
    if scope == "shared":
        access = conversation_access_dependency(request)
        ids = (
            _workos(lambda: run_sync(access.shared_with, user.membership_id))
            if user.membership_id
            else []
        )
    rows = store.list_conversations(
        user.user_id,
        limit=limit + 1,
        before=before,
        before_id=before_id,
        query=query,
        shared_ids=ids,
        documents=kind == "documents",
    )
    items = rows[:limit]
    more = len(rows) > limit
    return {
        "items": _shared_by_others(items, user, request),
        "has_more": more,
        "next_cursor": encode_cursor(items[-1].updated_at, items[-1].id, context) if more else None,
    }


@router.get("", response_model=list[ConversationResponse])
def list_conversations(
    user: Annotated[AuthenticatedUser, Depends(require(Action.CONVERSATION_LIST))],
    store: Store,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: Annotated[
        datetime | None, Query(description="Page: only those last active before this time.")
    ] = None,
    scope: Annotated[
        Literal["mine", "shared"],
        Query(
            description="mine: the ones the caller owns. shared: the ones others shared with the caller."
        ),
    ] = "mine",
    kind: Kind = "chat",
) -> list[ConversationResponse]:
    """The caller's own conversations, most recently active first; ``scope=shared`` lists those shared with them."""
    if scope == "mine":
        return _shared_by_others(
            store.list_conversations(
                user.user_id, limit=limit, before=before, documents=kind == "documents"
            ),
            user,
            request,
        )
    if kind == "documents":
        return []
    access = conversation_access_dependency(request)
    if not user.membership_id:
        return []
    ids = _workos(lambda: run_sync(access.shared_with, user.membership_id))
    shared = [
        c
        for c in store.get_many(ids)
        if c.shared and c.owner_id != user.user_id and c.origin != DOCUMENTS
    ]
    if before is not None:
        shared = [c for c in shared if c.updated_at < before]
    return _shared_by_others(shared[:limit], user, request)


@router.delete("", response_model=EraseResponse)
def erase_my_conversations(
    user: Annotated[AuthenticatedUser, Depends(require(Action.CONVERSATION_ERASE_MINE))],
    store: Store,
    request: Request,
) -> EraseResponse:
    """Delete every conversation the caller owns."""
    shared = store.shared_ids(user.user_id)
    deleted = store.erase_owned_by(user.user_id)
    for conversation_id in shared:
        forget_shares(request, user.tenant_id, conversation_id)
    return EraseResponse(deleted=deleted)


@router.get("/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation(
    conversation_id: str,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_READ, resource=conversation_resource)),
    ],
    store: Store,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=400)] = 100,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
) -> ConversationDetailResponse:
    """The conversation and its newest ``limit`` messages (or those before ``before_seq``), oldest first."""
    try:
        conversation = store.get_conversation(conversation_id)
    except KeyError:
        raise HTTPException(404, NOT_FOUND) from None
    messages = store.messages(conversation_id, limit=limit, before_seq=before_seq)
    resource = Resource(
        ResourceType.CONVERSATION,
        conversation.id,
        user.tenant_id,
        conversation.owner_id,
        shared=conversation.shared,
    )
    can = ConversationCan(
        write=can_sync(user, Action.CONVERSATION_WRITE, resource),
        share=conversation.origin != DOCUMENTS and can_sync(user, Action.CONVERSATION_SHARE, resource),
        rename=can_sync(user, Action.CONVERSATION_RENAME, resource),
    )
    header = _response(conversation)
    if conversation.owner_id != user.user_id:
        directory = _directory_if_any(request)
        owner = (_people(directory, user.tenant_id) if directory is not None else {}).get(
            conversation.owner_id
        )
        if owner is not None:
            header.owner_name, header.owner_email = owner.name, owner.email
        header.my_role = _my_role(user, conversation, can.write)
    return ConversationDetailResponse(
        conversation=header,
        can=can,
        messages=[_message(m) for m in messages],
        has_earlier=bool(messages) and messages[0].seq > 1,
    )


BOOKMARK_EXCERPT_CHARS = 240


class BookmarkResponse(BaseModel):
    seq: int  # the question's place in the conversation: what the page scrolls to
    excerpt: str  # the start of the question, enough to recognise it
    created_at: datetime


def _bookmark(bookmark: Bookmark) -> BookmarkResponse:
    one_line = " ".join(bookmark.content.split())
    excerpt = (
        one_line
        if len(one_line) <= BOOKMARK_EXCERPT_CHARS
        else one_line[: BOOKMARK_EXCERPT_CHARS - 1].rstrip() + "…"
    )
    return BookmarkResponse(seq=bookmark.seq, excerpt=excerpt, created_at=bookmark.created_at)


# Bookmarks are the caller's own markers on questions of one conversation. Reading the conversation is the permission they
# need (so a colleague it was shared with may bookmark in it too), and what each person marked is theirs alone: nothing
# here reads or writes another person's, administrators included.


@router.get("/{conversation_id}/bookmarks", response_model=list[BookmarkResponse])
def list_bookmarks(
    conversation_id: str,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_READ, resource=conversation_resource)),
    ],
    store: Store,
) -> list[BookmarkResponse]:
    """The caller's bookmarked questions in this conversation, in the order they were asked."""
    return [_bookmark(b) for b in store.bookmarks(conversation_id, user.user_id)]


@router.put("/{conversation_id}/bookmarks/{seq}", response_model=BookmarkResponse)
def add_bookmark(
    conversation_id: str,
    seq: Annotated[int, Path(ge=1)],
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_READ, resource=conversation_resource)),
    ],
    store: Store,
) -> BookmarkResponse:
    """Bookmark the question at ``seq`` (again: no change). Only a question can be bookmarked, not an answer."""
    try:
        return _bookmark(store.add_bookmark(conversation_id, seq, user.user_id))
    except KeyError:
        raise HTTPException(404, "That question was not found in this conversation.") from None
    except BookmarkLimit:
        raise HTTPException(
            409,
            f"A conversation can hold {MAX_BOOKMARKS} bookmarks. Remove one to add another.",
        ) from None


@router.delete("/{conversation_id}/bookmarks/{seq}", status_code=204)
def remove_bookmark(
    conversation_id: str,
    seq: Annotated[int, Path(ge=1)],
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_READ, resource=conversation_resource)),
    ],
    store: Store,
) -> None:
    """Take the bookmark off (removing one that is not there is not an error)."""
    store.remove_bookmark(conversation_id, seq, user.user_id)


@router.patch("/{conversation_id}", response_model=ConversationResponse)
def rename_conversation(
    conversation_id: str,
    body: RenameRequest,
    _: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_RENAME, resource=conversation_resource)),
    ],
    store: Store,
) -> ConversationResponse:
    try:
        return _response(store.rename(conversation_id, body.title))
    except KeyError:
        raise HTTPException(404, NOT_FOUND) from None


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: str,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_DELETE, resource=conversation_resource)),
    ],
    store: Store,
    request: Request,
) -> None:
    try:
        conversation = store.get_conversation(conversation_id)
    except KeyError:
        raise HTTPException(404, NOT_FOUND) from None
    shared = conversation.shared
    if not store.delete(conversation_id):
        raise HTTPException(404, NOT_FOUND)
    if conversation.owner_id != user.user_id:
        # An administrator deleting someone else's chat: record the deletion after it succeeded so
        # a failed or concurrent 404 never produces a phantom entry in the owner's audit log.
        record_admin_deletion(
            ChatReview.ready(store.connection, store.tenant_id),
            user,
            conversation_id,
            conversation.owner_id,
            turns=conversation.message_count // 2,
        )
    if shared:
        forget_shares(request, user.tenant_id, conversation_id)


# ── sharing (docs/conversation_sharing.md) ───────────────────────────────────


class ShareRequest(BaseModel):
    user_id: str = Field(..., pattern=r"^[A-Za-z0-9_\-]{1,64}$")
    role: Literal["viewer", "editor"]


class SharedWithResponse(BaseModel):
    user_id: str
    name: str | None = None
    email: str | None = None
    role: Literal["viewer", "editor"]


def _people(directory: OrgDirectory, tenant_id: str) -> dict[str, Any]:
    """Names for the people on a share list. A directory failure only costs the names."""
    try:
        return {m.user_id: m for m in run_sync(directory.members, tenant_id)}
    except Exception as exc:
        logger.warning("organization members unavailable: %s", type(exc).__name__)
        return {}


def _shared_with(grant: Any, people: dict[str, Any]) -> SharedWithResponse:
    person = people.get(grant.user_id)
    return SharedWithResponse(
        user_id=grant.user_id,
        name=person.name if person else None,
        email=person.email if person else None,
        role=grant.role,
    )


def _record(
    event: str, user: AuthenticatedUser, conversation_id: str, target: str, role: str | None
) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "target_user_id": target,
                "role": role,
                "conversation_id": conversation_id,
            }
        },
    )


@router.get("/{conversation_id}/members", response_model=list[SharedWithResponse])
def list_shared_with(
    conversation_id: str,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_SHARE, resource=conversation_resource)),
    ],
    store: Store,
    access: Access,
    directory: Directory,
) -> list[SharedWithResponse]:
    """Who the owner shared this conversation with."""
    if not store.get_conversation(conversation_id).shared:
        return []
    grants = _workos(lambda: run_sync(access.grants, user.tenant_id, conversation_id))
    people = _people(directory, user.tenant_id)
    return [_shared_with(g, people) for g in grants]


@router.post("/{conversation_id}/members", response_model=SharedWithResponse)
def share_conversation(
    conversation_id: str,
    body: ShareRequest,
    request: Request,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_SHARE, resource=conversation_resource)),
    ],
    store: Store,
    access: Access,
    directory: Directory,
    settings: Config,
) -> SharedWithResponse:
    """Give a colleague access: ``viewer`` reads it, ``editor`` also continues it. Sharing again changes the role."""
    conversation = store.get_conversation(conversation_id)
    if conversation.origin == DOCUMENTS:
        raise HTTPException(422, NO_DOCUMENT_SHARING)
    if body.user_id == user.user_id:
        raise HTTPException(422, "You already own this conversation.")
    membership_id = _workos(
        lambda: run_sync(directory.membership_id_for, user.tenant_id, body.user_id)
    )
    if membership_id is None:
        raise HTTPException(422, "That person is not an active member of your organization.")
    if conversation.shared:
        current = _workos(lambda: run_sync(access.grants, user.tenant_id, conversation_id))
        groups = getattr(request.app.state, "org_groups", None)
        held = (
            _workos(
                lambda: run_sync(
                    access.group_grants, list(_org_groups(groups, user.tenant_id)), conversation_id
                )
            )
            if groups is not None
            else []
        )
        if (
            body.user_id not in {g.user_id for g in current}
            and len(current) + len(held) >= settings.conversation_max_shares
        ):
            raise HTTPException(
                409,
                f"A conversation can be shared with at most {settings.conversation_max_shares} people and groups.",
            )
    # Order matters: the resource exists, then the row remembers it (cleanup depends on that), then the role.
    _workos(
        lambda: run_sync(
            access.ensure_resource, user.tenant_id, conversation_id, conversation.title
        )
    )
    store.mark_shared(conversation_id)
    _workos(lambda: run_sync(access.assign, membership_id, conversation_id, body.role))
    _record("conversation_shared", user, conversation_id, body.user_id, body.role)
    people = _people(directory, user.tenant_id)
    return _shared_with(Grant(body.user_id, membership_id, body.role), people)


@router.delete("/{conversation_id}/members/{user_id}", status_code=204)
def unshare_conversation(
    conversation_id: str,
    user_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")],
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_SHARE, resource=conversation_resource)),
    ],
    store: Store,
    access: Access,
) -> None:
    """Take a person's access away. It applies to their next request."""
    if not store.get_conversation(conversation_id).shared:
        raise HTTPException(404, NOT_FOUND)
    grants = _workos(lambda: run_sync(access.grants, user.tenant_id, conversation_id))
    match = next((g for g in grants if g.user_id == user_id), None)
    if match is None:
        raise HTTPException(404, NOT_FOUND)
    _workos(lambda: run_sync(access.unassign, match.membership_id, conversation_id))
    _record("conversation_unshared", user, conversation_id, user_id, None)


# ── sharing with a group ─────────────────────────────────────────────────────
# A group's role on a conversation is a WorkOS role assignment on the group, so every member holds it for as long as
# they are in the group, and leaving the group takes it away. Nothing about group members is stored here.


class GroupShareRequest(BaseModel):
    group_id: str = Field(..., pattern=r"^group_[A-Za-z0-9]{1,64}$")
    role: Literal["viewer", "editor"]


class GroupShareResponse(BaseModel):
    group_id: str
    name: str | None = None
    role: Literal["viewer", "editor"]


GroupIdPath = Annotated[str, Path(pattern=r"^group_[A-Za-z0-9]{1,64}$")]


def _record_group_share(
    event: str, user: AuthenticatedUser, conversation_id: str, group_id: str, role: str | None
) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "group_id": group_id,
                "role": role,
                "conversation_id": conversation_id,
            }
        },
    )


def _org_groups(groups: OrgGroups, tenant_id: str) -> dict[str, Any]:
    """The organization's groups by id. Only these may be shared with: another organization's id is refused."""
    found = _workos(lambda: run_sync(groups.groups, tenant_id))
    return {g.id: g for g in found}


@router.get("/{conversation_id}/groups", response_model=list[GroupShareResponse])
def list_shared_with_groups(
    conversation_id: str,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_SHARE, resource=conversation_resource)),
    ],
    store: Store,
    access: Access,
    groups: Groups,
) -> list[GroupShareResponse]:
    """The groups the owner shared this conversation with."""
    if not store.get_conversation(conversation_id).shared:
        return []
    known = _org_groups(groups, user.tenant_id)
    grants = _workos(lambda: run_sync(access.group_grants, list(known), conversation_id))
    return [
        GroupShareResponse(group_id=g.group_id, name=known[g.group_id].name, role=g.role)
        for g in grants
    ]


@router.post("/{conversation_id}/groups", response_model=GroupShareResponse)
def share_with_group(
    conversation_id: str,
    body: GroupShareRequest,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_SHARE, resource=conversation_resource)),
    ],
    store: Store,
    access: Access,
    groups: Groups,
    settings: Config,
) -> GroupShareResponse:
    """Give every member of a group access: ``viewer`` reads, ``editor`` also continues. Sharing again changes the role."""
    conversation = store.get_conversation(conversation_id)
    if conversation.origin == DOCUMENTS:
        raise HTTPException(422, NO_DOCUMENT_SHARING)
    known = _org_groups(groups, user.tenant_id)
    group = known.get(body.group_id)
    if group is None:
        raise HTTPException(422, "That group does not exist in your organization.")
    if conversation.shared:
        people = _workos(lambda: run_sync(access.grants, user.tenant_id, conversation_id))
        held = _workos(lambda: run_sync(access.group_grants, list(known), conversation_id))
        if (
            body.group_id not in {g.group_id for g in held}
            and len(people) + len(held) >= settings.conversation_max_shares
        ):
            raise HTTPException(
                409,
                f"A conversation can be shared with at most {settings.conversation_max_shares} people and groups.",
            )
    # Same order as sharing with a person: the resource exists, the row remembers it, then the role.
    _workos(
        lambda: run_sync(
            access.ensure_resource, user.tenant_id, conversation_id, conversation.title
        )
    )
    store.mark_shared(conversation_id)
    _workos(lambda: run_sync(access.assign_group, body.group_id, conversation_id, body.role))
    _record_group_share(
        "conversation_shared_group", user, conversation_id, body.group_id, body.role
    )
    return GroupShareResponse(group_id=body.group_id, name=group.name, role=body.role)


@router.delete("/{conversation_id}/groups/{group_id}", status_code=204)
def unshare_with_group(
    conversation_id: str,
    group_id: GroupIdPath,
    user: Annotated[
        AuthenticatedUser,
        Depends(require(Action.CONVERSATION_SHARE, resource=conversation_resource)),
    ],
    store: Store,
    access: Access,
    groups: Groups,
) -> None:
    """Take a group's access away. Members who also hold a role of their own keep it."""
    if not store.get_conversation(conversation_id).shared:
        raise HTTPException(404, NOT_FOUND)
    if group_id not in _org_groups(groups, user.tenant_id):
        raise HTTPException(404, NOT_FOUND)
    if _workos(lambda: run_sync(access.group_role, group_id, conversation_id)) is None:
        raise HTTPException(404, NOT_FOUND)
    _workos(lambda: run_sync(access.unassign_group, group_id, conversation_id))
    _record_group_share("conversation_unshared_group", user, conversation_id, group_id, None)
