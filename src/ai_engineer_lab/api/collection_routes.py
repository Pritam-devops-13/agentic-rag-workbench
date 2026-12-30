"""Collections: sets of documents inside a workspace, read and written by the workspace's people (docs/permission_aware_rag.md).

A collection is a row (name, the workspace it sits in) plus a WorkOS resource of type ``collection`` under that
workspace. The workspace's roles carry down to it: every member reads and writes, an owner also manages. There is no
narrower audience and no grant on a single collection (decided 2026-11-03): for fewer people, make another workspace.
Collections created before that (directly under the organization) stay readable until they are moved into a workspace
(``scripts/move_documents_to_workspace.py``). Reading is enforced where documents are searched and listed
(``scoped_store``); everything here is the management of collections.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import collection_resource, document_as_resource
from ai_engineer_lab.api.collection_access import (
    MANAGE,
    WRITE,
    collections_with,
    narrowed_parents,
    scoped_store,
)
from ai_engineer_lab.api.dependencies import (
    collection_access_dependency,
    org_groups_dependency,
    tenant_document_store_dependency,
)
from ai_engineer_lab.api.feature_flags import DOCUMENTS, require_feature
from ai_engineer_lab.api.org_groups import OrgGroups
from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz.conversation_cleanup import remove_shared_resource
from ai_engineer_lab.authz.resource_access import ResourceAccess
from ai_engineer_lab.authz.sync import authorize_sync, can_sync, run_sync
from ai_engineer_lab.rag.tenant_store import (
    DEFAULT_COLLECTION,
    RESTRICTED,
    Collection,
    CollectionNameTaken,
    CollectionNotEmpty,
    CollectionNotFound,
    ProjectNotFound,
    TenantPgVectorStore,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/rag/collections",
    tags=["collections"],
    dependencies=[Depends(require_feature(DOCUMENTS))],
)

Store = Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)]
Access = Annotated[ResourceAccess, Depends(collection_access_dependency)]
Groups = Annotated[OrgGroups, Depends(org_groups_dependency)]
Visibility = Literal["org", "restricted"]
NOT_FOUND = "Not found."


class CollectionCan(BaseModel):
    """What the caller may do with this collection. The server decides; a screen shows only what will work."""

    write: bool  # upload into it, replace and delete its documents
    manage: bool  # rename, move, delete (and move its documents)


class CollectionResponse(BaseModel):
    id: str
    name: str
    visibility: Visibility
    project_id: str | None = None
    document_count: int = 0
    can: CollectionCan | None = None


class CreateCollectionRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    # A collection always belongs to a workspace (docs/access_requests.md): its people are the workspace's people.
    project_id: str = Field(..., pattern=r"^[0-9a-f]{32}$")


class UpdateCollectionRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)


class MoveCollectionRequest(BaseModel):
    # A collection is always in a workspace, so it can move to another one but not out to the organization.
    project_id: str = Field(..., pattern=r"^[0-9a-f]{32}$")


class MoveDocumentRequest(BaseModel):
    document_id: str = Field(..., min_length=1, max_length=200)


def _response(collection: Collection, can: CollectionCan | None = None) -> CollectionResponse:
    return CollectionResponse(
        id=collection.collection_id,
        name=collection.name,
        visibility=collection.visibility,  # type: ignore[arg-type]
        project_id=collection.project_id,
        document_count=collection.document_count,
        can=can,
    )


def _record(event: str, user: AuthenticatedUser, collection_id: str, **fields: Any) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "collection_id": collection_id,
                **fields,
            }
        },
    )


def _as_resource(collection: Collection, tenant_id: str) -> Resource:
    return Resource(
        ResourceType.COLLECTION,
        collection.collection_id,
        tenant_id,
        shared=collection.collection_id != DEFAULT_COLLECTION,
        collection_open=not collection.restricted,
    )


def _need_project_edit(
    store: TenantPgVectorStore, user: AuthenticatedUser, project_id: str
) -> None:
    """Putting a collection in a workspace needs the right to edit that workspace; a workspace the person cannot even
    see is "not found"."""
    try:
        store.get_project(project_id)
    except ProjectNotFound:
        raise HTTPException(404, NOT_FOUND) from None
    authorize_sync(
        user,
        Action.PROJECT_EDIT,
        Resource(ResourceType.PROJECT, project_id, user.tenant_id, shared=True),
    )


def _parent(project_id: str | None) -> tuple[str, str] | None:
    return ("project", project_id) if project_id else None


# ── the collections ──────────────────────────────────────────────────────────


@router.post("", response_model=CollectionResponse, status_code=201)
def create_collection(
    body: CreateCollectionRequest,
    user: Annotated[AuthenticatedUser, Depends(require(Action.COLLECTION_LIST))],
    store: Store,
    access: Access,
) -> CollectionResponse:
    """Create a collection in a workspace; it takes the right to edit that workspace (every member and owner has it,
    and so does an administrator). Whoever is in the workspace reads and writes it: there is no narrower audience."""
    _need_project_edit(store, user, body.project_id)
    visibility = RESTRICTED  # governed by WorkOS: only the workspace's people (and administrators)
    try:
        collection = store.create_collection(
            body.name, created_by=user.user_id, visibility=visibility, project_id=body.project_id
        )
    except CollectionNameTaken:
        raise HTTPException(409, "A collection with that name already exists.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        members.workos(
            lambda: run_sync(
                access.ensure_resource,
                user.tenant_id,
                collection.collection_id,
                collection.name,
                _parent(collection.project_id),
            ),
            "Collections",
        )
    except HTTPException:
        # The row without its WorkOS resource would be a collection nobody could open: take it back.
        try:
            store.delete_collection(collection.collection_id)
        except Exception as exc:
            logger.warning("collection rollback failed: %s", type(exc).__name__)
        raise
    _record(
        "collection_created",
        user,
        collection.collection_id,
        visibility=visibility,
        project_id=body.project_id,
    )
    return _response(collection, CollectionCan(write=True, manage=True))


@router.get("", response_model=list[CollectionResponse])
def list_collections(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(require(Action.COLLECTION_LIST))],
    store: Store,
) -> list[CollectionResponse]:
    """The collections the caller may read (the others are not even listed), each with what they may do in it."""
    visible = scoped_store(request, user, store).list_collections()
    access = getattr(request.app.state, "collection_access", None)
    real = [c for c in visible if c.collection_id != DEFAULT_COLLECTION]
    can_write: set[str] = set()
    can_manage: set[str] = set()
    if real and access is not None:

        async def asked() -> tuple[set[str], set[str]]:
            parents = await narrowed_parents(user, access, user.tenant_id, real)
            return (
                await collections_with(user, access, parents, WRITE),
                await collections_with(user, access, parents, MANAGE),
            )

        try:
            can_write, can_manage = run_sync(asked)
        except Exception as exc:  # the list still works; the buttons just do not show
            logger.warning("collection permissions unavailable: %s", type(exc).__name__)
    out = []
    for c in visible:
        if c.collection_id == DEFAULT_COLLECTION:
            can = CollectionCan(
                write=True,
                manage=can_sync(user, Action.COLLECTION_MANAGE, _as_resource(c, user.tenant_id)),
            )
        else:
            can = CollectionCan(
                write=c.collection_id in can_write or c.collection_id in can_manage,
                manage=c.collection_id in can_manage,
            )
        out.append(_response(c, can))
    return out


@router.get("/{collection_id}", response_model=CollectionResponse)
def get_collection(
    collection_id: str,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.COLLECTION_READ, resource=collection_resource))
    ],
    store: Store,
) -> CollectionResponse:
    collection = store.get_collection(collection_id)
    resource = _as_resource(collection, user.tenant_id)
    return _response(
        collection,
        CollectionCan(
            write=can_sync(user, Action.COLLECTION_WRITE, resource),
            manage=can_sync(user, Action.COLLECTION_MANAGE, resource),
        ),
    )


ManageCollection = Annotated[
    AuthenticatedUser, Depends(require(Action.COLLECTION_MANAGE, resource=collection_resource))
]


@router.patch("/{collection_id}", response_model=CollectionResponse)
def update_collection(
    collection_id: str, body: UpdateCollectionRequest, user: ManageCollection, store: Store
) -> CollectionResponse:
    """Rename it."""
    try:
        collection = store.get_collection(collection_id)
        if body.name is not None:
            collection = store.rename_collection(collection_id, body.name)
    except CollectionNameTaken:
        raise HTTPException(409, "A collection with that name already exists.") from None
    except CollectionNotFound:
        raise HTTPException(404, NOT_FOUND) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.name is not None:
        _record("collection_updated", user, collection_id, visibility=collection.visibility)
    return _response(collection)


@router.post("/{collection_id}/move", response_model=CollectionResponse)
def move_collection(
    collection_id: str,
    body: MoveCollectionRequest,
    user: ManageCollection,
    store: Store,
    access: Access,
) -> CollectionResponse:
    """Move the collection to another workspace: that workspace's people then reach it and the old one's no longer do,
    at once."""
    _need_project_edit(store, user, body.project_id)
    try:
        before = store.get_collection(collection_id)
        moved = store.move_collection(collection_id, body.project_id)
    except CollectionNotFound:
        raise HTTPException(404, NOT_FOUND) from None
    except ProjectNotFound:
        raise HTTPException(404, NOT_FOUND) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        members.workos(
            lambda: run_sync(
                access.move_resource, user.tenant_id, collection_id, _parent(body.project_id)
            ),
            "Collections",
        )
    except HTTPException:
        # WorkOS still has the old parent: put the row back so the two agree.
        try:
            store.move_collection(collection_id, before.project_id)
        except Exception as exc:
            logger.warning("collection move rollback failed: %s", type(exc).__name__)
        raise
    _record(
        "collection_moved",
        user,
        collection_id,
        from_project=before.project_id,
        to_project=body.project_id,
    )
    return _response(moved)


@router.delete("/{collection_id}", status_code=204)
def delete_collection(
    collection_id: str,
    user: ManageCollection,
    store: Store,
    access: Access,
    groups: Groups,
) -> None:
    """Delete an empty collection and every role on it. Move or purge its documents first."""
    try:
        store.delete_collection(collection_id)
    except CollectionNotEmpty as exc:
        raise HTTPException(409, str(exc)) from exc
    except CollectionNotFound:
        raise HTTPException(404, NOT_FOUND) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        run_sync(remove_shared_resource, access, groups, user.tenant_id, collection_id)
    except Exception as exc:
        # The row is gone, so nobody can open it; the leftover WorkOS resource is clutter the cleanup script removes.
        logger.warning("collection cleanup deferred: %s", type(exc).__name__)
    _record("collection_deleted", user, collection_id)


# ── moving a document in ─────────────────────────────────────────────────────


@router.post("/{collection_id}/documents", response_model=CollectionResponse)
def move_document_here(
    collection_id: str,
    body: MoveDocumentRequest,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.COLLECTION_WRITE, resource=collection_resource))
    ],
    store: Store,
) -> CollectionResponse:
    """Move a document into this collection. It needs the right to write here and the right to take the document out
    of where it is (the one that decides who may publish it), because moving changes who can read it."""
    try:
        document = store.get_document(body.document_id)
    except KeyError:
        raise HTTPException(404, NOT_FOUND) from None
    authorize_sync(
        user, Action.DOCUMENT_PUBLISH, document_as_resource(document, user.tenant_id, store)
    )
    try:
        store.move_document(
            body.document_id, collection_id, actor_id=user.user_id, actor_role=user.role
        )
    except (CollectionNotFound, KeyError):
        raise HTTPException(404, NOT_FOUND) from None
    _record(
        "document_moved",
        user,
        collection_id,
        document_id=body.document_id,
        from_collection=document.collection_id,
    )
    return _response(store.get_collection(collection_id))
