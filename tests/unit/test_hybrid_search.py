from __future__ import annotations

from typing import Any

import pytest

from ai_engineer_lab.rag.hybrid_search import HybridSearch
from ai_engineer_lab.rag.reranker import RerankCandidate, TokenOverlapReranker
from ai_engineer_lab.rag.vector_store import FullTextSearchResult, SearchResult


def _vector(chunk_id: str, text: str) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        text=text,
        source="rag.md",
        chunk_index=0,
        metadata={"kind": "demo"},
        similarity=0.9,
    )


def _full_text(chunk_id: str, text: str) -> FullTextSearchResult:
    return FullTextSearchResult(
        chunk_id=chunk_id,
        text=text,
        source="rag.md",
        chunk_index=0,
        metadata={"kind": "demo"},
        relevance=0.7,
    )


class FakeStore:
    def __init__(self) -> None:
        self.vector_calls: list[dict[str, Any]] = []
        self.full_text_calls: list[dict[str, Any]] = []

    def search(self, query: str, **kwargs: Any) -> list[SearchResult]:
        self.vector_calls.append({"query": query, **kwargs})
        return [
            _vector("vector-only", "Postgres checkpoint overview"),
            _vector("shared", "Postgres checkpoint durability details"),
        ]

    def search_full_text(self, query: str, **kwargs: Any) -> list[FullTextSearchResult]:
        self.full_text_calls.append({"query": query, **kwargs})
        return [
            _full_text("shared", "Postgres checkpoint durability details"),
            _full_text("text-only", "Checkpoint terminology"),
        ]


def test_hybrid_search_fuses_ranks_and_reranks_candidates() -> None:
    store = FakeStore()
    search = HybridSearch(store, rrf_k=10)  # type: ignore[arg-type]

    results = search.search(
        "Postgres checkpoint",
        limit=3,
        vector_candidates=4,
        full_text_candidates=6,
        source="rag.md",
    )

    shared = next(result for result in results if result.chunk_id == "shared")
    assert shared.vector_rank == 2
    assert shared.full_text_rank == 1
    assert shared.fused_score == pytest.approx(1 / 12 + 1 / 11)
    assert results[0].chunk_id == "shared"
    assert store.vector_calls == [
        {"query": "Postgres checkpoint", "limit": 4, "source": "rag.md"}
    ]
    assert store.full_text_calls == [
        {"query": "Postgres checkpoint", "limit": 6, "source": "rag.md"}
    ]


def test_hybrid_search_can_disable_optional_full_text() -> None:
    store = FakeStore()
    search = HybridSearch(store)  # type: ignore[arg-type]

    results = search.search("Postgres checkpoint", use_full_text=False)

    assert [result.chunk_id for result in results] == ["vector-only", "shared"]
    assert store.full_text_calls == []
    assert all(result.full_text_rank is None for result in results)


def test_token_overlap_reranker_rewards_full_query_coverage() -> None:
    reranker = TokenOverlapReranker()
    candidates = [
        RerankCandidate("partial", "Postgres connection pool", "a", 0, 0.5),
        RerankCandidate("complete", "Postgres checkpoint persistence guide", "a", 1, 0.2),
    ]

    results = reranker.rerank("Postgres checkpoint persistence", candidates, limit=2)

    assert [result.candidate.chunk_id for result in results] == ["complete", "partial"]
    assert results[0].score == 1.0


@pytest.mark.parametrize(
    ("query", "limit"),
    [("", 1), ("valid", 0)],
)
def test_hybrid_search_validates_inputs(query: str, limit: int) -> None:
    with pytest.raises(ValueError):
        HybridSearch(FakeStore()).search(query, limit=limit)  # type: ignore[arg-type]
