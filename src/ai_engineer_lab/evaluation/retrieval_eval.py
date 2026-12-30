"""Retrieval evaluation against the real HybridSearch implementation.
known-relevant-chunks ground truth and score Precision, Recall, MRR, NDCG,
and Hit Rate. Kept separate from retrieval_scorers.py (pure set-overlap math,
no I/O) the same way mlflow_genai_eval.py is kept separate from the plain
scorer math it calls — this module is the live-retrieval + MLflow-logging
integration layer.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import mlflow

from ai_engineer_lab.evaluation.retrieval_scorers import (
    RetrievalMetrics,
    mean_retrieval_metrics,
    score_retrieval,
)

if TYPE_CHECKING:
    from ai_engineer_lab.rag.hybrid_search import HybridSearch


@dataclass(frozen=True)
class RetrievalQuery:
    """One evaluation example: a query plus the chunk_ids it should surface."""

    query: str
    relevant_chunk_ids: set[str]


@dataclass(frozen=True)
class RetrievalQueryResult:
    """One query's real retrieval output plus its scored metrics."""

    query: str
    retrieved_chunk_ids: list[str]
    metrics: RetrievalMetrics


@dataclass(frozen=True)
class RetrievalEvalResult:
    per_query: list[RetrievalQueryResult]
    mean_metrics: dict[str, float]
    run_id: str | None


def run_retrieval_eval(
    search: HybridSearch,
    queries: list[RetrievalQuery],
    *,
    k: int | None = 5,
    limit: int = 10,
    experiment_name: str = "retrieval-eval",
    experiment_id: str | None = None,
    log_to_mlflow: bool = True,
) -> RetrievalEvalResult:
    """Run ``search`` for every query, score against its ground truth, and
    (by default) log the mean metrics + a per-query table to MLflow.

    ``k`` scores metrics on the top-k retrieved chunks (precision@k, etc.);
    ``limit`` controls how many candidates HybridSearch itself returns per
    query, independent of k — set limit >= k so truncation happens at
    scoring time, not at retrieval time.
    """
    if not queries:
        raise ValueError("queries must not be empty")

    per_query: list[RetrievalQueryResult] = []
    for item in queries:
        results = search.search(item.query, limit=limit)
        retrieved_chunk_ids = [result.chunk_id for result in results]
        metrics = score_retrieval(retrieved_chunk_ids, item.relevant_chunk_ids, k=k)
        per_query.append(
            RetrievalQueryResult(query=item.query, retrieved_chunk_ids=retrieved_chunk_ids, metrics=metrics)
        )

    mean_metrics = mean_retrieval_metrics([r.metrics for r in per_query])

    run_id = None
    if log_to_mlflow:
        if experiment_id is None:
            mlflow.set_experiment(experiment_name)
        with mlflow.start_run(experiment_id=experiment_id, run_name="retrieval-eval") as run:
            mlflow.log_params({"k": k, "limit": limit, "query_count": len(queries)})
            mlflow.log_metrics(
                {
                    "precision": mean_metrics["precision"],
                    "recall": mean_metrics["recall"],
                    "mrr": mean_metrics["mrr"],
                    "ndcg": mean_metrics["ndcg"],
                    "hit_rate": mean_metrics["hit_rate"],
                }
            )
            mlflow.log_table(
                {
                    "query": [r.query for r in per_query],
                    "retrieved_chunk_ids": [r.retrieved_chunk_ids for r in per_query],
                    "precision": [r.metrics.precision for r in per_query],
                    "recall": [r.metrics.recall for r in per_query],
                    "mrr": [r.metrics.mrr for r in per_query],
                    "ndcg": [r.metrics.ndcg for r in per_query],
                    "hit_rate": [r.metrics.hit_rate for r in per_query],
                },
                "retrieval_eval.json",
            )
            run_id = run.info.run_id

    return RetrievalEvalResult(per_query=per_query, mean_metrics=mean_metrics, run_id=run_id)
