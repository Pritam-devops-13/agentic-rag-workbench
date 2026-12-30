from __future__ import annotations

from typing import Any

import pytest
from ai_engineer_lab.evaluation.retrieval_scorers import (
    hit_rate,
    mean_retrieval_metrics,
    ndcg,
    reciprocal_rank,
    retrieval_precision_recall,
    score_retrieval,
)

from ai_engineer_lab.rag.hybrid_search import HybridSearch
from ai_engineer_lab.rag.vector_store import FullTextSearchResult, SearchResult


class TestRetrievalPrecisionRecall:
    def test_perfect_precision_and_recall(self) -> None:
        score = retrieval_precision_recall(["a", "b"], {"a", "b"})

        assert score.precision == 1.0
        assert score.recall == 1.0
        assert score.hits == 2

    def test_partial_overlap(self) -> None:
        score = retrieval_precision_recall(["a", "b", "c"], {"a", "z"})

        assert score.precision == pytest.approx(1 / 3, abs=0.001)
        assert score.recall == pytest.approx(1 / 2)
        assert score.hits == 1

    def test_no_overlap(self) -> None:
        score = retrieval_precision_recall(["a", "b"], {"x", "y"})

        assert score.precision == 0.0
        assert score.recall == 0.0
        assert score.hits == 0

    def test_empty_retrieved_list(self) -> None:
        score = retrieval_precision_recall([], {"a"})

        assert score.precision == 0.0
        assert score.recall == 0.0
        assert score.retrieved_count == 0

    def test_empty_relevant_set(self) -> None:
        score = retrieval_precision_recall(["a", "b"], set())

        assert score.recall == 0.0
        assert score.relevant_count == 0

    def test_k_truncates_before_scoring(self) -> None:
        # Only the top 1 (of 3) retrieved chunks is considered.
        score = retrieval_precision_recall(["a", "b", "c"], {"a", "b", "c"}, k=1)

        assert score.retrieved_count == 1
        assert score.precision == 1.0
        assert score.recall == pytest.approx(1 / 3, abs=0.001)

    def test_duplicate_chunk_ids_counted_once(self) -> None:
        score = retrieval_precision_recall(["a", "a"], {"a"})

        assert score.hits == 1


class TestReciprocalRank:
    def test_first_result_relevant_gives_one(self) -> None:
        assert reciprocal_rank(["a", "b"], {"a"}) == 1.0

    def test_second_result_relevant_gives_half(self) -> None:
        assert reciprocal_rank(["a", "b"], {"b"}) == pytest.approx(0.5)

    def test_no_relevant_result_gives_zero(self) -> None:
        assert reciprocal_rank(["a", "b"], {"z"}) == 0.0

    def test_k_truncates_before_scoring(self) -> None:
        # "b" (the only relevant chunk) is retrieved at rank 2, but k=1 cuts it off.
        assert reciprocal_rank(["a", "b"], {"b"}, k=1) == 0.0


class TestHitRate:
    def test_any_relevant_hit_gives_one(self) -> None:
        assert hit_rate(["a", "b", "c"], {"c"}) == 1.0

    def test_no_relevant_hit_gives_zero(self) -> None:
        assert hit_rate(["a", "b"], {"z"}) == 0.0

    def test_k_truncates_before_scoring(self) -> None:
        assert hit_rate(["a", "b"], {"b"}, k=1) == 0.0


class TestNdcg:
    def test_perfect_ranking_scores_one(self) -> None:
        # Both relevant chunks retrieved, and in the ideal (front-loaded) order.
        assert ndcg(["a", "b", "c"], {"a", "b"}) == pytest.approx(1.0)

    def test_relevant_chunk_ranked_lower_scores_less_than_one(self) -> None:
        # Only relevant chunk is at rank 2, not rank 1 — DCG < IDCG.
        worse = ndcg(["c", "a"], {"a"})
        better = ndcg(["a", "c"], {"a"})
        assert worse < better
        assert better == pytest.approx(1.0)

    def test_no_relevant_chunks_in_ground_truth_scores_zero(self) -> None:
        assert ndcg(["a", "b"], set()) == 0.0

    def test_no_relevant_chunks_retrieved_scores_zero(self) -> None:
        assert ndcg(["a", "b"], {"z"}) == 0.0


class TestScoreRetrievalAndMean:
    def test_score_retrieval_bundles_all_five_metrics(self) -> None:
        metrics = score_retrieval(["a", "b", "c"], {"a", "c"})

        assert metrics.precision == pytest.approx(2 / 3, abs=0.001)
        assert metrics.recall == 1.0
        assert metrics.mrr == 1.0  # "a" is relevant and ranked first
        assert metrics.hit_rate == 1.0
        assert 0.0 < metrics.ndcg <= 1.0
        assert metrics.hits == 2

    def test_mean_retrieval_metrics_averages_across_queries(self) -> None:
        perfect = score_retrieval(["a"], {"a"})
        miss = score_retrieval(["a"], {"z"})

        means = mean_retrieval_metrics([perfect, miss])

        assert means["precision"] == pytest.approx(0.5)
        assert means["mrr"] == pytest.approx(0.5)
        assert means["hit_rate"] == pytest.approx(0.5)

    def test_mean_retrieval_metrics_empty_list_is_zero_not_a_crash(self) -> None:
        means = mean_retrieval_metrics([])

        assert means == {"precision": 0.0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0, "hit_rate": 0.0}


# ── end-to-end demo: real HybridSearch, no live Postgres ─────────────────────
# Same FakeStore pattern tests/unit/test_hybrid_search.py already uses —
# confirms HybridSearch.search() really does return chunk_ids usable by
# retrieval_precision_recall(), not just that the metric math is correct
# in isolation.


def _vector(chunk_id: str, text: str) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id, text=text, source="rag.md", chunk_index=0, metadata={}, similarity=0.9
    )


def _full_text(chunk_id: str, text: str) -> FullTextSearchResult:
    return FullTextSearchResult(
        chunk_id=chunk_id, text=text, source="rag.md", chunk_index=0, metadata={}, relevance=0.7
    )


class FakeStore:
    def search(self, query: str, **kwargs: Any) -> list[SearchResult]:
        return [
            _vector("vector-only", "Postgres checkpoint overview"),
            _vector("shared", "Postgres checkpoint durability details"),
        ]

    def search_full_text(self, query: str, **kwargs: Any) -> list[FullTextSearchResult]:
        return [
            _full_text("shared", "Postgres checkpoint durability details"),
            _full_text("text-only", "Checkpoint terminology, unrelated to durability"),
        ]


class TestRetrievalDemoAgainstRealHybridSearch:
    def test_precision_and_recall_of_a_real_hybrid_search_call(self) -> None:
        search = HybridSearch(FakeStore())  # type: ignore[arg-type]

        results = search.search("Postgres checkpoint durability")
        retrieved_chunk_ids = [result.chunk_id for result in results]

        # Ground truth for this query: "vector-only" and "shared" are truly
        # about checkpoint durability; "text-only" is retrieved but only
        # tangentially relevant (terminology, not durability specifics).
        relevant_chunk_ids = {"vector-only", "shared"}

        score = retrieval_precision_recall(retrieved_chunk_ids, relevant_chunk_ids)

        assert set(retrieved_chunk_ids) == {"vector-only", "shared", "text-only"}
        assert score.hits == 2
        assert score.recall == 1.0  # both relevant chunks were retrieved
        assert score.precision == pytest.approx(2 / 3, abs=0.001)  # 1 of 3 retrieved was irrelevant
