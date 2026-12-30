"""Workspace owners reading their members' chats with the workspace's agents, and the log of every time they did.

The platform is for work. An owner may check that a member did not misuse the workspace's agents (docs/access_requests.md):

* ``GET /projects/{id}/agent-chats``: who talked to the workspace's agents, which agent, how many turns, when. No text.
* ``GET /projects/{id}/agent-chats/{conversation}``: the turns answered by the workspace's agents, nothing else of that
  conversation. Opening one is **logged first**: if the log cannot be written nothing is shown.
* ``GET /projects/{id}/agent-chat-reviews``: the log for the workspace (the owner's own accountability).
* ``GET /chat-reviews/mine``: any member sees who opened their chats, and when.
* ``GET /org/chat-reviews``: administrators read the whole log.
* ``GET /org/chats`` and ``GET /org/chats/{id}``: an administrator monitors every personal conversation; opening one is
  logged first, like an owner's (``project_id`` empty).
* ``GET /chat-review/notice``: the sentence every member is shown (the chat screen displays it).

Owners and administrators pass the same check (``PROJECT_MANAGE`` on the workspace); a member or an outsider cannot.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel

from ai_engineer_lab.agents.admin import AgentAdmin
from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.agent_routes import agent_admin_dependency
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import project_resource
from ai_engineer_lab.api.chat_review_log import record_admin_deletion
from ai_engineer_lab.api.conversation_routes import forget_shares
from ai_engineer_lab.api.dependencies import chat_store_dependency, org_directory_dependency
from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.persistence.chat_review import ChatReview, ReviewEntry
from ai_engineer_lab.persistence.chat_store import ChatStore

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat-review"])
NOT_FOUND = "Not found."

NOTICE = (
    "This platform is for work. Administrators can read and delete all chats, and the owner of a workspace can read your chats with "
    "that workspace's agents, to check they are used for work. Every time one is opened or deleted it is logged, and you "
    "can see who did it and when."
)

ProjectId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")]
ConversationId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")]
Directory = Annotated[OrgDirectory, Depends(org_directory_dependency)]
Agents = Annotated[AgentAdmin, Depends(agent_admin_dependency)]
Owner = Annotated[
    AuthenticatedUser, Depends(require(Action.PROJECT_MANAGE, resource=project_resource))
]
Anyone = Annotated[AuthenticatedUser, Depends(require(Action.CONVERSATION_LIST))]
Admin = Annotated[AuthenticatedUser, Depends(require(Action.ORG_ACCESS_READ))]


def review_dependency(chat: Annotated[ChatStore, Depends(chat_store_dependency)]) -> ChatReview:
    return ChatReview.ready(chat.connection, chat.tenant_id)


Review = Annotated[ChatReview, Depends(review_dependency)]


class NoticeResponse(BaseModel):
    enabled: bool
    text: str


class AgentChatResponse(BaseModel):
    conversation_id: str
    member_id: str
    member_name: str | None = None
    member_email: str | None = None
    agents: list[str]
    turns: int
    first_at: datetime
    last_at: datetime


class ReviewedTurnResponse(BaseModel):
    seq: int
    agent: str
    question: str | None
    answer: str
    created_at: datetime


class ReviewedChatResponse(BaseModel):
    conversation_id: str
    member_id: str
    member_name: str | None = None
    member_email: str | None = None
    turns: list[ReviewedTurnResponse]
    notice: str = NOTICE


class MonitoredChatResponse(BaseModel):
    conversation_id: str
    member_id: str
    member_name: str | None = None
    member_email: str | None = None
    title: str
    messages: int
    created_at: datetime
    updated_at: datetime


class MonitoredMessageResponse(BaseModel):
    seq: int
    role: str
    content: str
    agent: str | None = None
    created_at: datetime


class MonitoredConversationResponse(BaseModel):
    conversation_id: str
    member_id: str
    member_name: str | None = None
    member_email: str | None = None
    title: str
    messages: list[MonitoredMessageResponse]
    notice: str = NOTICE


class ReviewEntryResponse(BaseModel):
    id: str
    reviewer_id: str
    reviewer_name: str | None = None
    reviewer_email: str | None = None
    project_id: str | None = None
    conversation_id: str
    member_id: str
    member_name: str | None = None
    turns_shown: int
    viewed_at: datetime
    action: str = "opened"


def _workspace_agents(admin: AgentAdmin, tenant_id: str, project_id: str) -> list[str]:
    """The names of the agents an administrator placed in this workspace."""
    found = members.workos(lambda: admin.list(tenant_id), "Agents")
    return sorted(a.name for a in found if getattr(a, "project_id", None) == project_id)


def _entries(
    found: list[ReviewEntry], directory: OrgDirectory, tenant_id: str
) -> list[ReviewEntryResponse]:
    named = members.people(directory, tenant_id)
    return [
        ReviewEntryResponse(
            id=e.id,
            reviewer_id=e.reviewer_id,
            reviewer_name=named[e.reviewer_id].name if e.reviewer_id in named else None,
            reviewer_email=e.reviewer_email,
            project_id=e.project_id,
            conversation_id=e.conversation_id,
            member_id=e.member_id,
            member_name=named[e.member_id].name if e.member_id in named else None,
            turns_shown=e.turns_shown,
            viewed_at=e.viewed_at,
            action=e.action,
        )
        for e in found
    ]


@router.get("/chat-review/notice", response_model=NoticeResponse)
def notice(user: Anyone) -> NoticeResponse:
    return NoticeResponse(enabled=True, text=NOTICE)


@router.get("/projects/{project_id}/agent-chats", response_model=list[AgentChatResponse])
def agent_chats(
    project_id: ProjectId,
    user: Owner,
    review: Review,
    agents: Agents,
    directory: Directory,
    member: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_\-]{1,64}$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AgentChatResponse]:
    names = _workspace_agents(agents, user.tenant_id, project_id)
    named = members.people(directory, user.tenant_id)
    return [
        AgentChatResponse(
            conversation_id=c.conversation_id,
            member_id=c.member_id,
            member_name=named[c.member_id].name if c.member_id in named else None,
            member_email=c.member_email,
            agents=c.agents,
            turns=c.turns,
            first_at=c.first_at,
            last_at=c.last_at,
        )
        for c in review.chats(names, member_id=member, limit=limit, offset=offset)
    ]


@router.get(
    "/projects/{project_id}/agent-chats/{conversation_id}", response_model=ReviewedChatResponse
)
def read_agent_chat(
    project_id: ProjectId,
    conversation_id: ConversationId,
    user: Owner,
    review: Review,
    agents: Agents,
    directory: Directory,
) -> ReviewedChatResponse:
    names = _workspace_agents(agents, user.tenant_id, project_id)
    owner = review.owner_of(conversation_id)
    turns = review.turns(conversation_id, names) if owner else []
    if owner is None or not turns:
        # Not a personal chat, or no turn of it was answered by this workspace's agents: nothing here to show.
        raise HTTPException(404, NOT_FOUND)
    try:
        review.record(
            reviewer_id=user.user_id,
            reviewer_email=user.email,
            project_id=project_id,
            conversation_id=conversation_id,
            member_id=owner[0],
            turns_shown=len(turns),
        )
    except Exception as exc:
        # No view without a log entry.
        logger.warning("chat review log write failed: %s", type(exc).__name__)
        raise HTTPException(
            503,
            "Chats cannot be opened right now. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    logger.info(
        "chat_review_opened",
        extra={
            "fields": {
                "event": "chat_review_opened",
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "project_id": project_id,
                "conversation_id": conversation_id,
                "member_id": owner[0],
                "turns": len(turns),
            }
        },
    )
    named = members.people(directory, user.tenant_id)
    return ReviewedChatResponse(
        conversation_id=conversation_id,
        member_id=owner[0],
        member_name=named[owner[0]].name if owner[0] in named else None,
        member_email=owner[1],
        turns=[
            ReviewedTurnResponse(
                seq=t.seq,
                agent=t.agent,
                question=t.question,
                answer=t.answer,
                created_at=t.created_at,
            )
            for t in turns
        ],
    )


@router.get("/projects/{project_id}/agent-chat-reviews", response_model=list[ReviewEntryResponse])
def workspace_reviews(
    project_id: ProjectId,
    user: Owner,
    review: Review,
    directory: Directory,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ReviewEntryResponse]:
    found = review.entries(project_id=project_id, limit=limit, offset=offset)
    return _entries(found, directory, user.tenant_id)


@router.get("/chat-reviews/mine", response_model=list[ReviewEntryResponse])
def my_chats_reviewed(
    user: Anyone,
    review: Review,
    directory: Directory,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ReviewEntryResponse]:
    """Who opened the caller's chats, and when."""
    found = review.entries(member_id=user.user_id, limit=limit, offset=offset)
    return _entries(found, directory, user.tenant_id)


@router.get("/org/chat-reviews", response_model=list[ReviewEntryResponse])
def all_reviews(
    user: Admin,
    review: Review,
    directory: Directory,
    project: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_\-]{1,64}$")] = None,
    member: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_\-]{1,64}$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ReviewEntryResponse]:
    found = review.entries(project_id=project, member_id=member, limit=limit, offset=offset)
    return _entries(found, directory, user.tenant_id)


@router.get("/org/chats", response_model=list[MonitoredChatResponse])
def monitored_chats(
    user: Admin,
    review: Review,
    directory: Directory,
    member: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_\-]{1,64}$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[MonitoredChatResponse]:
    """Every personal conversation of the organization (an administrator monitors all that goes through the app).
    Titles are shown; opening one to read it is logged."""
    named = members.people(directory, user.tenant_id)
    return [
        MonitoredChatResponse(
            conversation_id=c.conversation_id,
            member_id=c.member_id,
            member_name=named[c.member_id].name if c.member_id in named else None,
            member_email=c.member_email,
            title=c.title,
            messages=c.messages,
            created_at=c.created_at,
            updated_at=c.updated_at,
        )
        for c in review.monitored(member_id=member, limit=limit, offset=offset)
    ]


@router.get("/org/chats/{conversation_id}", response_model=MonitoredConversationResponse)
def monitored_chat(
    conversation_id: ConversationId, user: Admin, review: Review, directory: Directory
) -> MonitoredConversationResponse:
    owner = review.owner_of(conversation_id)
    found = review.all_messages(conversation_id) if owner else []
    if owner is None or not found:
        raise HTTPException(404, NOT_FOUND)
    try:
        review.record(
            reviewer_id=user.user_id,
            reviewer_email=user.email,
            project_id=None,
            conversation_id=conversation_id,
            member_id=owner[0],
            turns_shown=sum(1 for m in found if m.role == "assistant"),
        )
    except Exception as exc:
        logger.warning("chat review log write failed: %s", type(exc).__name__)
        raise HTTPException(
            503,
            "Chats cannot be opened right now. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    logger.info(
        "chat_review_opened",
        extra={
            "fields": {
                "event": "chat_review_opened",
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "project_id": None,
                "conversation_id": conversation_id,
                "member_id": owner[0],
                "turns": sum(1 for m in found if m.role == "assistant"),
            }
        },
    )
    named = members.people(directory, user.tenant_id)
    title = next(
        (
            c.title
            for c in review.monitored(member_id=owner[0], limit=100)
            if c.conversation_id == conversation_id
        ),
        "",
    )
    return MonitoredConversationResponse(
        conversation_id=conversation_id,
        member_id=owner[0],
        member_name=named[owner[0]].name if owner[0] in named else None,
        member_email=owner[1],
        title=title,
        messages=[
            MonitoredMessageResponse(
                seq=m.seq, role=m.role, content=m.content, agent=m.agent, created_at=m.created_at
            )
            for m in found
        ],
    )


@router.delete("/org/chats/{conversation_id}", status_code=204)
def delete_monitored_chat(
    conversation_id: ConversationId,
    user: Admin,
    review: Review,
    chat: Annotated[ChatStore, Depends(chat_store_dependency)],
    request: Request,
) -> None:
    """An administrator deletes a personal conversation. The deletion is logged first (the owner sees it in
    ``/chat-reviews/mine``), and if the log cannot be written nothing is deleted."""
    owner = review.owner_of(conversation_id)
    if owner is None:
        raise HTTPException(404, NOT_FOUND)
    try:
        conversation = chat.get_conversation(conversation_id)
    except KeyError:
        raise HTTPException(404, NOT_FOUND) from None
    turns = sum(1 for m in review.all_messages(conversation_id) if m.role == "assistant")
    record_admin_deletion(review, user, conversation_id, owner[0], turns=turns)
    if not chat.delete(conversation_id):
        raise HTTPException(404, NOT_FOUND)
    if conversation.shared:
        forget_shares(request, user.tenant_id, conversation_id)
