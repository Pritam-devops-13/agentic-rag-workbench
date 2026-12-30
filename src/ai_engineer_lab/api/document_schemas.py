"""Pydantic request/response schemas and explicit mappers for tenant RAG document routes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ai_engineer_lab.core.reply_style import CustomStyle
from ai_engineer_lab.rag.tenant_store import DEFAULT_COLLECTION, DocumentVersion, IndexedDocument

TOP_K_MAX = 20  # the most passages one question may ask for


class DocumentResponse(BaseModel):
    document_id: str
    filename: str
    content_sha256: str
    size_bytes: int
    chunk_count: int
    created_by: str
    created_at: datetime
    mlflow_workspace: str | None = None
    # Versioning (docs/document_versioning.md). The fields above describe the latest version.
    latest_version: int = 1
    published_version: int | None = 1
    page_count: int | None = None
    file_type: str | None = None
    uploaded_by_role: str | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None
    original_stored: bool = False
    # The collection it is in (docs/permission_aware_rag.md): who may read it follows from that.
    collection_id: str = DEFAULT_COLLECTION
    # Only on an upload: what it did.
    change: str | None = None
    version: int | None = None
    chunks_reused: int | None = None
    chunks_embedded: int | None = None
    # What the caller may do with this document, so a screen shows only buttons that will work.
    can: dict[str, bool] | None = None


class DocumentVersionResponse(BaseModel):
    document_id: str
    version: int
    state: str
    filename: str
    content_sha256: str
    size_bytes: int
    page_count: int | None
    file_type: str | None
    chunk_count: int
    chunks_reused: int
    chunks_embedded: int
    embedding_model: str | None
    original_stored: bool
    rolled_back_from: int | None
    uploaded_by: str
    uploaded_by_role: str | None
    job_id: str | None
    correlation_id: str | None
    created_seq: int
    created_at: datetime
    published_seq: int | None
    published_at: datetime | None
    published_by: str | None
    published_by_role: str | None
    retired_seq: int | None
    chunk_size: int | None = None
    chunk_overlap: int | None = None


class DocumentEventResponse(BaseModel):
    seq: int
    version: int | None
    event: str
    actor_id: str
    actor_role: str | None
    filename: str
    content_sha256: str | None
    detail: dict[str, object]
    created_at: datetime


class DiffChunkResponse(BaseModel):
    chunk_sha256: str
    chunk_index: int
    page_number: int | None
    text: str


class VersionDiffResponse(BaseModel):
    document_id: str
    from_version: int
    to_version: int
    removed: list[DiffChunkResponse]
    added: list[DiffChunkResponse]
    unchanged: int


class DraftPreview(BaseModel):
    document_id: str = Field(..., min_length=1, max_length=64)
    version: int = Field(..., ge=1)


class RagQueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=TOP_K_MAX)
    min_score: float | None = Field(default=None, ge=0, le=1)
    model: str | None = None
    as_of_seq: int | None = Field(default=None, ge=0)
    preview: DraftPreview | None = None
    save_history: bool = False
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    style: Literal["precise", "balanced", "creative", "custom"] | None = None
    custom: CustomStyle | None = None
    search_all: bool = False

    @model_validator(mode="after")
    def _custom_belongs_to_custom(self) -> RagQueryRequest:
        if self.custom is not None and self.style != "custom":
            raise ValueError("custom settings go with style 'custom'")
        return self


class RagCitation(BaseModel):
    chunk_id: str
    filename: str
    location: str
    excerpt: str
    score: float
    document_id: str | None = None
    version: int | None = None
    page_number: int | None = None
    published_at: str | None = None
    content_sha256: str | None = None
    chunk_sha256: str | None = None
    cited: bool = False


class RagQueryResponse(BaseModel):
    answer: str
    model: str
    citations: list[RagCitation]
    mlflow_workspace: str
    run_id: str
    trace_id: str
    corpus_seq: int | None = None
    guardrails: dict[str, object] | None = None
    collections_searched: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    latency_s: float | None = None
    cost_usd: float | None = None
    style: str | None = None
    style_ignored: list[str] | None = None
    output_cap: int | None = None
    understood_as: str | None = None
    searched_in: list[str] | None = None
    focus_missed: bool | None = None
    widened: bool | None = None
    set_aside: int | None = None
    incomplete: str | None = None
    history_saved: bool | None = None
    conversation_id: str | None = None
    message_seq: int | None = None
    title_pending: bool | None = None


def document_response(document: IndexedDocument, workspace: str | None = None) -> DocumentResponse:
    return DocumentResponse(
        document_id=document.document_id,
        filename=document.filename,
        content_sha256=document.content_sha256,
        size_bytes=document.size_bytes,
        chunk_count=document.chunk_count,
        created_by=document.created_by,
        created_at=document.created_at,
        mlflow_workspace=workspace,
        latest_version=document.latest_version,
        published_version=document.published_version,
        page_count=document.page_count,
        file_type=document.file_type,
        uploaded_by_role=document.uploaded_by_role,
        updated_by=document.updated_by,
        updated_at=document.updated_at,
        original_stored=document.blob_key is not None,
        collection_id=document.collection_id,
        change=str(document.change) if document.change is not None else None,
        version=document.version,
        chunks_reused=document.chunks_reused if document.change is not None else None,
        chunks_embedded=document.chunks_embedded if document.change is not None else None,
    )


def version_response(version: DocumentVersion) -> DocumentVersionResponse:
    """Explicit field mapping (never ``vars()`` reflection) so storage additions cannot leak onto the wire."""
    return DocumentVersionResponse(
        document_id=version.document_id,
        version=version.version,
        state=version.state,
        filename=version.filename,
        content_sha256=version.content_sha256,
        size_bytes=version.size_bytes,
        page_count=version.page_count,
        file_type=version.file_type,
        chunk_count=version.chunk_count,
        chunks_reused=version.chunks_reused,
        chunks_embedded=version.chunks_embedded,
        embedding_model=version.embedding_model,
        original_stored=version.blob_key is not None,
        rolled_back_from=version.rolled_back_from,
        uploaded_by=version.uploaded_by,
        uploaded_by_role=version.uploaded_by_role,
        job_id=version.job_id,
        correlation_id=version.correlation_id,
        created_seq=version.created_seq,
        created_at=version.created_at,
        published_seq=version.published_seq,
        published_at=version.published_at,
        published_by=version.published_by,
        published_by_role=version.published_by_role,
        retired_seq=version.retired_seq,
        chunk_size=version.chunk_size,
        chunk_overlap=version.chunk_overlap,
    )
