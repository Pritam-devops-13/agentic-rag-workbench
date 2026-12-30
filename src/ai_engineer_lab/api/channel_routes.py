"""Channels: a shared conversation inside a workspace, in which its members ask questions of its documents.

A channel is a conversation row (``project_id`` set; the same tables personal chats use) plus a WorkOS resource of type
``channel`` under its workspace. Nobody is given a role on a channel: the workspace's roles carry the channel
permissions down to it, so everyone with a role on the workspace (directly or through a group) is in all its channels.
That is also why the permission is a channel one and not the workspace's: an administrator holds ``project:read``
organization-wide and must not thereby read a team's conversations.

It is not a chat between people. Every message is a question put to the documents of the workspace, answered with
citations, and kept in the channel for the others to read.

What the answers draw on is decided here and nowhere else: only the collections inside the workspace that the *asker*
may read (``workspace_store``). The answer is read by everyone in the channel, so it never uses the asker's wider access.

Channels are not personal conversations: ``ChatStore.get_conversation`` does not find them, so no route written for a
personal conversation can reach one. They do not expire by idleness (their workspace owns them); a workspace owner
deletes one.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from openai import OpenAI
from pydantic import BaseModel, Field

from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import channel_resource
from ai_engineer_lab.api.collection_access import workspace_store
from ai_engineer_lab.api.dependencies import (
    budget_tracker_dependency,
    channel_access_dependency,
    chat_store_dependency,
    llm_client_dependency,
    tenant_document_store_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.document_routes import (
    RagCitation,
    RagQueryRequest,
    answer_question,
)
from ai_engineer_lab.api.limits_enforcement import model_settings_dependency
from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz.resource_access import ResourceAccess
from ai_engineer_lab.authz.sync import authorize_sync, can_sync, run_sync
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.chat_store import ChatStore, Conversation, StoredMessage
from ai_engineer_lab.rag.tenant_store import ProjectNotFound, TenantPgVectorStore

logger = logging.getLogger(__name__)

router = APIRouter(tags=["channels"])

Chat = Annotated[ChatStore, Depends(chat_store_dependency)]
Docs = Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)]
Access = Annotated[ResourceAccess, Depends(channel_access_dependency)]

READ = "channel:read"
MAX_CITATIONS = 20


class ChannelCan(BaseModel):
    ask: bool
    manage: bool


class ChannelResponse(BaseModel):
    id: str
    project_id: str
    title: str
    message_count: int
    created_at: datetime
    updated_at: datetime
    can: ChannelCan | None = None


class CreateChannelRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)


class RenameChannelRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)


class ChannelMessage(BaseModel):
    seq: int
    role: str
    content: str
    created_at: datetime
    # The person who asked (on a question); an answer has none. Nothing but their address: names live in the directory.
    author_email: str | None = None
    model: str | None = None
    citations: list[dict[str, Any]] = []


class ChannelDetail(BaseModel):
    channel: ChannelResponse
    messages: list[ChannelMessage]
    # True when there are older messages than the first one returned.
    has_more: bool = False


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    model: str | None = None


class AskResponse(BaseModel):
    answer: str
    model: str
    citations: list[RagCitation]
    collections_searched: int | None = None
    guardrails: dict[str, object] | None = None
    trace_id: str | None = None
    # False when the answer could not be saved in the channel: the asker has it, the others will not.
    history_saved: bool = True
    question_seq: int | None = None
    answer_seq: int | None = None


def _record(event: str, user: AuthenticatedUser, channel_id: str, **fields: Any) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "channel_id": channel_id,
                **fields,
            }
        },
    )


def _response(channel: Conversation, can: ChannelCan | None = None) -> ChannelResponse:
    assert channel.project_id is not None
    return ChannelResponse(
        id=channel.id,
        project_id=channel.project_id,
        title=channel.title,
        message_count=channel.message_count,
        created_at=channel.created_at,
        updated_at=channel.updated_at,
        can=can,
    )


def _message(stored: StoredMessage) -> ChannelMessage:
    citations = stored.metadata.get("citations")
    return ChannelMessage(
        seq=stored.seq,
        role=stored.role,
        content=stored.content,
        created_at=stored.created_at,
        author_email=stored.author_email if stored.role == "user" else None,
        model=stored.metadata.get("model") if stored.role == "assistant" else None,
        citations=citations if isinstance(citations, list) else [],
    )


def _known_project(docs: TenantPgVectorStore, project_id: str) -> None:
    try:
        docs.get_project(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "Not found.") from None


# ── the channels of a workspace ──────────────────────────────────────────────


@router.post("/projects/{project_id}/channels", response_model=ChannelResponse, status_code=201)
def create_channel(
    project_id: str,
    body: CreateChannelRequest,
    user: Annotated[AuthenticatedUser, Depends(require(Action.CHANNEL_LIST))],
    docs: Docs,
    chat: Chat,
    access: Access,
) -> ChannelResponse:
    """Start a channel in a workspace. It takes the right to edit the workspace, as creating a collection does."""
    _known_project(docs, project_id)
    authorize_sync(
        user,
        Action.PROJECT_EDIT,
        Resource(ResourceType.PROJECT, project_id, user.tenant_id, shared=True),
    )
    channel = chat.create_conversation(user.user_id, body.title, project_id=project_id)
    try:
        members.workos(
            lambda: run_sync(
                access.ensure_resource,
                user.tenant_id,
                channel.id,
                channel.title,
                ("project", project_id),
            ),
            "Channels",
        )
    except HTTPException:
        # A row without its WorkOS resource would be a channel nobody could open: take it back.
        try:
            chat.delete(channel.id)
        except Exception as exc:
            logger.warning("channel rollback failed: %s", type(exc).__name__)
        raise
    _record("channel_created", user, channel.id, project_id=project_id)
    return _response(channel, ChannelCan(ask=True, manage=can_manage(user, channel.id)))


def can_manage(user: AuthenticatedUser, channel_id: str) -> bool:
    return can_sync(
        user,
        Action.CHANNEL_MANAGE,
        Resource(ResourceType.CHANNEL, channel_id, user.tenant_id, shared=True),
    )


@router.get("/projects/{project_id}/channels", response_model=list[ChannelResponse])
def list_channels(
    project_id: str,
    user: Annotated[AuthenticatedUser, Depends(require(Action.CHANNEL_LIST))],
    docs: Docs,
    chat: Chat,
    access: Access,
) -> list[ChannelResponse]:
    """The channels of a workspace that the caller is in. Someone who holds no role on the workspace gets none."""
    _known_project(docs, project_id)
    if not user.membership_id:
        return []
    membership = user.membership_id
    readable = set(
        members.workos(
            lambda: run_sync(access.readable_ids, membership, READ, ("project", project_id)),
            "Channels",
        )
    )
    return [_response(c) for c in chat.list_channels(project_id) if c.id in readable]


# ── one channel ──────────────────────────────────────────────────────────────


@router.get("/channels/{channel_id}", response_model=ChannelDetail)
def read_channel(
    channel_id: str,
    resource: Annotated[Resource, Depends(channel_resource)],
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.CHANNEL_READ, resource=channel_resource))
    ],
    chat: Chat,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
    after_seq: Annotated[int | None, Query(ge=0)] = None,
) -> ChannelDetail:
    """The conversation: the newest ``limit`` messages, older ones with ``before_seq``, and with ``after_seq`` only
    what is newer (what a screen that is already open asks for to catch up)."""
    channel = chat.get_channel(channel_id)
    if after_seq is not None:
        stored = chat.messages_after(channel_id, after_seq, limit=limit)
        more = False
    else:
        stored = chat.messages(channel_id, limit=limit + 1, before_seq=before_seq)
        more = len(stored) > limit
        stored = stored[-limit:]
    can = ChannelCan(
        ask=can_sync(user, Action.CHANNEL_ASK, resource),
        manage=can_sync(user, Action.CHANNEL_MANAGE, resource),
    )
    return ChannelDetail(
        channel=_response(channel, can), messages=[_message(m) for m in stored], has_more=more
    )


@router.patch("/channels/{channel_id}", response_model=ChannelResponse)
def rename_channel(
    channel_id: str,
    body: RenameChannelRequest,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.CHANNEL_MANAGE, resource=channel_resource))
    ],
    chat: Chat,
) -> ChannelResponse:
    renamed = chat.rename(channel_id, body.title)
    _record("channel_renamed", user, channel_id)
    return _response(renamed)


@router.delete("/channels/{channel_id}", status_code=204)
def delete_channel(
    channel_id: str,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.CHANNEL_MANAGE, resource=channel_resource))
    ],
    chat: Chat,
    access: Access,
) -> None:
    """Delete the channel and everything said in it. The WorkOS resource goes first: if the database delete then fails,
    restore the resource so the channel is not stranded."""
    channel = chat.get_conversation(channel_id)
    members.workos(lambda: run_sync(access.delete_resource, user.tenant_id, channel_id), "Channels")
    try:
        chat.delete(channel_id)
    except BaseException:
        if channel.project_id:
            try:
                run_sync(
                    access.ensure_resource,
                    user.tenant_id,
                    channel_id,
                    channel.title,
                    ("project", channel.project_id),
                )
            except Exception as exc:
                logger.warning("channel WorkOS restore failed: %s", type(exc).__name__)
        raise
    _record("channel_deleted", user, channel_id)


# ── asking ───────────────────────────────────────────────────────────────────


@router.post("/channels/{channel_id}/ask", response_model=AskResponse)
def ask_channel(
    channel_id: str,
    body: AskRequest,
    request: Request,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.CHANNEL_ASK, resource=channel_resource))
    ],
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    docs: Docs,
    chat: Chat,
    settings: Annotated[Settings, Depends(model_settings_dependency)],
    llm_client: Annotated[OpenAI, Depends(llm_client_dependency)],
    tracker: Annotated[Any, Depends(budget_tracker_dependency)],
) -> AskResponse:
    """Put a question to the documents of the channel's workspace and keep question and answer in the channel.

    The documents searched are those inside the workspace that the asker may read; the citations show what the answer
    stood on, for everyone in the channel."""
    channel = chat.get_channel(channel_id)
    assert channel.project_id is not None
    if channel.message_count + 2 > settings.chat_history_max_messages:
        raise HTTPException(
            409,
            f"This channel has reached its limit of {settings.chat_history_max_messages} messages. "
            "Start a new channel.",
        )
    scoped = workspace_store(request, user, docs, channel.project_id)
    if not scoped.list_collections():
        raise HTTPException(
            409, "This workspace has no documents you may read, so there is nothing to ask yet."
        )
    asked = RagQueryRequest(question=body.question, top_k=body.top_k, model=body.model)
    answered = answer_question(
        asked,
        request,
        tenant_id,
        docs,
        settings,
        llm_client,
        tracker,
        user,
        lambda _: scoped,
        project_id=channel.project_id,
    )
    saved = _save(chat, settings, user, channel_id, body.question, answered)
    _record("channel_asked", user, channel_id, saved=saved is not None)
    return AskResponse(
        answer=answered.answer,
        model=answered.model,
        citations=answered.citations,
        collections_searched=answered.collections_searched,
        guardrails=answered.guardrails,
        trace_id=answered.trace_id,
        history_saved=saved is not None,
        question_seq=saved[0] if saved else None,
        answer_seq=saved[1] if saved else None,
    )


def _save(
    chat: ChatStore,
    settings: Settings,
    user: AuthenticatedUser,
    channel_id: str,
    question: str,
    answered: Any,
) -> tuple[int, int] | None:
    """Keep the turn in the channel. The answer is never withheld for a storage failure: it is reported instead."""
    answer = answered.answer
    if settings.chat_history_redact_stored:
        from ai_engineer_lab.evaluation.guardrails import redact_sensitive_info

        question = redact_sensitive_info(question).redacted_text
        answer = redact_sensitive_info(answer).redacted_text
    citations = [
        {
            "filename": c.filename,
            "location": c.location,
            "document_id": c.document_id,
            "version": c.version,
            "page_number": c.page_number,
            # Kept with the passage so a channel, like the Documents screen, can tell what the answer cites from
            # what was only searched. The list keeps its order: the answer's [n] numbers are positions in it.
            "cited": c.cited,
        }
        for c in answered.citations[:MAX_CITATIONS]
    ]
    try:
        return chat.append_turn(
            channel_id,
            user_text=question,
            assistant_text=answer,
            assistant_metadata={
                "model": answered.model,
                "trace_id": answered.trace_id,
                "run_id": answered.run_id,
                "corpus_seq": answered.corpus_seq,
                "collections_searched": answered.collections_searched,
                "citations": citations,
                "channel": True,
            },
            source="chat",
            user_id=user.user_id,
            user_email=user.email,
            user_role=user.role,
        )
    except Exception as exc:
        logger.warning("channel turn not saved: %s", type(exc).__name__)
        return None
