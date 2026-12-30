"""Which collections a person may read, for retrieval and for lists (docs/permission_aware_rag.md).

Open collections need no question: every member reads them. The rest is a WorkOS answer, and WorkOS lists *per parent*,
so the question is asked once for each parent that holds a restricted collection: the organization (collections directly
under it) and each workspace (collections inside it). An organization that restricts nothing never asks. The answers are
not cached: a removed grant is gone on the next request.

Fail closed: if WorkOS cannot answer, the person gets only what needs no answer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence

from fastapi import Request

from ai_engineer_lab.authz.models import AuthenticatedUser
from ai_engineer_lab.authz.resource_access import (
    COLLECTION,
    ORG_ROLE_PERMISSIONS,
    ORGANIZATION_TYPE,
    PROJECT,
    Assignment,
    ResourceAccess,
)
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.rag.tenant_store import PROJECT_PARENT, Collection, TenantPgVectorStore

logger = logging.getLogger(__name__)

READ = COLLECTION.role("reader").permission
WRITE = COLLECTION.role("contributor").permission
MANAGE = COLLECTION.role("owner").permission
PROJECT_READ = PROJECT.weakest
PROJECT_EDIT = PROJECT.role("member").permission
PROJECT_MANAGE = PROJECT.role("owner").permission
CONCURRENCY = 5


def parents_of(tenant_id: str, collections: Iterable[Collection]) -> list[tuple[str, str]]:
    """The distinct WorkOS parents of these collections: the organization and/or the workspaces they are in."""
    found = {
        (PROJECT_PARENT, c.project_id) if c.project_id else (ORGANIZATION_TYPE, tenant_id)
        for c in collections
    }
    return sorted(found)


async def collections_with(
    user: AuthenticatedUser,
    access: ResourceAccess | None,
    parents: Sequence[tuple[str, str]],
    permission: str = READ,
) -> set[str]:
    """The ids of the collections under ``parents`` the person holds ``permission`` on, however they got it (a role on
    the collection, a role through a group, or a role on its workspace). Empty when there is no WorkOS or no membership.

    Raises when WorkOS cannot answer: the caller decides what that means (retrieval treats it as "only open ones")."""
    if access is None or not user.membership_id or not parents:
        return set()
    membership = user.membership_id
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(parent: tuple[str, str]) -> list[str]:
        async with limit:
            return await access.readable_ids(membership, permission, parent)

    found = await asyncio.gather(*(one(p) for p in parents))
    return {collection_id for ids in found for collection_id in ids}


# Below this many parents the full lookup is one round of parallel calls, which beats the three rounds narrowing takes.
NARROW_ABOVE = 5


async def narrowed_parents(
    user: AuthenticatedUser,
    access: ResourceAccess,
    tenant_id: str,
    collections: Sequence[Collection],
) -> list[tuple[str, str]]:
    """The parents of ``collections`` the person could possibly hold access under, for a lookup that is cheaper than
    asking about every parent.

    A person reaches a collection inside a workspace in only three ways: a role on the workspace, a role on the
    collection itself (each held directly or through a group), or a permission their organization role holds
    organization-wide. So only the workspaces where they, or a group they are in, hold a role, the workspaces of
    collections they hold a role on, and the organization, can matter. That is a few calls whatever the number of
    workspaces. If their organization role holds any collection permission everywhere (an administrator's does), or is not
    a role the app knows, nothing can be ruled out and every parent is asked, as before. Nothing is cached."""
    everything = parents_of(tenant_id, collections)
    org_permissions = ORG_ROLE_PERMISSIONS.get(user.role)
    if (
        len(everything) <= NARROW_ABOVE
        or org_permissions is None
        or any(p.startswith("collection:") for p in org_permissions)
        or not user.membership_id
    ):
        return everything
    membership = user.membership_id
    direct = await access.assignments(membership)
    group_ids = await access.membership_groups(membership)
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(group_id: str) -> list[Assignment]:
        async with limit:
            return await access.group_assignments(group_id)

    held = list(direct)
    for assigned in await asyncio.gather(*(one(g) for g in group_ids)):
        held.extend(assigned)
    workspaces = {a.resource_id for a in held if a.resource_type == "project"}
    with_role = {a.resource_id for a in held if a.resource_type == "collection"}
    wanted = {(ORGANIZATION_TYPE, tenant_id)}
    for c in collections:
        if c.project_id and (c.project_id in workspaces or c.collection_id in with_role):
            wanted.add((PROJECT_PARENT, c.project_id))
    return [p for p in everything if p in wanted]


async def readable_collections(
    user: AuthenticatedUser,
    access: ResourceAccess | None,
    tenant_id: str,
    restricted: Sequence[Collection],
) -> set[str]:
    """The restricted collections the person may read, failing closed: any error means none of them (so only the open
    collections are searched). If narrowing cannot be done the full lookup is tried before giving up."""
    if access is None or not restricted:
        return set()
    try:
        try:
            parents = await narrowed_parents(user, access, tenant_id, restricted)
        except Exception as exc:
            logger.warning(
                "access narrowing failed, asking about every parent: %s", type(exc).__name__
            )
            parents = parents_of(tenant_id, restricted)
        return await collections_with(user, access, parents, READ)
    except Exception as exc:
        logger.warning(
            "collection access could not be read, searching open collections only: %s",
            type(exc).__name__,
        )
        return set()


def workspace_store(
    request: Request, user: AuthenticatedUser, store: TenantPgVectorStore, project_id: str
) -> TenantPgVectorStore:
    """The store as a channel of this workspace sees it for this person: the collections inside the workspace that they
    may read, and nothing else (not the default collection, not the open ones outside the workspace, not restricted ones
    elsewhere). A channel's answers are read by everyone in the workspace, so they may draw only on what the workspace
    itself holds. Fails closed: if WorkOS cannot answer, only the workspace's open collections remain."""
    inside = [c for c in store.list_collections() if c.project_id == project_id]
    restricted = [c for c in inside if c.restricted]
    readable: set[str] = set()
    if restricted:
        access = getattr(request.app.state, "collection_access", None)
        readable = run_sync(readable_collections, user, access, user.tenant_id, restricted)
    kept_restricted = [c.collection_id for c in restricted if c.collection_id in readable]
    allowed = [c.collection_id for c in inside if not c.restricted] + kept_restricted
    return store.visible_to(kept_restricted).within(allowed)


def scoped_store(
    request: Request, user: AuthenticatedUser, store: TenantPgVectorStore
) -> TenantPgVectorStore:
    """The store as this person may see it: the open collections plus the restricted ones WorkOS says they may read.
    An organization with no restricted collection never asks WorkOS. If WorkOS cannot answer, only the open ones."""
    restricted = store.restricted_collections()
    if not restricted:
        return store.visible_to([])
    access = getattr(request.app.state, "collection_access", None)
    readable = run_sync(readable_collections, user, access, user.tenant_id, restricted)
    return store.visible_to([c.collection_id for c in restricted if c.collection_id in readable])
