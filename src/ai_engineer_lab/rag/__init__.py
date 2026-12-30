"""Retrieval-augmented generation building blocks.

Modules:
- ``chunking``, ``documents``, ``citations``, ``stopwords``: extraction, chunking, citations, stop words.
- ``vector_store``, ``reranker``, ``hybrid_search``: embeddings, pgvector/FTS search, RRF, reranking.
- ``tenant_store``, ``document_schema``, ``versioning``: tenant/collection/workspace versioned storage.
- ``ingestion``, ``blob_store``, ``workspace_folders``: idempotent ingestion pipeline and S3 blob store.
- ``thread_focus``: follow-up query rewriting and thread-document focus merging.
"""

from ai_engineer_lab.rag.chunking import (
    Chunk,
    ChunkingStrategy,
    Document,
    chunk_document,
    ingest_documents,
    load_documents,
)
from ai_engineer_lab.rag.hybrid_search import HybridSearch, HybridSearchResult
from ai_engineer_lab.rag.reranker import (
    RerankCandidate,
    Reranker,
    RerankResult,
    TokenOverlapReranker,
)
from ai_engineer_lab.rag.vector_store import (
    FullTextSearchResult,
    HashingEmbedder,
    PgVectorStore,
    SearchResult,
    postgres_vector_store,
)

__all__ = [
    "Chunk",
    "ChunkingStrategy",
    "Document",
    "FullTextSearchResult",
    "HashingEmbedder",
    "HybridSearch",
    "HybridSearchResult",
    "PgVectorStore",
    "RerankCandidate",
    "RerankResult",
    "Reranker",
    "SearchResult",
    "TokenOverlapReranker",
    "chunk_document",
    "ingest_documents",
    "load_documents",
    "postgres_vector_store",
]
