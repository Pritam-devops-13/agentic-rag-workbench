"""Deterministic reranking interfaces for hybrid RAG candidates.

The default reranker is intentionally local and explainable. It gives the
project a production-shaped reranking boundary without requiring an external
cross-encoder download or provider credential. Replace it later with a
cross-encoder or LLM reranker implementing the same ``Reranker`` protocol.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.rag.stopwords import without_stop_words

TOKEN_PATTERN = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class RerankCandidate:
    """A fused retrieval candidate supplied to a reranker."""

    chunk_id: str
    text: str
    source: str
    chunk_index: int
    fused_score: float


@dataclass(frozen=True)
class RerankResult:
    """A candidate with its reranker score and final position."""

    candidate: RerankCandidate
    score: float
    rank: int


class Reranker(Protocol):
    """Contract for a second-stage relevance model."""

    def rerank(
        self,
        query: str,
        candidates: Sequence[RerankCandidate],
        *,
        limit: int,
    ) -> list[RerankResult]: ...


class TokenOverlapReranker:
    """Local lexical reranker suitable for deterministic demonstrations.

    It rewards coverage of query terms in a candidate and gives a small bonus
    to a contiguous query phrase. Stop words ("what", "about", "the") are not
    query terms: they are in every passage, so counting them would make a
    passage that only contains them look as relevant as one that names what was
    asked about (a question made only of stop words is still scored on them).
    It is not a semantic cross-encoder; use a model-backed implementation when
    quality, rather than offline reproducibility, is the goal.
    """

    def rerank(
        self,
        query: str,
        candidates: Sequence[RerankCandidate],
        *,
        limit: int,
    ) -> list[RerankResult]:
        if not query.strip():
            raise ValueError("query must not be empty")
        if not is_real_int(limit) or limit < 1:
            raise ValueError("limit must be at least 1")

        every_token = TOKEN_PATTERN.findall(query.lower())
        if not every_token:
            raise ValueError("query must include at least one alphanumeric token")
        ordered = without_stop_words(every_token)
        # A question made only of stop words ("what is it") keeps them: scoring it on nothing would rank at random.
        skip_stop_words = bool(ordered)
        ordered = ordered or every_token
        query_tokens = set(ordered)
        normalized_phrase = " ".join(ordered)

        scored = [
            (
                self._score(
                    candidate.text, query_tokens, normalized_phrase, skip_stop_words=skip_stop_words
                ),
                candidate,
            )
            for candidate in candidates
        ]
        scored.sort(key=lambda item: (-item[0], -item[1].fused_score, item[1].chunk_id))
        return [
            RerankResult(candidate=candidate, score=score, rank=rank)
            for rank, (score, candidate) in enumerate(scored[:limit], start=1)
        ]

    @staticmethod
    def _score(
        text: str, query_tokens: set[str], normalized_phrase: str, *, skip_stop_words: bool = True
    ) -> float:
        text_tokens = TOKEN_PATTERN.findall(text.lower())
        covered_terms = len(query_tokens.intersection(text_tokens)) / len(query_tokens)
        # The phrase is the query's content words in order, so it is looked for the same way in the text: a passage that
        # says "return of the window" still holds the phrase "return window" the question asked for.
        compared = without_stop_words(text_tokens) if skip_stop_words else text_tokens
        phrase_bonus = 0.2 if normalized_phrase in " ".join(compared) else 0.0
        return min(1.0, covered_terms + phrase_bonus)
