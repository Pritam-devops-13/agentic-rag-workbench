"""Retrieval-quality metrics: precision/recall against a known-relevant set.

Pure set-overlap math — no database or live retrieval call required here.
Callers supply the chunk_ids a real retrieval call actually returned (each
result's ``.chunk_id``, per ``rag/hybrid_search.py``'s ``HybridSearchResult``)
and the set of chunk_ids that were actually relevant to the query. Since
``chunk_id`` is a stable hash of a chunk's source/strategy/index/text
(``rag/chunking.py``'s ``_make_chunk``), a hand-authored relevant-chunk-id
set stays valid across re-ingestion as long as the source text and chunking
parameters don't change.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class RetrievalScore:
    """Precision/recall of a retrieval result against a known-relevant set."""

    precision: float  # fraction of retrieved chunks that were relevant
    recall: float  # fraction of relevant chunks that were retrieved
    retrieved_count: int
    relevant_count: int
    hits: int  # size of the intersection
    explanation: str


def retrieval_precision_recall(
    retrieved_chunk_ids: list[str],
    relevant_chunk_ids: set[str],
    k: int | None = None,
) -> RetrievalScore:
    """Precision/recall of ``retrieved_chunk_ids`` (rank order) against ``relevant_chunk_ids``.

    ``k`` truncates to the top-k retrieved chunks before scoring (precision@k /
    recall@k); omit it to score the full retrieved list.
    """
    considered = retrieved_chunk_ids[:k] if k is not None else retrieved_chunk_ids
    hits = len({chunk_id for chunk_id in considered if chunk_id in relevant_chunk_ids})

    precision = hits / len(considered) if considered else 0.0
    recall = hits / len(relevant_chunk_ids) if relevant_chunk_ids else 0.0

    return RetrievalScore(
        precision=round(precision, 3),
        recall=round(recall, 3),
        retrieved_count=len(considered),
        relevant_count=len(relevant_chunk_ids),
        hits=hits,
        explanation=(
            f"{hits} of {len(considered)} retrieved chunks were relevant "
            f"({hits} of {len(relevant_chunk_ids)} relevant chunks found)"
        ),
    )


def reciprocal_rank(
    retrieved_chunk_ids: list[str],
    relevant_chunk_ids: set[str],
    k: int | None = None,
) -> float:
    """1/rank of the first relevant chunk in ``retrieved_chunk_ids`` (rank is 1-indexed).

    0.0 if no relevant chunk appears in the (optionally k-truncated) list.
    Averaging this across a query set is what "MRR" (Mean Reciprocal Rank)
    means — this function scores one query; see ``mean_retrieval_metrics``
    for the dataset-level aggregate.
    """
    considered = retrieved_chunk_ids[:k] if k is not None else retrieved_chunk_ids
    for rank, chunk_id in enumerate(considered, start=1):
        if chunk_id in relevant_chunk_ids:
            return 1.0 / rank
    return 0.0


def hit_rate(
    retrieved_chunk_ids: list[str],
    relevant_chunk_ids: set[str],
    k: int | None = None,
) -> float:
    """1.0 if at least one relevant chunk was retrieved, else 0.0 (Hit Rate@k for one query).

    Averaging this across a query set gives the fraction of queries with at
    least one relevant hit in their top-k — the usual meaning of "Hit Rate".
    """
    considered = retrieved_chunk_ids[:k] if k is not None else retrieved_chunk_ids
    return 1.0 if any(chunk_id in relevant_chunk_ids for chunk_id in considered) else 0.0


def ndcg(
    retrieved_chunk_ids: list[str],
    relevant_chunk_ids: set[str],
    k: int | None = None,
) -> float:
    """Binary-relevance NDCG@k: rewards relevant chunks ranked higher, not just present.

    Uses graded-relevance-free (0/1) gains, since ``relevant_chunk_ids`` is a
    set rather than a per-chunk relevance grade. IDCG is the DCG of the best
    possible ordering (every relevant chunk moved to the front), so NDCG is
    0.0 only when either nothing relevant exists or nothing relevant is
    retrieved.
    """
    considered = retrieved_chunk_ids[:k] if k is not None else retrieved_chunk_ids
    dcg = sum(
        (1.0 if chunk_id in relevant_chunk_ids else 0.0) / math.log2(rank + 1)
        for rank, chunk_id in enumerate(considered, start=1)
    )
    ideal_hit_count = min(len(relevant_chunk_ids), len(considered))
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hit_count + 1))
    return dcg / idcg if idcg > 0 else 0.0


@dataclass(frozen=True)
class RetrievalMetrics:
    """All five retrieval-quality metrics for one query, scored together."""

    precision: float
    recall: float
    mrr: float  # this query's reciprocal rank (see reciprocal_rank's docstring)
    ndcg: float
    hit_rate: float
    retrieved_count: int
    relevant_count: int
    hits: int


def score_retrieval(
    retrieved_chunk_ids: list[str],
    relevant_chunk_ids: set[str],
    k: int | None = None,
) -> RetrievalMetrics:
    """Compute Precision, Recall, MRR, NDCG, and Hit Rate for one query in one call."""
    pr = retrieval_precision_recall(retrieved_chunk_ids, relevant_chunk_ids, k=k)
    return RetrievalMetrics(
        precision=pr.precision,
        recall=pr.recall,
        mrr=round(reciprocal_rank(retrieved_chunk_ids, relevant_chunk_ids, k=k), 3),
        ndcg=round(ndcg(retrieved_chunk_ids, relevant_chunk_ids, k=k), 3),
        hit_rate=hit_rate(retrieved_chunk_ids, relevant_chunk_ids, k=k),
        retrieved_count=pr.retrieved_count,
        relevant_count=pr.relevant_count,
        hits=pr.hits,
    )


def mean_retrieval_metrics(per_query: list[RetrievalMetrics]) -> dict[str, float]:
    """Average each metric across a query set — the dataset-level "MRR", "NDCG", etc."""
    if not per_query:
        return {"precision": 0.0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0, "hit_rate": 0.0}
    count = len(per_query)
    return {
        "precision": round(sum(m.precision for m in per_query) / count, 3),
        "recall": round(sum(m.recall for m in per_query) / count, 3),
        "mrr": round(sum(m.mrr for m in per_query) / count, 3),
        "ndcg": round(sum(m.ndcg for m in per_query) / count, 3),
        "hit_rate": round(sum(m.hit_rate for m in per_query) / count, 3),
    }
