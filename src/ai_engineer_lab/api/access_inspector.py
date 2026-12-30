"""One person's or one group's access in detail, workspace by workspace (administrators' "Check access" view).

Pure: it is handed what WorkOS said (the subject's direct roles, the roles of the groups it is in, the organization role)
and what the database knows (workspaces and collections), and works out, for each workspace and each collection, the
strongest role, everything the subject can do there, and *why* (every source: a direct role, a group, the workspace,
the organization role, or the collection being open to everyone).

Cost does not grow with the number of workspaces: the inputs are one list of assignments per subject and per group the
subject is in, however many workspaces exist. Filtering and paging happen here, on the server, so a page only carries
the workspaces on it.

The permissions shown are those the roles define (``authz.resource_access``), mirroring the WorkOS dashboard. They are
what the role grants, not a live answer for each resource.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel

from ai_engineer_lab.authz.resource_access import (
    CHILD_PERMISSIONS,
    COLLECTION,
    INHERITED_ROLE,
    KINDS,
    PROJECT,
    Assignment,
    role_permissions,
)


class ProjectLike(Protocol):
    @property
    def project_id(self) -> str: ...

    @property
    def name(self) -> str: ...


class CollectionLike(Protocol):
    @property
    def collection_id(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def visibility(self) -> str: ...

    @property
    def project_id(self) -> str | None: ...

ORGANIZATION_ITEM = (
    "organization"  # the pseudo-workspace for collections that sit directly under the organization
)
MAX_COLLECTIONS_PER_ITEM = 200
SourceKind = Literal["direct", "group", "workspace", "organization", "open"]


class Source(BaseModel):
    kind: SourceKind
    label: str | None = None  # the group's or the workspace's name
    role: str | None = None  # the role it gives here, when it gives one


class CollectionAccess(BaseModel):
    id: str
    name: str
    visibility: str
    role: str | None = None  # the strongest role from any source
    direct_role: str | None = (
        None  # the subject's own role on it, which is the only one editable here
    )
    can: list[str] = []
    permissions: list[str] = []
    sources: list[Source] = []
    has_access: bool = False


class WorkspaceAccess(BaseModel):
    id: str
    kind: Literal["project", "organization"]
    name: str
    role: str | None = None
    direct_role: str | None = None
    can: list[str] = []
    permissions: list[str] = []
    sources: list[Source] = []
    has_access: bool = False
    collections: list[CollectionAccess] = []
    collections_total: int = 0  # more than ``len(collections)`` when the list was cut


class Summary(BaseModel):
    workspaces_total: int
    workspaces_with_access: int
    collections_total: int
    collections_with_access: int
    groups: int


@dataclass(frozen=True)
class GroupInput:
    group_id: str
    name: str
    assignments: Sequence[Assignment]


@dataclass(frozen=True)
class _Contribution:
    kind: SourceKind
    label: str | None
    role: str | None
    permissions: frozenset[str]


def _of(
    type_slug: str,
    resource_id: str,
    direct: Iterable[Assignment],
    groups: Iterable[GroupInput],
    org_permissions: frozenset[str],
) -> list[_Contribution]:
    """What each source gives on one resource, by that resource's own roles (nothing inherited yet)."""
    kind = KINDS[type_slug]
    found = []
    for a in direct:
        if (a.resource_type, a.resource_id) == (type_slug, resource_id):
            found.append(_Contribution("direct", None, a.role, role_permissions(kind, a.role)))
    for group in groups:
        for a in group.assignments:
            if (a.resource_type, a.resource_id) == (type_slug, resource_id):
                found.append(
                    _Contribution("group", group.name, a.role, role_permissions(kind, a.role))
                )
    own = frozenset(p for p in org_permissions if p.startswith(f"{type_slug}:"))
    if own:
        found.append(_Contribution("organization", None, None, own))
    return found


def _strongest(kind_slug: str, contributions: Iterable[_Contribution]) -> str | None:
    keys = KINDS[kind_slug].keys
    roles = [c.role for c in contributions if c.role in keys]
    return max(roles, key=keys.index) if roles else None


def _can(kind_slug: str, permissions: Iterable[str]) -> list[str]:
    """The short names of the permissions, weakest first: ``read``, then ``write``/``edit``, then ``manage``."""
    held = set(permissions)
    return [
        permission.split(":")[1]
        for spec in KINDS[kind_slug].roles
        for permission in spec.permissions
        if permission in held
    ]


def _collection(
    collection: CollectionLike,
    workspace: list[_Contribution],
    workspace_name: str | None,
    direct: Iterable[Assignment],
    groups: Iterable[GroupInput],
    org_permissions: frozenset[str],
) -> CollectionAccess:
    cid = collection.collection_id
    own = _of("collection", cid, direct, groups, org_permissions)
    inherited = [
        _Contribution(
            "workspace",
            workspace_name,
            INHERITED_ROLE[c.role],
            CHILD_PERMISSIONS["project"][c.role],
        )
        for c in workspace
        if c.role is not None and c.role in CHILD_PERMISSIONS["project"]
    ]
    opened = (
        [_Contribution("open", None, "reader", frozenset({COLLECTION.role("reader").permission}))]
        if collection.visibility == "org"
        else []
    )
    every = [*own, *inherited, *opened]
    permissions = frozenset().union(*(c.permissions for c in every)) if every else frozenset()
    return CollectionAccess(
        id=cid,
        name=collection.name,
        visibility=collection.visibility,
        role=_strongest("collection", every),
        direct_role=_strongest("collection", [c for c in own if c.kind == "direct"]),
        can=_can("collection", permissions),
        permissions=sorted(permissions),
        sources=[Source(kind=c.kind, label=c.label, role=c.role) for c in every],
        has_access=bool(permissions),
    )


def build_items(
    *,
    projects: Sequence[ProjectLike],
    collections: Sequence[CollectionLike],
    direct: Sequence[Assignment],
    groups: Sequence[GroupInput],
    org_permissions: frozenset[str],
) -> list[WorkspaceAccess]:
    """Every workspace, and the organization-wide space, with the subject's access to each and to the collections in it.
    Sorted by name, the organization-wide space first."""
    by_project: dict[str | None, list[CollectionLike]] = {}
    for c in collections:
        by_project.setdefault(c.project_id, []).append(c)

    def item(
        id_: str,
        kind: Literal["project", "organization"],
        name: str,
        contributions: list[_Contribution],
        members: list[CollectionLike],
    ) -> WorkspaceAccess:
        rows = sorted(
            (
                _collection(
                    c,
                    contributions if kind == "project" else [],
                    name if kind == "project" else None,
                    direct,
                    groups,
                    org_permissions,
                )
                for c in members
            ),
            key=lambda r: r.name.casefold(),
        )
        permissions = (
            frozenset().union(*(c.permissions for c in contributions))
            if contributions
            else frozenset()
        )
        return WorkspaceAccess(
            id=id_,
            kind=kind,
            name=name,
            role=_strongest("project", contributions) if kind == "project" else None,
            direct_role=_strongest("project", [c for c in contributions if c.kind == "direct"])
            if kind == "project"
            else None,
            can=_can("project", permissions) if kind == "project" else [],
            permissions=sorted(permissions),
            sources=[Source(kind=c.kind, label=c.label, role=c.role) for c in contributions],
            has_access=bool(permissions) or any(r.has_access for r in rows),
            collections=rows[:MAX_COLLECTIONS_PER_ITEM],
            collections_total=len(rows),
        )

    out = [
        item(
            ORGANIZATION_ITEM,
            "organization",
            "Organization-wide",
            [],
            by_project.get(None, []),
        )
    ]
    for p in sorted(projects, key=lambda p: p.name.casefold()):
        pid = p.project_id
        out.append(
            item(
                pid,
                "project",
                p.name,
                _of("project", pid, direct, groups, org_permissions),
                by_project.get(pid, []),
            )
        )
    return out


def select(
    items: list[WorkspaceAccess],
    *,
    only: Sequence[str],
    scope: Literal["access", "selected"],
    query: str,
) -> list[WorkspaceAccess]:
    """The entries to show: the chosen workspaces (all when none are chosen), without those the subject cannot reach
    unless ``scope`` is ``selected`` and some were chosen, narrowed by a search of workspace and collection names."""
    chosen = set(only)
    picked = [i for i in items if not chosen or i.id in chosen]
    if not (scope == "selected" and chosen):
        picked = [i for i in picked if i.has_access]
    needle = query.strip().casefold()
    if not needle:
        return picked
    out = []
    for i in picked:
        if needle in i.name.casefold():
            out.append(i)
            continue
        hits = [c for c in i.collections if needle in c.name.casefold()]
        if hits:
            out.append(i.model_copy(update={"collections": hits}))
    return out


def summarize(items: Sequence[WorkspaceAccess], groups: int) -> Summary:
    projects = [i for i in items if i.kind == "project"]
    every = [c for i in items for c in i.collections]
    return Summary(
        workspaces_total=len(projects),
        workspaces_with_access=sum(1 for i in projects if i.has_access),
        collections_total=sum(i.collections_total for i in items),
        collections_with_access=sum(1 for c in every if c.has_access),
        groups=groups,
    )


__all__ = [
    "MAX_COLLECTIONS_PER_ITEM",
    "ORGANIZATION_ITEM",
    "PROJECT",
    "CollectionAccess",
    "GroupInput",
    "Source",
    "Summary",
    "WorkspaceAccess",
    "build_items",
    "select",
    "summarize",
]
