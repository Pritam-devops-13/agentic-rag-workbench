"""Workspaces: a team's container for collections, and who is in it (docs/permission_aware_rag.md).

A workspace is a row (its name) plus a WorkOS resource of type ``project`` that holds the role assignments. A person or a
group holds ``member`` or ``owner`` on it, and the collections inside it inherit those roles. Creating a workspace and
managing its members/groups require administrator permissions; other operations follow WorkOS (``Action.PROJECT_*``).

Changing access later is a replacement: giving someone a role again changes it (one role per person per workspace),
and removing it takes effect on their next request. A role someone holds through a group is changed on the group.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, Field

from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import project_resource
from ai_engineer_lab.api.collection_access import PROJECT_EDIT, PROJECT_MANAGE, PROJECT_READ
from ai_engineer_lab.api.dependencies import (
    chat_store_dependency,
    collection_access_dependency,
    org_directory_dependency,
    org_groups_dependency,
    project_access_dependency,
    tenant_document_store_dependency,
)
from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.api.org_groups import OrgGroups
from ai_engineer_lab.api.resource_members import GroupRoleResponse, MemberResponse
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.authz.conversation_cleanup import remove_shared_resource
from ai_engineer_lab.authz.resource_access import ORGANIZATION_TYPE, ResourceAccess
from ai_engineer_lab.authz.sync import can_sync, run_sync
from ai_engineer_lab.persistence.chat_store import ChatStore
from ai_engineer_lab.rag.tenant_store import (
    RESTRICTED,
    CollectionNameTaken,
    Project,
    ProjectNameTaken,
    ProjectNotEmpty,
    ProjectNotFound,
    TenantPgVectorStore,
    watch_collection_name,
)
from ai_engineer_lab.rag.workspace_folders import watch_folder

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects", tags=["workspaces"])

Store = Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)]
Access = Annotated[ResourceAccess, Depends(project_access_dependency)]
CollectionAccess = Annotated[ResourceAccess, Depends(collection_access_dependency)]
Directory = Annotated[OrgDirectory, Depends(org_directory_dependency)]
Groups = Annotated[OrgGroups, Depends(org_groups_dependency)]
Role = Literal["member", "owner"]
UserIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")]
GroupIdPath = Annotated[str, Path(pattern=r"^group_[A-Za-z0-9]{1,64}$")]


class ProjectCan(BaseModel):
    """What the caller may do with this workspace. The server decides; a screen shows only what will work."""

    edit: bool  # create collections inside it
    manage: bool  # rename, delete, and decide who is in it


class ProjectResponse(BaseModel):
    id: str
    name: str
    description: str = ""
    collection_count: int = 0
    can: ProjectCan | None = None
    # Administrators only: the collection the workspace's watch folder indexes into, and the folder's key prefix in the
    # document bucket (docs/folder_watch.md).
    watch_collection_id: str | None = None
    watch_folder: str | None = None


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)


class UpdateProjectRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)


class MemberRequest(BaseModel):
    user_id: str = Field(..., pattern=r"^[A-Za-z0-9_\-]{1,64}$")
    role: Role


class GroupRoleRequest(BaseModel):
    group_id: str = Field(..., pattern=r"^group_[A-Za-z0-9]{1,64}$")
    role: Role


def _response(
    project: Project, can: ProjectCan | None = None, user: AuthenticatedUser | None = None
) -> ProjectResponse:
    """``user`` given and an administrator: the response also says where the workspace's watch folder is."""
    administrator = user is not None and can_sync(user, Action.PROJECT_CREATE)
    return ProjectResponse(
        id=project.project_id,
        name=project.name,
        description=project.description,
        collection_count=project.collection_count,
        can=can,
        watch_collection_id=project.watch_collection_id if administrator else None,
        watch_folder=(
            watch_folder(user.tenant_id, project.project_id) + "/"
            if administrator and user is not None
            else None
        ),
    )


def _record(event: str, user: AuthenticatedUser, project_id: str, **fields: Any) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "project_id": project_id,
                **fields,
            }
        },
    )


# ── the workspaces ───────────────────────────────────────────────────────────


@router.post("", response_model=ProjectResponse, status_code=201)
def create_project(
    body: CreateProjectRequest,
    user: Annotated[AuthenticatedUser, Depends(require(Action.PROJECT_CREATE))],
    store: Store,
    access: Access,
    collections: CollectionAccess,
) -> ProjectResponse:
    """Create a workspace. Its creator becomes its owner, so the person who made it can decide who joins. It starts
    with one collection ("Watched files - <name>") where what an administrator drops in its watch folder is indexed."""
    try:
        project = store.create_project(
            body.name, created_by=user.user_id, description=body.description
        )
    except ProjectNameTaken:
        raise HTTPException(409, "A workspace with that name already exists.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        members.workos(
            lambda: run_sync(
                access.ensure_resource, user.tenant_id, project.project_id, project.name
            )
        )
        if user.membership_id:
            members.workos(
                lambda: run_sync(access.assign, user.membership_id, project.project_id, "owner")
            )
        project = _create_watch_collection(store, collections, user, project)
    except HTTPException:
        # The row without its WorkOS resource would be a workspace nobody could open: take both back.
        try:
            run_sync(access.delete_resource, user.tenant_id, project.project_id)
        except Exception as exc:
            logger.warning("workspace WorkOS rollback failed: %s", type(exc).__name__)
        try:
            store.delete_project(project.project_id)
        except Exception as exc:
            logger.warning("workspace rollback failed: %s", type(exc).__name__)
        raise
    _record("project_created", user, project.project_id, name=project.name)
    return _response(project, ProjectCan(edit=True, manage=True), user)


def _create_watch_collection(
    store: TenantPgVectorStore,
    collections: ResourceAccess,
    user: AuthenticatedUser,
    project: Project,
) -> Project:
    """The workspace's watch collection: restricted (WorkOS decides who reads it: the workspace's people and
    administrators), a WorkOS resource under the workspace. Whatever fails here takes the collection back, and the caller
    takes the workspace back, so nobody is left with a workspace whose watch folder has nowhere to go."""
    try:
        collection = store.create_collection(
            watch_collection_name(project.name),
            created_by=user.user_id,
            visibility=RESTRICTED,
            project_id=project.project_id,
        )
    except CollectionNameTaken:
        raise HTTPException(
            409,
            "A collection already has the name the workspace's watch collection would take. Rename it first.",
        ) from None
    try:
        members.workos(
            lambda: run_sync(
                collections.ensure_resource,
                user.tenant_id,
                collection.collection_id,
                collection.name,
                ("project", project.project_id),
            ),
            "Collections",
        )
        try:
            return store.set_watch_collection(project.project_id, collection.collection_id)
        except Exception as exc:
            logger.warning("watch collection not recorded: %s", type(exc).__name__)
            raise HTTPException(
                503, "The workspace's watch collection could not be set up. Try again shortly."
            ) from exc
    except HTTPException:
        try:
            store.delete_collection(collection.collection_id)
        except Exception as exc:
            logger.warning("watch collection rollback failed: %s", type(exc).__name__)
        raise


@router.get("", response_model=list[ProjectResponse])
def list_projects(
    user: Annotated[AuthenticatedUser, Depends(require(Action.PROJECT_LIST))],
    store: Store,
    access: Access,
) -> list[ProjectResponse]:
    """The workspaces the caller may see, each with what they may do in it."""
    projects = store.list_projects()
    membership = user.membership_id
    if not projects or not membership:
        return []
    organization = (
        ORGANIZATION_TYPE,
        user.tenant_id,
    )  # the workspaces all sit directly under the organization

    async def asked() -> list[set[str]]:
        return [
            set(await access.readable_ids(membership, permission, organization))
            for permission in (PROJECT_READ, PROJECT_EDIT, PROJECT_MANAGE)
        ]

    readable, editable, manageable = members.workos(lambda: run_sync(asked))
    return [
        _response(
            p, ProjectCan(edit=p.project_id in editable, manage=p.project_id in manageable), user
        )
        for p in projects
        if p.project_id in readable
    ]


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: str,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.PROJECT_READ, resource=project_resource))
    ],
    store: Store,
    access: Access,
) -> ProjectResponse:
    project = store.get_project(project_id)
    membership = user.membership_id

    def can_do(permission: str) -> bool:
        return bool(
            membership
            and members.workos(lambda: run_sync(access.check, membership, project_id, permission))
        )

    return _response(
        project, ProjectCan(edit=can_do(PROJECT_EDIT), manage=can_do(PROJECT_MANAGE)), user
    )


@router.patch("/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: str,
    body: UpdateProjectRequest,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.PROJECT_MANAGE, resource=project_resource))
    ],
    store: Store,
) -> ProjectResponse:
    try:
        project = store.rename_project(project_id, body.name, body.description)
    except ProjectNameTaken:
        raise HTTPException(409, "A workspace with that name already exists.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _record("project_updated", user, project_id)
    return _response(project, None, user)


@router.delete("/{project_id}", status_code=204)
def delete_project(
    project_id: str,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.PROJECT_MANAGE, resource=project_resource))
    ],
    store: Store,
    access: Access,
    collections: CollectionAccess,
    groups: Groups,
    request: Request,
    chat: Annotated[ChatStore, Depends(chat_store_dependency)],
) -> None:
    """Delete an empty workspace and every role on it. Move or delete its collections and channels first. Its watch
    collection goes with it when it holds no document."""
    if chat.channel_ids(project_id):
        raise HTTPException(409, "This workspace still has channels. Delete them first.")
    try:
        watch_collection = store.get_project(project_id).watch_collection_id
        store.delete_project(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "Not found.") from None
    except ProjectNotEmpty as exc:
        raise HTTPException(409, str(exc)) from exc
    if watch_collection:
        try:
            run_sync(remove_shared_resource, collections, groups, user.tenant_id, watch_collection)
        except Exception as exc:
            logger.warning("watch collection cleanup deferred: %s", type(exc).__name__)
    try:
        run_sync(remove_shared_resource, access, groups, user.tenant_id, project_id)
    except Exception as exc:
        # The row is gone, so nobody can open it; the leftover WorkOS resource is clutter the cleanup script removes.
        logger.warning("workspace cleanup deferred: %s", type(exc).__name__)
    _record("project_deleted", user, project_id)


# ── who is in it ─────────────────────────────────────────────────────────────

ManageProject = Annotated[
    AuthenticatedUser, Depends(require(Action.PROJECT_MANAGE, resource=project_resource))
]
# Changing who is in a workspace is an administrator's alone (the role table): an owner sees the list, not the change.
Administrator = Annotated[AuthenticatedUser, Depends(require(Action.PROJECT_MEMBERS_MANAGE))]


def _known_project(project_id: str, store: Store) -> None:
    """Not found for a workspace the organization does not have, before anything is asked of WorkOS."""
    try:
        store.get_project(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "Not found.") from None


KnownProject = Annotated[None, Depends(_known_project)]


@router.get("/{project_id}/members", response_model=list[MemberResponse])
def list_members(
    project_id: str, user: ManageProject, access: Access, directory: Directory
) -> list[MemberResponse]:
    return members.list_members(access, directory, user.tenant_id, project_id)


@router.post("/{project_id}/members", response_model=MemberResponse)
def set_member(
    project_id: str,
    body: MemberRequest,
    user: Administrator,
    _known: KnownProject,
    access: Access,
    directory: Directory,
) -> MemberResponse:
    """Give a person a role in the workspace, or change the one they have (one role each)."""
    found = members.set_member(
        access, directory, user.tenant_id, project_id, body.user_id, body.role
    )
    _record("project_member_set", user, project_id, target_user_id=body.user_id, role=body.role)
    return found


@router.delete("/{project_id}/members/{user_id}", status_code=204)
def remove_member(
    project_id: str, user_id: UserIdPath, user: Administrator, _known: KnownProject, access: Access
) -> None:
    """Take a person's own role away. A role they hold through a group is ended on the group."""
    members.remove_member(access, user.tenant_id, project_id, user_id)
    _record("project_member_removed", user, project_id, target_user_id=user_id)


@router.get("/{project_id}/groups", response_model=list[GroupRoleResponse])
def list_group_roles(
    project_id: str, user: ManageProject, access: Access, groups: Groups
) -> list[GroupRoleResponse]:
    return members.list_group_roles(access, groups, user.tenant_id, project_id)


@router.post("/{project_id}/groups", response_model=GroupRoleResponse)
def set_group_role(
    project_id: str,
    body: GroupRoleRequest,
    user: Administrator,
    _known: KnownProject,
    access: Access,
    groups: Groups,
) -> GroupRoleResponse:
    """Give every member of a group a role in the workspace, or change the group's role (one role each)."""
    found = members.set_group_role(
        access, groups, user.tenant_id, project_id, body.group_id, body.role
    )
    _record("project_group_set", user, project_id, group_id=body.group_id, role=body.role)
    return found


@router.delete("/{project_id}/groups/{group_id}", status_code=204)
def remove_group_role(
    project_id: str,
    group_id: GroupIdPath,
    user: Administrator,
    _known: KnownProject,
    access: Access,
    groups: Groups,
) -> None:
    """Take a group's role away. Members who also hold a role of their own keep it."""
    members.remove_group_role(access, groups, user.tenant_id, project_id, group_id)
    _record("project_group_removed", user, project_id, group_id=group_id)
