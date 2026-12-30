"""Hybrid RAG retrieval with pgvector, full-text search, and reranking."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.rag.reranker import RerankCandidate, Reranker, TokenOverlapReranker
from ai_engineer_lab.rag.vector_store import FullTextSearchResult, SearchResult


@dataclass(frozen=True)
class HybridSearchResult:
    """One final result with enough scores to explain its retrieval path."""

    chunk_id: str
    text: str
    source: str
    chunk_index: int
    metadata: dict[str, Any]
    fused_score: float
    rerank_score: float
    vector_rank: int | None
    full_text_rank: int | None


@dataclass
class _FusedCandidate:
    """Internal mutable representation while reciprocal ranks are accumulated."""

    chunk_id: str
    text: str
    source: str
    chunk_index: int
    metadata: dict[str, Any]
    fused_score: float = 0.0
    vector_rank: int | None = None
    full_text_rank: int | None = None

    def to_rerank_candidate(self) -> RerankCandidate:
        return RerankCandidate(
            chunk_id=self.chunk_id,
            text=self.text,
            source=self.source,
            chunk_index=self.chunk_index,
            fused_score=self.fused_score,
        )


class SearchStore(Protocol):
    def search(
        self, query: str, *, limit: int = 5, source: str | None = None
    ) -> list[SearchResult]: ...

    def search_full_text(
        self, query: str, *, limit: int = 5, source: str | None = None
    ) -> list[FullTextSearchResult]: ...


class HybridSearch:
    """Fuse vector and lexical retrieval with reciprocal-rank fusion (RRF)."""

    def __init__(
        self,
        store: SearchStore,
        *,
        reranker: Reranker | None = None,
        rrf_k: int = 60,
    ) -> None:
        if not is_real_int(rrf_k) or rrf_k < 1:
            raise ValueError("rrf_k must be at least 1")
        self.store = store
        self.reranker = reranker or TokenOverlapReranker()
        self.rrf_k = rrf_k

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        vector_candidates: int = 20,
        full_text_candidates: int = 20,
        use_full_text: bool = True,
        source: str | None = None,
    ) -> list[HybridSearchResult]:
        """Retrieve, fuse ranks, then rerank the top candidate set.

        Full-text search can be disabled for embeddings-only deployments. RRF
        combines ranks rather than raw vector similarity and ``ts_rank``
        values, which are not comparable score scales.
        """
        if not query.strip():
            raise ValueError("query must not be empty")
        if not is_real_int(limit) or limit < 1:
            raise ValueError("limit must be at least 1")
        if (
            not is_real_int(vector_candidates)
            or vector_candidates < 1
            or not is_real_int(full_text_candidates)
            or full_text_candidates < 1
        ):
            raise ValueError("candidate limits must be at least 1")

        vector_results = self.store.search(query, limit=vector_candidates, source=source)
        full_text_results: Sequence[FullTextSearchResult] = (
            self.store.search_full_text(query, limit=full_text_candidates, source=source)
            if use_full_text
            else ()
        )
        candidates = self._fuse(vector_results, full_text_results)
        reranked = self.reranker.rerank(
            query,
            [candidate.to_rerank_candidate() for candidate in candidates.values()],
            limit=limit,
        )
        return [
            HybridSearchResult(
                chunk_id=item.candidate.chunk_id,
                text=item.candidate.text,
                source=item.candidate.source,
                chunk_index=item.candidate.chunk_index,
                metadata=candidates[item.candidate.chunk_id].metadata,
                fused_score=item.candidate.fused_score,
                rerank_score=item.score,
                vector_rank=candidates[item.candidate.chunk_id].vector_rank,
                full_text_rank=candidates[item.candidate.chunk_id].full_text_rank,
            )
            for item in reranked
        ]

    def _fuse(
        self,
        vector_results: Sequence[SearchResult],
        full_text_results: Sequence[FullTextSearchResult],
    ) -> dict[str, _FusedCandidate]:
        """Merge result lists using ``1 / (rrf_k + rank)`` for each list."""
        candidates: dict[str, _FusedCandidate] = {}
        for rank, vector_item in enumerate(vector_results, start=1):
            candidate = candidates.setdefault(vector_item.chunk_id, self._to_candidate(vector_item))
            candidate.fused_score += 1 / (self.rrf_k + rank)
            candidate.vector_rank = rank
        for rank, text_item in enumerate(full_text_results, start=1):
            candidate = candidates.setdefault(text_item.chunk_id, self._to_candidate(text_item))
            candidate.fused_score += 1 / (self.rrf_k + rank)
            candidate.full_text_rank = rank
        return candidates

    @staticmethod
    def _to_candidate(result: SearchResult | FullTextSearchResult) -> _FusedCandidate:
        return _FusedCandidate(
            chunk_id=result.chunk_id,
            text=result.text,
            source=result.source,
            chunk_index=result.chunk_index,
            metadata=result.metadata,
        )
