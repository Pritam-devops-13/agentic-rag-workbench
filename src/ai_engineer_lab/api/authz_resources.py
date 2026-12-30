"""Dependencies that load the ``Resource`` an object-scoped action targets.

Each loader fails closed: an object that cannot be positively placed in the
caller's tenant is "not found", never a guess. The 404 body matches the one
``AuthorizationError`` produces for concealed denials, so a missing object and
someone else's object are indistinguishable to the caller.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any

import anyio.to_thread
from fastapi import Depends, HTTPException, Request

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    chat_store_dependency,
    hitl_store_dependency,
    job_repository_dependency,
    tenant_document_store_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.job_support import db_call
from ai_engineer_lab.authz import AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz.ownership import get_thread_owner
from ai_engineer_lab.jobs.repository import JobRepository
from ai_engineer_lab.persistence.chat_store import ChatStore
from ai_engineer_lab.rag.tenant_store import (
    DEFAULT_COLLECTION,
    Collection,
    CollectionNotFound,
    IndexedDocument,
    ProjectNotFound,
    TenantPgVectorStore,
)

_CONVERSATION_ID = re.compile(r"^[0-9a-f]{32}$")


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found.")


def document_resource(
    document_id: str,
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    store: Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)],
) -> Resource:
    """A tenant document. The store is already tenant-scoped, so a document in
    another tenant simply does not exist here."""
    try:
        document = store.get_document(document_id)
    except KeyError:
        raise _not_found() from None
    return document_as_resource(document, tenant_id, store)


def document_as_resource(
    document: IndexedDocument,
    tenant_id: str,
    store: TenantPgVectorStore,
    collections: dict[str, Collection] | None = None,
) -> Resource:
    """A document as the seam sees it: with the collection that governs it, when WorkOS (not the role table) decides
    who may change it. That is a restricted collection, or any collection inside a workspace. A document in the default
    collection, or in an open collection directly under the organization, follows the role table as it always did.

    A document whose collection no longer exists is treated as governed with nobody allowed: it fails closed.
    ``collections`` lets a list build many resources from one query."""
    via: str | None = None
    open_to_all = False
    if document.collection_id != DEFAULT_COLLECTION:
        try:
            collection = (
                collections[document.collection_id]
                if collections is not None and document.collection_id in collections
                else store.get_collection(document.collection_id)
            )
        except (CollectionNotFound, KeyError):
            via = document.collection_id
        else:
            if collection.governed:
                via, open_to_all = collection.collection_id, not collection.restricted
    return Resource(
        ResourceType.DOCUMENT,
        document.document_id,
        tenant_id,
        document.created_by,
        via_collection=via,
        collection_open=open_to_all,
    )


def collection_resource(
    collection_id: str,
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    store: Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)],
) -> Resource:
    """A collection of the caller's organization. The default collection has no WorkOS resource (it is open to
    everyone and changed by the role table); every other one does."""
    try:
        collection = store.get_collection(collection_id)
    except CollectionNotFound:
        raise _not_found() from None
    return Resource(
        ResourceType.COLLECTION,
        collection.collection_id,
        tenant_id,
        shared=collection.collection_id != DEFAULT_COLLECTION,
        collection_open=not collection.restricted,
    )


def project_resource(
    project_id: str,
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    store: Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)],
) -> Resource:
    """A workspace of the caller's organization."""
    try:
        store.get_project(project_id)
    except ProjectNotFound:
        raise _not_found() from None
    return Resource(ResourceType.PROJECT, project_id, tenant_id, shared=True)


def document_history_resource(
    document_id: str,
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    store: Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)],
) -> Resource:
    """A tenant document including a deleted one: its history stays readable (and purgeable) after deletion."""
    try:
        document = store.get_document(document_id, include_deleted=True)
    except KeyError:
        raise _not_found() from None
    return document_as_resource(document, tenant_id, store)


def conversation_resource(
    conversation_id: str,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    store: Annotated[ChatStore, Depends(chat_store_dependency)],
) -> Resource:
    """A saved conversation of the caller's organization. Another organization's conversation, and an id that is
    not even well formed, are both simply not found. Whose it is within the organization is the seam's decision."""
    if not _CONVERSATION_ID.fullmatch(conversation_id):
        raise _not_found()
    try:
        conversation = store.get_conversation(conversation_id)
    except KeyError:
        raise _not_found() from None
    return Resource(
        ResourceType.CONVERSATION,
        conversation.id,
        user.tenant_id,
        conversation.owner_id,
        shared=conversation.shared,
    )


def channel_resource(
    channel_id: str,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    store: Annotated[ChatStore, Depends(chat_store_dependency)],
) -> Resource:
    """A channel of the caller's organization. An id from another organization, one that is not even well formed and a
    personal conversation's id are all simply not found; whether the caller is in it is the seam's decision."""
    if not _CONVERSATION_ID.fullmatch(channel_id):
        raise _not_found()
    try:
        channel = store.get_channel(channel_id)
    except KeyError:
        raise _not_found() from None
    return Resource(ResourceType.CHANNEL, channel.id, user.tenant_id, shared=True)


async def job_resource(
    job_id: str,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    repository: Annotated[JobRepository, Depends(job_repository_dependency)],
) -> Resource:
    """A background job of the caller's organization. Another organization's job, and a job id that is not even
    well formed, are both simply not found."""
    try:
        uuid.UUID(job_id)
    except ValueError:
        raise _not_found() from None
    job = await db_call(repository.get_job, job_id, tenant_id=user.tenant_id)
    if job is None:
        raise _not_found()
    return Resource(ResourceType.JOB, job.job_id, user.tenant_id, job.created_by)


def budget_resource(
    user_id: str,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
) -> Resource:
    """A user's token budget. The path user is the owner; the check compares it
    with the caller, so reading anyone else's budget is denied (and concealed)."""
    return Resource(ResourceType.BUDGET, user_id, user.tenant_id, owner_id=user_id)


async def _load_hitl_thread(thread_id: object, user: AuthenticatedUser, store: Any) -> Resource:
    if not isinstance(thread_id, str) or not thread_id:
        raise HTTPException(status_code=422, detail="thread_id is required.")
    owner = await anyio.to_thread.run_sync(
        lambda: get_thread_owner(store, tenant_id=user.tenant_id, thread_id=thread_id)
    )
    if owner is None:
        raise _not_found()
    return Resource(ResourceType.HITL_THREAD, thread_id, user.tenant_id, owner)


async def hitl_thread_from_body(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
) -> Resource:
    """The thread named by ``thread_id`` in a JSON body (resume, rewind).

    Reading the body here does not consume it: Starlette caches the parsed JSON
    on the request, so the route's own Pydantic model still receives it.
    """
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=422, detail="A JSON body is required.") from None
    thread_id = body.get("thread_id") if isinstance(body, dict) else None
    return await _load_hitl_thread(thread_id, user, store)


async def hitl_thread_from_query(
    thread_id: str,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
) -> Resource:
    """The thread named by the ``thread_id`` query parameter (history)."""
    return await _load_hitl_thread(thread_id, user, store)
