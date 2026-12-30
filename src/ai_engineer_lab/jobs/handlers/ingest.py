"""``ingest.document``: index an uploaded file in the background.

The same ``ingest_document`` the synchronous upload calls, so a document indexed by a job is indistinguishable
from one indexed in the request. Failures are classified by ``classify``: an unreadable file or a deleted
experiment fails the job at once with a message the user can act on; a database or MLflow outage is retried.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.splitting import SplittingError, from_payload
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import PermanentError
from ai_engineer_lab.jobs.registry import register
from ai_engineer_lab.rag.blob_store import default_blob_store
from ai_engineer_lab.rag.ingestion import ingest_document
from ai_engineer_lab.rag.tenant_store import (
    CollectionMismatch,
    CollectionNotFound,
    DuplicateContent,
    ProjectNotFound,
    postgres_tenant_vector_store,
)
from ai_engineer_lab.rag.vector_store import HashingEmbedder

JOB_TYPE = "ingest.document"


@register(JOB_TYPE)
def ingest(ctx: JobContext) -> dict[str, Any]:
    content = ctx.blob()
    if content is None:
        raise PermanentError(
            "file_missing", "The uploaded file is no longer available. Upload it again."
        )
    expected = ctx.payload.get("content_sha256")
    if expected and hashlib.sha256(content).hexdigest() != expected:
        # What was stored is not what was uploaded: indexing it would index the wrong document.
        raise PermanentError(
            "file_corrupt", "The stored file does not match the upload. Upload it again."
        )

    tenant_id = ctx.job.tenant_id
    settings = get_settings()
    role = ctx.payload.get("uploaded_by_role")
    collection = ctx.payload.get("collection_id")
    watch_project = ctx.payload.get("watch_project_id")
    origin = "watch" if ctx.payload.get("origin") == "watch" else "upload"
    try:
        # What the person chose on the Documents screen when they uploaded; absent for the folder watcher and older jobs.
        splitting = from_payload(ctx.payload.get("splitting"))
    except SplittingError as exc:
        raise PermanentError("invalid_splitting", str(exc)) from None
    try:
        with postgres_tenant_vector_store(HashingEmbedder(), tenant_id) as store:
            if watch_project:
                # A file dropped in a workspace's watch folder goes into that workspace's watch collection.
                try:
                    project = store.get_project(str(watch_project))
                except ProjectNotFound:
                    raise PermanentError(
                        "workspace_not_found",
                        "The workspace named by the watch folder does not exist. Check the folder name "
                        "(it is the workspace's id), or ask an administrator.",
                    ) from None
                if not project.watch_collection_id:
                    raise PermanentError(
                        "watch_collection_missing",
                        f"Workspace {project.name!r} has no watch collection yet. An administrator can create it "
                        "with scripts/move_documents_to_workspace.py --ensure-watch-collections, "
                        "then drop the file again.",
                    )
                collection = project.watch_collection_id
            document, workspace = ingest_document(
                settings=settings,
                store=store,
                tenant_id=tenant_id,
                user_id=ctx.job.created_by,
                filename=str(ctx.payload["filename"]),
                content=content,
                progress=ctx.progress,  # also the cancel / shutdown checkpoint between stages
                user_role=str(role) if role else None,
                job_id=ctx.job.job_id,
                correlation_id=ctx.job.correlation_id,
                blob_store=default_blob_store(),
                # Where a new document goes; absent for uploads that never named one (the default collection).
                collection_id=str(collection) if collection else None,
                origin=origin,
                splitting=splitting,
                run_tags={
                    "job_id": ctx.job.job_id,
                    "job_attempt": str(ctx.attempt),
                    **(
                        {"correlation_id": ctx.job.correlation_id} if ctx.job.correlation_id else {}
                    ),
                },
            )
    except CollectionNotFound:
        # Deleted between the upload and the indexing: retrying cannot bring it back.
        raise PermanentError(
            "collection_not_found", "The collection was deleted before the file was indexed."
        ) from None
    except CollectionMismatch as exc:
        raise PermanentError("collection_mismatch", str(exc)) from None
    except DuplicateContent as exc:
        # Another copy of these bytes was indexed between the upload and this job (or the file came from the watch folder, which
        # has no one to answer at the time). Retrying cannot change that, and nothing was processed.
        raise PermanentError("duplicate_content", str(exc)) from None
    return {
        "document_id": document.document_id,
        "filename": document.filename,
        "chunk_count": document.chunk_count,
        "size_bytes": document.size_bytes,
        "version": document.version,
        "change": str(document.change),
        "published": document.published_version == document.version,
        "chunks_reused": document.chunks_reused,
        "chunks_embedded": document.chunks_embedded,
        "mlflow_workspace": workspace,
    }
