"""Shared ``ingest.document`` job submission used by both the upload route and the folder watcher.

Kept lightweight (no ``rag.ingestion`` or vector-store imports) so the standalone folder-watcher process
can reuse the exact job type, payload shape, lane selection, admission check, and idempotency key format.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.splitting import Splitting
from ai_engineer_lab.core.splitting import to_payload as splitting_payload
from ai_engineer_lab.jobs.admission import admit
from ai_engineer_lab.jobs.lanes import ingest_lane
from ai_engineer_lab.jobs.repository import CreatedJob, JobRepository

INGEST_JOB_TYPE = "ingest.document"


def ingest_idempotency_key(
    content_sha256: str,
    filename: str,
    scope: str,
    *,
    splitting: Splitting | None = None,
) -> str:
    """Build the deduplication key for an unfinished ``ingest.document`` job.

    ``scope`` isolates identical bytes under the same filename across collections (upload route) or
    workspaces (watch folder).
    """
    raw = f"{content_sha256}\0{filename}\0{scope}".encode()
    if splitting is not None:
        raw += f"\0{splitting.chunk_size}/{splitting.chunk_overlap}".encode()
    return "ingest:" + hashlib.sha256(raw).hexdigest()


def enqueue_ingest_job(
    repository: JobRepository,
    settings: Settings,
    *,
    tenant_id: str,
    created_by: str,
    filename: str,
    content: bytes,
    scope: str,
    uploaded_by_role: str | None,
    content_sha256: str | None = None,
    splitting: Splitting | None = None,
    extra_payload: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> CreatedJob:
    """Run admission control and insert an ``ingest.document`` job row with its blob."""
    digest = content_sha256 or hashlib.sha256(content).hexdigest()
    admit(repository, settings, tenant_id=tenant_id, blob_bytes=len(content))
    payload: dict[str, Any] = {
        "title": filename,
        "filename": filename,
        "content_sha256": digest,
        "size_bytes": len(content),
        "uploaded_by_role": uploaded_by_role,
    }
    if extra_payload:
        payload.update(extra_payload)
    if splitting is not None:
        payload["splitting"] = splitting_payload(splitting)
    return repository.create_job(
        tenant_id=tenant_id,
        job_type=INGEST_JOB_TYPE,
        lane=ingest_lane(len(content), settings.jobs_fast_lane_max_bytes).value,
        created_by=created_by,
        payload=payload,
        idempotency_key=ingest_idempotency_key(digest, filename, scope, splitting=splitting),
        max_attempts=settings.jobs_max_attempts,
        blob=content,
        blob_sha256=digest,
        correlation_id=correlation_id,
    )
