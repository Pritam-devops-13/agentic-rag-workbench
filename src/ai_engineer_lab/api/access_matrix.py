"""The access matrix: who holds which role on which workspace and collection, in one snapshot (administrators only).

The page picks any two of people, groups, workspaces and collections and shows the role of one on the other, so it is
fed one snapshot and works the rest out itself. The snapshot is read from WorkOS, which is the truth (a change made in
the WorkOS dashboard shows up), and holds *direct* assignments only: a role a person has through a group, or a collection
through its workspace, is derived from these by the page.

Cost: one WorkOS call per person and per group, a few at a time, so it is capped (``MAX_PEOPLE``) and reported as
``truncated`` when an organization is larger. It is read on demand, never cached.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.access_inspector import (
    GroupInput,
    Summary,
    WorkspaceAccess,
    build_items,
    select,
    summarize,
)
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import (
    collection_access_dependency,
    org_directory_dependency,
    org_groups_dependency,
    tenant_document_store_dependency,
)
from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.api.org_groups import OrgGroups
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.authz.resource_access import (
    COLLECTION,
    ORG_ROLE_PERMISSIONS,
    PROJECT,
    ResourceAccess,
)
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.rag.tenant_store import TenantPgVectorStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/org/access", tags=["access"])

MAX_PEOPLE = 300
CONCURRENCY = 5
ACCESS_INSPECTOR = "The access inspector"

Store = Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)]
Access = Annotated[ResourceAccess, Depends(collection_access_dependency)]
Directory = Annotated[OrgDirectory, Depends(org_directory_dependency)]
Groups = Annotated[OrgGroups, Depends(org_groups_dependency)]


class Person(BaseModel):
    id: str
    membership_id: str
    name: str | None = None
    email: str | None = None
    org_role: str


class Named(BaseModel):
    id: str
    name: str


class CollectionRow(BaseModel):
    id: str
    name: str
    visibility: str
    project_id: str | None = None


class RoleOption(BaseModel):
    key: str
    label: str


class Subject(BaseModel):
    kind: Literal["person", "group"]
    id: str


class Target(BaseModel):
    kind: Literal["project", "collection"]
    id: str


class GrantRow(BaseModel):
    subject: Subject
    resource: Target
    role: str


class MembershipRow(BaseModel):
    person_id: str
    group_id: str


class MatrixResponse(BaseModel):
    generated_at: str
    truncated: bool
    people: list[Person]
    groups: list[Named]
    projects: list[Named]
    collections: list[CollectionRow]
    roles: dict[str, list[RoleOption]]
    grants: list[GrantRow]
    memberships: list[MembershipRow]


def _roles() -> dict[str, list[RoleOption]]:
    return {
        kind.type_slug: [RoleOption(key=r.key, label=r.key.capitalize()) for r in kind.roles]
        for kind in (PROJECT, COLLECTION)
    }


async def _gather(items: list[Any], work: Any) -> list[Any]:
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(item: Any) -> Any:
        async with limit:
            return await work(item)

    return list(await asyncio.gather(*(one(i) for i in items)))


@router.get("/matrix", response_model=MatrixResponse)
def access_matrix(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_ACCESS_READ))],
    store: Store,
    access: Access,
    directory: Directory,
    groups: Groups,
) -> MatrixResponse:
    tenant_id = user.tenant_id
    everyone = members.workos(lambda: run_sync(directory.members, tenant_id), "The access matrix")
    truncated = len(everyone) > MAX_PEOPLE
    shown = sorted(everyone, key=lambda m: (m.name or m.email or m.user_id).casefold())[:MAX_PEOPLE]
    known = members.org_groups(groups, tenant_id)

    async def snapshot() -> tuple[list[Any], list[Any], list[Any]]:
        by_person = await _gather(shown, lambda m: access.assignments(m.membership_id))
        by_group = await _gather(list(known), access.group_assignments)
        roster = await _gather(list(known), lambda gid: groups.members(tenant_id, gid))
        return by_person, by_group, roster

    by_person, by_group, roster = members.workos(lambda: run_sync(snapshot), "The access matrix")

    grants: list[GrantRow] = []
    for person, assigned in zip(shown, by_person, strict=True):
        grants += [
            GrantRow(
                subject=Subject(kind="person", id=person.user_id),
                resource=Target(kind=a.resource_type, id=a.resource_id),
                role=a.role,
            )
            for a in assigned
            if a.resource_type in {"project", "collection"}
        ]
    for group_id, assigned in zip(known, by_group, strict=True):
        grants += [
            GrantRow(
                subject=Subject(kind="group", id=group_id),
                resource=Target(kind=a.resource_type, id=a.resource_id),
                role=a.role,
            )
            for a in assigned
            if a.resource_type in {"project", "collection"}
        ]
    shown_ids = {m.user_id for m in shown}
    memberships = [
        MembershipRow(person_id=member.user_id, group_id=group_id)
        for group_id, listed in zip(known, roster, strict=True)
        for member in (listed or [])
        if member.user_id in shown_ids
    ]
    return MatrixResponse(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        truncated=truncated,
        people=[
            Person(
                id=m.user_id,
                membership_id=m.membership_id,
                name=m.name,
                email=m.email,
                org_role=m.role,
            )
            for m in shown
        ],
        groups=[Named(id=g.id, name=g.name) for g in known.values()],
        projects=[Named(id=p.project_id, name=p.name) for p in store.list_projects()],
        collections=[
            CollectionRow(
                id=c.collection_id,
                name=c.name,
                visibility=c.visibility,
                project_id=c.project_id,
            )
            for c in store.list_collections()
        ],
        roles=_roles(),
        grants=grants,
        memberships=memberships,
    )


# ── one person or group in detail ────────────────────────────────────────────


class SubjectInfo(BaseModel):
    kind: Literal["person", "group"]
    id: str
    name: str | None = None
    email: str | None = None
    org_role: str | None = None


class SubjectView(BaseModel):
    subject: SubjectInfo
    groups: list[Named]  # a person: the groups they are in
    members: list[Person]  # a group: who is in it
    summary: Summary
    page: int
    page_size: int
    total: int  # entries matching the filter, before paging
    filtered: bool  # a workspace filter was applied: the screen says so, so "no access" is never read as "nowhere"
    items: list[WorkspaceAccess]


@router.get("/subject", response_model=SubjectView)
def subject_access(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_ACCESS_READ))],
    store: Store,
    access: Access,
    directory: Directory,
    groups: Groups,
    kind: Literal["person", "group"],
    id: Annotated[str, Query(min_length=1, max_length=80)],
    # FastAPI reads `project` without mutating it.
    project: Annotated[list[str], Query(max_length=50)] = [],  # noqa: B006
    scope: Literal["access", "selected"] = "access",
    q: Annotated[str, Query(max_length=80)] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=25)] = 10,
) -> SubjectView:
    """What one person or group can do, workspace by workspace and collection by collection, and why.

    The WorkOS cost is one call for the subject's own roles, one for the groups it is in, and one per such group,
    however many workspaces exist; filtering, searching and paging then happen here."""
    tenant_id = user.tenant_id
    known = members.org_groups(groups, tenant_id)
    org_permissions: frozenset[str] = frozenset()
    in_groups: list[GroupInput] = []
    member_rows: list[Person] = []

    if kind == "person":
        everyone = {
            m.user_id: m
            for m in members.workos(
                lambda: run_sync(directory.members, tenant_id), ACCESS_INSPECTOR
            )
        }
        person = everyone.get(id)
        if person is None:
            raise HTTPException(404, "Not found.")
        org_permissions = ORG_ROLE_PERMISSIONS.get(person.role, frozenset())

        async def person_side() -> tuple[list[Any], list[tuple[str, list[Any]]]]:
            direct = await access.assignments(person.membership_id)
            group_ids = [
                g for g in await access.membership_groups(person.membership_id) if g in known
            ]
            listed = await _gather(group_ids, access.group_assignments)
            return direct, list(zip(group_ids, listed, strict=True))

        direct, via = members.workos(lambda: run_sync(person_side), ACCESS_INSPECTOR)
        in_groups = [GroupInput(gid, known[gid].name, assigned) for gid, assigned in via]
        info = SubjectInfo(
            kind="person", id=id, name=person.name, email=person.email, org_role=person.role
        )
    else:
        group = known.get(id)
        if group is None:
            raise HTTPException(404, "Not found.")
        direct = members.workos(lambda: run_sync(access.group_assignments, id), ACCESS_INSPECTOR)
        roster = members.workos(lambda: run_sync(groups.members, tenant_id, id), ACCESS_INSPECTOR)
        named = {
            m.user_id: m
            for m in members.workos(
                lambda: run_sync(directory.members, tenant_id), ACCESS_INSPECTOR
            )
        }
        member_rows = [
            Person(
                id=m.user_id,
                membership_id=m.membership_id,
                name=named[m.user_id].name if m.user_id in named else None,
                email=named[m.user_id].email if m.user_id in named else None,
                org_role=named[m.user_id].role if m.user_id in named else "member",
            )
            for m in (roster or [])
        ]
        info = SubjectInfo(kind="group", id=id, name=group.name)

    everything = build_items(
        projects=store.list_projects(),
        collections=store.list_collections(),
        direct=direct,
        groups=in_groups,
        org_permissions=org_permissions,
    )
    chosen = select(everything, only=project, scope=scope, query=q)
    start = (page - 1) * page_size
    return SubjectView(
        subject=info,
        groups=[Named(id=g.group_id, name=g.name) for g in in_groups],
        members=member_rows,
        summary=summarize(everything, groups=len(in_groups)),
        page=page,
        page_size=page_size,
        total=len(chosen),
        filtered=bool(project),
        items=chosen[start : start + page_size],
    )
