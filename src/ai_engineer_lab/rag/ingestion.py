"""Turn an uploaded file into an indexed, tracked, owned document.

One implementation for both ways in: the synchronous ``POST /rag/documents`` and the background
``ingest.document`` job. They must behave the same (same chunks, same MLflow run, same owner in the
authorization seam), so the body lives here rather than in either caller.

Idempotent by construction: the document id is a hash of the organization and the file's content, the
index is an upsert, and the chunks are replaced in one transaction. Running it twice (a retry after a
crash, an administrator's replay) leaves exactly one document.
"""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import mlflow

from ai_engineer_lab.authz import Resource, ResourceType
from ai_engineer_lab.authz.sync import grant_sync
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.splitting import Splitting, server_default, validated
from ai_engineer_lab.rag import workspace_folders
from ai_engineer_lab.rag.blob_store import BlobStore
from ai_engineer_lab.rag.chunking import chunk_document
from ai_engineer_lab.rag.documents import extract_documents
from ai_engineer_lab.rag.tenant_store import (
    DEFAULT_COLLECTION,
    DuplicateContent,
    IndexedDocument,
    TenantPgVectorStore,
)
from ai_engineer_lab.rag.versioning import Change, page_count
from ai_engineer_lab.tracking.experiments import EXPERIMENT_INGESTION
from ai_engineer_lab.tracking.workspaces import (
    tenant_mlflow_workspace,
    workspace_experiment_id,
)

# (stage, done, total): called between steps so that a job can show progress and notice a cancel request.
Progress = Callable[[str, int | None, int | None], None]


def _ignore(stage: str, done: int | None, total: int | None) -> None:
    return None


def _original_folder(
    store: TenantPgVectorStore, tenant_id: str, collection_id: str | None, origin: str
) -> str | None:
    """The workspace folder for the original of a document going into ``collection_id``; None for a collection outside
    any workspace (and for the default one), which keeps the legacy key. Raises ``CollectionNotFound`` early."""
    if not collection_id or collection_id == DEFAULT_COLLECTION:
        return None
    project_id = store.get_collection(collection_id).project_id
    if project_id is None:
        return None
    if origin == "watch":
        return workspace_folders.watch_originals_folder(tenant_id, project_id)
    return workspace_folders.uploads_folder(tenant_id, project_id)


_INGEST_DOCUMENT_OPTIONS = frozenset(
    {
        "settings",
        "store",
        "tenant_id",
        "user_id",
        "filename",
        "content",
        "progress",
        "run_tags",
        "user_role",
        "job_id",
        "correlation_id",
        "blob_store",
        "collection_id",
        "origin",
        "splitting",
    }
)


def _prepare_document_payload(
    *,
    settings: Settings,
    store: TenantPgVectorStore,
    tenant_id: str,
    filename: str,
    content: bytes,
    content_sha256: str,
    effective: Splitting,
    progress: Progress,
    blob_store: BlobStore | None,
    collection_id: str | None,
    origin: str,
) -> tuple[list[Any], list[Any], str | None]:
    twin = store.find_duplicate(content_sha256, filename=filename, collection_id=collection_id)
    if twin is not None:
        raise DuplicateContent(twin)
    progress("extracting", None, None)
    extracted = extract_documents(filename, content, max_chars=settings.rag_max_extracted_chars)
    progress("chunking", 0, len(extracted))
    chunks = [
        chunk
        for document in extracted
        for chunk in chunk_document(
            document,
            strategy="paragraph",
            chunk_size=effective.chunk_size,
            chunk_overlap=effective.chunk_overlap,
        )
    ]
    stored_key = None
    if blob_store is not None:
        folder = _original_folder(store, tenant_id, collection_id, origin)
        progress("storing", None, None)
        # Before the database: a version row never points at an original that is not there. A crash in
        # between leaves an unreferenced object, harmless and found by the blob audit.
        stored_key = blob_store.put(
            tenant_id=tenant_id,
            content_sha256=content_sha256,
            content=content,
            content_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
            folder=folder,
            filename=filename,
        )
    return extracted, chunks, stored_key


def _log_ingestion_run(
    *,
    document: IndexedDocument,
    store: TenantPgVectorStore,
    file_type: str,
    effective: Splitting,
    content_bytes: int,
    content_sha256: str,
    extracted_sections: int | None,
    user_role: str | None,
    run_tags: Mapping[str, str] | None,
) -> None:
    mlflow.log_params(
        {
            "file_type": file_type,
            "chunk_strategy": "paragraph",
            "chunk_size": effective.chunk_size,
            "chunk_overlap": effective.chunk_overlap,
            "embedding": type(store.embedder).__name__,
        }
    )
    metrics: dict[str, float] = {
        "file_bytes": float(content_bytes),
        "chunk_count": float(document.chunk_count),
        "chunks_reused": float(document.chunks_reused),
        "chunks_embedded": float(document.chunks_embedded),
    }
    # Nothing was extracted for bytes that were already the current version.
    if extracted_sections is not None:
        metrics["extracted_sections"] = float(extracted_sections)
    mlflow.log_metrics(metrics)
    tags = {
        "document_id": document.document_id,
        "document_version": str(document.version),
        "document_change": str(document.change),
        "content_sha256": content_sha256,
        "published": str(document.published_version == document.version).lower(),
    }
    if user_role:
        tags["uploaded_by_role"] = user_role
    mlflow.set_tags(tags)
    for key, value in (run_tags or {}).items():
        mlflow.set_tag(key, value)


def ingest_document(**options: Any) -> tuple[IndexedDocument, str]:
    """Extract, chunk and index ``content`` as the next version of the document named ``filename``; keep the
    original (when a blob store is configured); record it in an MLflow run; make ``user_id`` the owner of a new
    document.

    Bytes identical to the current version change nothing (``document.change == UNCHANGED``). Raises
    ``DocumentExtractionError`` if the file cannot be read (before anything is written), ``DuplicateContent`` when the
    same bytes are already indexed under another name in the collection (before anything is read or embedded), ``BlobStoreUnavailable``
    when the original cannot be stored, and whatever the store or MLflow raise. Returns the document and the MLflow
    workspace it was tracked in.

    ``origin`` says where the original is kept when the collection is in a workspace: ``"upload"`` (the Documents
    screen) in the workspace's uploads folder, ``"watch"`` (the folder watcher) under its watch folder. A collection
    outside any workspace keeps the legacy ``blobs/`` key.

    ``splitting`` is the passage length and overlap a person chose for this file (core/splitting.py); without it the server's
    default (``RAG_CHUNK_SIZE``, ``RAG_CHUNK_OVERLAP``) applies. A choice is checked here again, because a queued job carries it:
    ``SplittingError`` before anything is read. The splitting is kept on the version, and the same bytes uploaded again with a
    different splitting are a new version with new passages, not "unchanged".
    """
    unexpected = set(options) - _INGEST_DOCUMENT_OPTIONS
    if unexpected:
        names = ", ".join(sorted(unexpected))
        raise TypeError(f"ingest_document() got unexpected keyword argument(s): {names}")
    settings: Settings = options["settings"]
    store: TenantPgVectorStore = options["store"]
    tenant_id: str = options["tenant_id"]
    user_id: str = options["user_id"]
    filename: str = options["filename"]
    content: bytes = options["content"]
    progress: Progress = options.get("progress", _ignore)
    run_tags: Mapping[str, str] | None = options.get("run_tags")
    user_role: str | None = options.get("user_role")
    job_id: str | None = options.get("job_id")
    correlation_id: str | None = options.get("correlation_id")
    blob_store: BlobStore | None = options.get("blob_store")
    collection_id: str | None = options.get("collection_id")
    origin: str = options.get("origin", "upload")
    splitting: Splitting | None = options.get("splitting")
    if splitting is not None:
        validated(splitting.chunk_size, splitting.chunk_overlap)
    default_splitting = server_default(settings)
    effective = splitting if splitting is not None else default_splitting
    content_sha256 = hashlib.sha256(content).hexdigest()
    file_type = Path(filename).suffix.lower().lstrip(".")

    # Duplicates are recognised from the hash alone, *before* any real work (extracting, embedding, storing,
    # logging an MLflow run). The same bytes under the same name are already the current version (``unchanged``);
    # under another name in the same collection they raise ``DuplicateContent``.
    unchanged = store.find_unchanged(filename, content_sha256, effective, assumed=default_splitting)
    extracted: list[Any] = []
    chunks: list[Any] = []
    stored_key: str | None = None
    if unchanged is None:
        extracted, chunks, stored_key = _prepare_document_payload(
            settings=settings,
            store=store,
            tenant_id=tenant_id,
            filename=filename,
            content=content,
            content_sha256=content_sha256,
            effective=effective,
            progress=progress,
            blob_store=blob_store,
            collection_id=collection_id,
            origin=origin,
        )

    with tenant_mlflow_workspace(settings, tenant_id) as workspace:
        experiment_id = workspace_experiment_id(EXPERIMENT_INGESTION)
        with mlflow.start_run(experiment_id=experiment_id, run_name="document-upload"):
            if unchanged is not None:
                document = unchanged
            else:
                progress("indexing", 0, len(chunks))
                document = store.index_document(
                    filename=filename,
                    content_sha256=content_sha256,
                    size_bytes=len(content),
                    created_by=user_id,
                    chunks=chunks,
                    uploaded_by_role=user_role,
                    page_count=page_count([section.metadata for section in extracted]),
                    file_type=file_type,
                    blob_key=stored_key,
                    job_id=job_id,
                    correlation_id=correlation_id,
                    publish=settings.rag_auto_publish,
                    collection_id=collection_id,
                    splitting=effective,
                    assumed_splitting=default_splitting,
                )
            if document.change in (Change.CREATED, Change.RESTORED):
                # The owner is whoever created the document; later versions (and restoring it) do not change it.
                owner = document.created_by
                grant_sync(
                    Resource(ResourceType.DOCUMENT, document.document_id, tenant_id, owner), owner
                )
            _log_ingestion_run(
                document=document,
                store=store,
                file_type=file_type,
                effective=effective,
                content_bytes=len(content),
                content_sha256=content_sha256,
                extracted_sections=len(extracted) if unchanged is None else None,
                user_role=user_role,
                run_tags=run_tags,
            )
    return document, workspace
