"""The people of the caller's own organization: a picker list for everyone, and role management for administrators
(docs/conversation_sharing.md, docs/access_admin.md).

The organization is always the token's, never a parameter, so no route here can reach another organization's people.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field, StringConstraints

from ai_engineer_lab.api.access_model import RESOURCE_TYPES, AccessModel
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import (
    access_model_dependency,
    chat_store_dependency,
    org_directory_dependency,
    org_groups_dependency,
)
from ai_engineer_lab.api.org_directory import Member, OrgDirectory
from ai_engineer_lab.api.org_groups import Group, OrgGroups
from ai_engineer_lab.api.validators import UserId
from ai_engineer_lab.api.workos_errors import call_workos
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.authz.backend import ROLE_PERMISSIONS
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.persistence.chat_store import ChatStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/org", tags=["organization"])

ADMIN = "admin"
NOT_A_MEMBER = "That person is not a member of your organization."
NOT_A_GROUP = "That group does not exist in your organization."


class MemberResponse(BaseModel):
    user_id: str
    name: str
    email: str
    # Only an administrator sees roles.
    role: str | None = None


class RoleChange(BaseModel):
    role: str


class RoleResponse(BaseModel):
    slug: str
    name: str
    resource_type: str
    permissions: list[str]
    # False for a role the API has no rules for: giving it to someone would lock them out of everything.
    assignable: bool


class ResourceTypeResponse(BaseModel):
    slug: str
    parent: str | None


class ModelResponse(BaseModel):
    resource_types: list[ResourceTypeResponse]
    roles: list[RoleResponse]
    # How many conversations have been shared with someone. A count only: never titles, owners or who.
    shared_conversations: int | None


def _workos(
    call: Callable[[], Any], message: str = "The list of people is temporarily unavailable."
) -> Any:
    """Run a WorkOS call; a failure is a 503 with a retry hint and no detail (the log has the type)."""
    return call_workos(call, message, log_prefix="organization call")


@router.get("/members", response_model=list[MemberResponse])
def list_members(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_MEMBERS_READ))],
    directory: Annotated[OrgDirectory, Depends(org_directory_dependency)],
) -> list[MemberResponse]:
    """Active members of the caller's organization, by name. The organization is the token's, never a parameter."""
    people: list[Member] = _workos(lambda: run_sync(directory.members, user.tenant_id))
    show_role = user.role == ADMIN
    return [
        MemberResponse(
            user_id=m.user_id, name=m.name, email=m.email, role=m.role if show_role else None
        )
        for m in people
    ]


def _guard(user: AuthenticatedUser, target_id: str, people: list[Member], leaving: bool) -> Member:
    """The checks a role change or a removal must pass; returns the target as WorkOS lists them now."""
    if target_id == user.user_id:
        raise HTTPException(422, "You cannot change your own access. Ask another administrator.")
    target = next((m for m in people if m.user_id == target_id), None)
    if target is None:
        raise HTTPException(404, NOT_A_MEMBER)
    admins = [m for m in people if m.role == ADMIN]
    if leaving and target.role == ADMIN and len(admins) <= 1:
        raise HTTPException(409, "The organization must keep at least one administrator.")
    return target


def _record(
    event: str, user: AuthenticatedUser, target: Member, before: str, after: str | None
) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "target_user_id": target.user_id,
                "role_before": before,
                "role_after": after,
            }
        },
    )


@router.patch("/members/{user_id}", response_model=MemberResponse)
def change_role(
    user_id: UserId,
    body: RoleChange,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_MEMBERS_MANAGE))],
    directory: Annotated[OrgDirectory, Depends(org_directory_dependency)],
) -> MemberResponse:
    """Give a member another organization role. Only roles the API has rules for may be given."""
    if body.role not in ROLE_PERMISSIONS:
        raise HTTPException(422, f"Unknown role. Choose one of: {', '.join(ROLE_PERMISSIONS)}.")
    people: list[Member] = _workos(
        lambda: run_sync(directory.members, user.tenant_id, refresh=True)
    )
    target = _guard(user, user_id, people, leaving=body.role != ADMIN)
    if target.role != body.role:
        changed = _workos(lambda: run_sync(directory.set_role, user.tenant_id, user_id, body.role))
        if not changed:
            raise HTTPException(404, NOT_A_MEMBER)
        _record("org_member_role_changed", user, target, target.role, body.role)
    return MemberResponse(
        user_id=target.user_id, name=target.name, email=target.email, role=body.role
    )


@router.delete("/members/{user_id}", status_code=204)
def remove_member(
    user_id: UserId,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_MEMBERS_MANAGE))],
    directory: Annotated[OrgDirectory, Depends(org_directory_dependency)],
) -> Response:
    """Take a person out of the organization. Their own saved conversations stay until retention removes them."""
    people: list[Member] = _workos(
        lambda: run_sync(directory.members, user.tenant_id, refresh=True)
    )
    target = _guard(user, user_id, people, leaving=True)
    removed = _workos(lambda: run_sync(directory.remove, user.tenant_id, user_id))
    if not removed:
        raise HTTPException(404, NOT_A_MEMBER)
    _record("org_member_removed", user, target, target.role, None)
    return Response(status_code=204)


@router.get("/model", response_model=ModelResponse)
def access_model(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_MODEL_READ))],
    model: Annotated[AccessModel, Depends(access_model_dependency)],
    store: Annotated[ChatStore, Depends(chat_store_dependency)],
) -> ModelResponse:
    """The roles WorkOS knows and what each permits, plus how many conversations are shared (a count only)."""
    roles = _workos(lambda: run_sync(model.roles))
    return ModelResponse(
        resource_types=[ResourceTypeResponse(slug=s, parent=p) for s, p in RESOURCE_TYPES],
        roles=[
            RoleResponse(
                slug=r.slug,
                name=r.name,
                resource_type=r.resource_type,
                permissions=list(r.permissions),
                assignable=r.resource_type == "organization" and r.slug in ROLE_PERMISSIONS,
            )
            for r in roles
        ],
        shared_conversations=len(store.shared_ids()),
    )


# ── groups (docs/access_admin.md) ────────────────────────────────────────────

MAX_GROUPS = (
    50  # a group's access is looked up group by group, so the number is kept small on purpose
)
GROUPS_DOWN = "Groups are temporarily unavailable."
GroupId = Annotated[str, Path(pattern=r"^group_[A-Za-z0-9]{1,64}$")]
Groups = Annotated[OrgGroups, Depends(org_groups_dependency)]


class GroupResponse(BaseModel):
    id: str
    name: str
    description: str = ""


class GroupOverview(GroupResponse):
    member_ids: list[str]


class GroupCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    description: str = Field("", max_length=200)


class GroupUpdate(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ] | None = None
    description: str | None = Field(None, max_length=200)


def _group_response(group: Group) -> GroupResponse:
    return GroupResponse(id=group.id, name=group.name, description=group.description)


def _record_group(
    event: str, user: AuthenticatedUser, group_id: str, target: str | None = None
) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "group_id": group_id,
                "target_user_id": target,
            }
        },
    )


def _name_taken(groups: list[Group], name: str, except_id: str | None = None) -> bool:
    wanted = name.strip().casefold()
    return any(g.name.casefold() == wanted and g.id != except_id for g in groups)


@router.get("/groups", response_model=list[GroupResponse])
def list_groups(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_READ))],
    groups: Groups,
) -> list[GroupResponse]:
    """The groups of my organization, by name (for choosing who to share with). Members are not listed here."""
    found = _workos(lambda: run_sync(groups.groups, user.tenant_id), GROUPS_DOWN)
    return [_group_response(g) for g in found]


@router.get("/groups/overview", response_model=list[GroupOverview])
def groups_overview(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_MANAGE))],
    groups: Groups,
) -> list[GroupOverview]:
    """Every group with the user ids in it. Administrators only."""

    async def gather() -> list[GroupOverview]:
        found = await groups.groups(user.tenant_id)
        limit = asyncio.Semaphore(5)

        async def fetch(group_id: str) -> Any:
            async with limit:
                return await groups.members(user.tenant_id, group_id)

        listed = await asyncio.gather(*(fetch(g.id) for g in found))
        return [
            GroupOverview(
                **_group_response(g).model_dump(), member_ids=[m.user_id for m in members]
            )
            for g, members in zip(found, listed, strict=True)
            if members is not None  # deleted while we were looking
        ]

    return _workos(lambda: run_sync(gather), GROUPS_DOWN)


@router.post("/groups", response_model=GroupResponse, status_code=201)
def create_group(
    body: GroupCreate,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_MANAGE))],
    groups: Groups,
) -> GroupResponse:
    existing = _workos(lambda: run_sync(groups.groups, user.tenant_id), GROUPS_DOWN)
    if len(existing) >= MAX_GROUPS:
        raise HTTPException(409, f"An organization can have at most {MAX_GROUPS} groups.")
    if _name_taken(existing, body.name):
        raise HTTPException(409, "A group with that name already exists.")
    created = _workos(
        lambda: run_sync(
            groups.create, user.tenant_id, body.name.strip(), body.description.strip()
        ),
        GROUPS_DOWN,
    )
    _record_group("org_group_created", user, created.id)
    return _group_response(created)


@router.patch("/groups/{group_id}", response_model=GroupResponse)
def update_group(
    group_id: GroupId,
    body: GroupUpdate,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_MANAGE))],
    groups: Groups,
) -> GroupResponse:
    if body.name is None and body.description is None:
        raise HTTPException(422, "Nothing to change.")
    if body.name is not None:
        existing = _workos(lambda: run_sync(groups.groups, user.tenant_id), GROUPS_DOWN)
        if _name_taken(existing, body.name, except_id=group_id):
            raise HTTPException(409, "A group with that name already exists.")
    name = body.name.strip() if body.name is not None else None
    description = body.description.strip() if body.description is not None else None
    changed = _workos(
        lambda: run_sync(groups.update, user.tenant_id, group_id, name, description), GROUPS_DOWN
    )
    if changed is None:
        raise HTTPException(404, NOT_A_GROUP)
    _record_group("org_group_updated", user, group_id)
    return _group_response(changed)


@router.delete("/groups/{group_id}", status_code=204)
def delete_group(
    group_id: GroupId,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_MANAGE))],
    groups: Groups,
) -> Response:
    """Delete the group. Every role it was given, on conversations included, goes with it."""
    if not _workos(lambda: run_sync(groups.delete, user.tenant_id, group_id), GROUPS_DOWN):
        raise HTTPException(404, NOT_A_GROUP)
    _record_group("org_group_deleted", user, group_id)
    return Response(status_code=204)


@router.put("/groups/{group_id}/members/{user_id}", status_code=204)
def add_group_member(
    group_id: GroupId,
    user_id: UserId,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_MANAGE))],
    groups: Groups,
    directory: Annotated[OrgDirectory, Depends(org_directory_dependency)],
) -> Response:
    """Put an active member of the organization in the group. Already in it is fine."""
    membership_id = _workos(
        lambda: run_sync(directory.membership_id_for, user.tenant_id, user_id), GROUPS_DOWN
    )
    if membership_id is None:
        raise HTTPException(422, "That person is not an active member of your organization.")
    added = _workos(
        lambda: run_sync(groups.add_member, user.tenant_id, group_id, membership_id), GROUPS_DOWN
    )
    if not added:
        raise HTTPException(404, NOT_A_GROUP)
    _record_group("org_group_member_added", user, group_id, user_id)
    return Response(status_code=204)


@router.delete("/groups/{group_id}/members/{user_id}", status_code=204)
def remove_group_member(
    group_id: GroupId,
    user_id: UserId,
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_GROUPS_MANAGE))],
    groups: Groups,
) -> Response:
    """Take a person out of the group. They lose what the group gave them; their own roles stay."""
    members = _workos(lambda: run_sync(groups.members, user.tenant_id, group_id), GROUPS_DOWN)
    match = next((m for m in members or [] if m.user_id == user_id), None)
    if match is None:
        raise HTTPException(404, "That person is not in this group.")
    removed = _workos(
        lambda: run_sync(groups.remove_member, user.tenant_id, group_id, match.membership_id),
        GROUPS_DOWN,
    )
    if not removed:
        raise HTTPException(404, "That person is not in this group.")
    _record_group("org_group_member_removed", user, group_id, user_id)
    return Response(status_code=204)
