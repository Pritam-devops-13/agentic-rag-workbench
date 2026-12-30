from __future__ import annotations

from typing import Any

import pytest
from ai_engineer_lab.evaluation.retrieval_eval import RetrievalQuery, run_retrieval_eval

from ai_engineer_lab.rag.hybrid_search import HybridSearch
from ai_engineer_lab.rag.vector_store import FullTextSearchResult, SearchResult


def _vector(chunk_id: str, text: str) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id, text=text, source="rag.md", chunk_index=0, metadata={}, similarity=0.9
    )


def _full_text(chunk_id: str, text: str) -> FullTextSearchResult:
    return FullTextSearchResult(
        chunk_id=chunk_id, text=text, source="rag.md", chunk_index=0, metadata={}, relevance=0.7
    )


class FakeStore:
    """Same fixed two-source-result FakeStore as test_retrieval_scorers.py —
    HybridSearch fuses them into ["vector-only", "shared", "text-only"]
    regardless of the query text, which is fine here since we only care that
    run_retrieval_eval correctly wires search -> scoring -> aggregation."""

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


def _search() -> HybridSearch:
    return HybridSearch(FakeStore())  # type: ignore[arg-type]


class TestRunRetrievalEval:
    def test_raises_on_empty_query_list(self) -> None:
        with pytest.raises(ValueError, match="queries must not be empty"):
            run_retrieval_eval(_search(), [], log_to_mlflow=False)

    def test_scores_each_query_against_its_own_ground_truth(self) -> None:
        queries = [
            RetrievalQuery(query="q1", relevant_chunk_ids={"vector-only", "shared"}),
            RetrievalQuery(query="q2", relevant_chunk_ids={"text-only"}),
        ]

        result = run_retrieval_eval(_search(), queries, log_to_mlflow=False)

        assert len(result.per_query) == 2
        assert result.per_query[0].query == "q1"
        assert set(result.per_query[0].retrieved_chunk_ids) == {"vector-only", "shared", "text-only"}
        assert result.per_query[0].metrics.recall == 1.0  # both of q1's relevant chunks were retrieved
        assert result.per_query[1].metrics.hits == 1  # "text-only" was retrieved, matching q2's ground truth
        assert result.run_id is None  # log_to_mlflow=False

    def test_mean_metrics_average_the_per_query_scores(self) -> None:
        queries = [
            RetrievalQuery(query="perfect", relevant_chunk_ids={"vector-only", "shared", "text-only"}),
            RetrievalQuery(query="miss", relevant_chunk_ids={"nonexistent"}),
        ]

        result = run_retrieval_eval(_search(), queries, log_to_mlflow=False)

        assert result.mean_metrics["recall"] == pytest.approx(0.5)  # 1.0 and 0.0 averaged
        assert result.mean_metrics["hit_rate"] == pytest.approx(0.5)

    def test_logs_to_mlflow_when_enabled(self, tmp_path) -> None:
        import mlflow

        # MLflow 3.17 refuses the old file-store backend, so use a throwaway local database, and put the
        # previous tracking URI back so no other test is affected.
        previous = mlflow.get_tracking_uri()
        mlflow.set_tracking_uri(f"sqlite:///{tmp_path}/mlflow.db")
        try:
            queries = [RetrievalQuery(query="q1", relevant_chunk_ids={"shared"})]

            result = run_retrieval_eval(_search(), queries, experiment_name="test-retrieval-eval")

            assert result.run_id is not None
            run = mlflow.get_run(result.run_id)
            assert run.data.metrics["hit_rate"] == 1.0
        finally:
            mlflow.set_tracking_uri(previous)
