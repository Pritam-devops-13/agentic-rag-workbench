"""Custom evaluation scorers for semantic quality."""
from __future__ import annotations

import re
from dataclasses import dataclass

_PUNCT_RE = re.compile(r'[.,!?;:"\'()-]')
_CITATION_RE = re.compile(r"\[\d+\]")
_NON_CONTENT_RE = re.compile(r"[^a-z0-9.%$]+")
_NUMBER_RE = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?%?")
_CLAIM_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _tokenize(text: str) -> set[str]:
    """Simple tokenization: split on whitespace, lowercase, remove punctuation."""
    cleaned = _PUNCT_RE.sub(" ", text.lower())
    return set(cleaned.split())


def _jaccard_similarity(text_a: str, text_b: str) -> float:
    """Calculate Jaccard similarity between two texts (token overlap).

    Jaccard = |intersection| / |union|
    Range: 0.0 (completely different) to 1.0 (identical)
    """
    tokens_a = _tokenize(text_a)
    tokens_b = _tokenize(text_b)

    if not tokens_a or not tokens_b:
        return 0.0

    intersection = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)

    return intersection / union if union > 0 else 0.0


def _keyword_overlap(text: str, keywords: set[str]) -> float:
    """Calculate what fraction of keywords appear in text.

    Range: 0.0 (no keywords) to 1.0 (all keywords present)
    """
    if not keywords:
        return 0.0

    tokens = _tokenize(text)
    overlap = len(keywords & tokens)

    return overlap / len(keywords)


@dataclass(frozen=True)
class FactualityScore:
    """Factuality evaluation result."""
    score: float          # 0.0 to 1.0
    overlap_tokens: int   # How many tokens match
    total_tokens: int     # Total unique tokens in both
    explanation: str      # Human-readable explanation


def factuality_score(
    response: str,
    expected_answer: str,
) -> FactualityScore:
    """Measure how factually correct a response is vs expected answer.

    Approach: Token overlap (Jaccard similarity)
    - Tokenizes both texts
    - Counts matching tokens
    - Returns similarity score (0.0 to 1.0)

    Args:
        response: The LLM's response
        expected_answer: The correct/expected answer

    Returns:
        FactualityScore with similarity metrics
    """
    tokens_resp = _tokenize(response)
    tokens_expected = _tokenize(expected_answer)

    if not tokens_resp or not tokens_expected:
        return FactualityScore(
            score=0.0,
            overlap_tokens=0,
            total_tokens=len(tokens_resp | tokens_expected),
            explanation="Response or expected answer is empty",
        )

    overlap = tokens_resp & tokens_expected
    union = tokens_resp | tokens_expected

    score = len(overlap) / len(union) if union else 0.0

    return FactualityScore(
        score=round(score, 2),
        overlap_tokens=len(overlap),
        total_tokens=len(union),
        explanation=f"{len(overlap)} of {len(union)} unique tokens match",
    )


@dataclass(frozen=True)
class RelevanceScore:
    """Relevance evaluation result."""
    score: float          # 0.0 to 1.0
    keywords_found: int   # How many question keywords in response
    keywords_total: int   # Total keywords from question
    explanation: str      # Human-readable explanation


def relevance_score(
    response: str,
    question: str,
    min_keyword_length: int = 3,
) -> RelevanceScore:
    """Measure how relevant a response is to a question.

    Approach: Keyword extraction + matching
    - Extracts key terms from the question (words >= 3 chars, excluding stopwords)
    - Checks if those keywords appear in the response
    - Returns coverage percentage (0.0 to 1.0)

    Args:
        response: The LLM's response
        question: The original question
        min_keyword_length: Minimum word length to consider a keyword

    Returns:
        RelevanceScore with keyword coverage metrics
    """
    # Extract keywords from question (longer words are more significant)
    question_tokens = _tokenize(question)
    keywords = {t for t in question_tokens if len(t) >= min_keyword_length}

    if not keywords:
        # No meaningful keywords in question
        return RelevanceScore(
            score=1.0,
            keywords_found=0,
            keywords_total=0,
            explanation="No meaningful keywords found in question",
        )

    # Check how many keywords appear in response using exact set intersection (avoid float truncation).
    found = len(keywords & _tokenize(response))
    overlap = found / len(keywords)

    return RelevanceScore(
        score=round(overlap, 2),
        keywords_found=found,
        keywords_total=len(keywords),
        explanation=f"Response contains {found} of {len(keywords)} question keywords",
    )


@dataclass(frozen=True)
class CombinedScore:
    """Combined factuality + relevance score."""
    factuality: float
    relevance: float
    combined: float       # Weighted average
    explanation: str


def combined_score(
    response: str,
    question: str,
    expected_answer: str,
    factuality_weight: float = 0.6,
    relevance_weight: float = 0.4,
) -> CombinedScore:
    """Calculate combined factuality + relevance score.

    Args:
        response: The LLM's response
        question: The original question
        expected_answer: The correct answer
        factuality_weight: Weight for factuality (0.0 to 1.0)
        relevance_weight: Weight for relevance (0.0 to 1.0)

    Returns:
        CombinedScore with weighted average
    """
    if factuality_weight < 0 or relevance_weight < 0:
        raise ValueError("weights must be non-negative")
    total_weight = factuality_weight + relevance_weight
    if total_weight <= 0:
        raise ValueError("weights must sum to a positive value")
    fact = factuality_score(response, expected_answer)
    relev = relevance_score(response, question)

    # Normalize weights
    fact_w = factuality_weight / total_weight
    relev_w = relevance_weight / total_weight

    combined = (fact.score * fact_w) + (relev.score * relev_w)

    return CombinedScore(
        factuality=fact.score,
        relevance=relev.score,
        combined=round(combined, 2),
        explanation=f"Factuality {fact.score} * {fact_w:.0%} + Relevance {relev.score} * {relev_w:.0%} = {combined:.2f}",
    )


# ── RAG faithfulness / groundedness ──────────────────────────────────────────

_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can",
        "could", "did", "do", "does", "for", "from", "had", "has", "have", "he",
        "her", "his", "if", "in", "into", "is", "it", "its", "may", "might",
        "more", "must", "of", "on", "or", "our", "shall", "she", "should", "so",
        "some", "such", "than", "that", "the", "their", "them", "there", "these",
        "they", "this", "those", "to", "was", "we", "were", "will", "with",
        "would", "you", "your",
    }
)


def _content_tokens(text: str) -> set[str]:
    cleaned = _CITATION_RE.sub(" ", text.lower())
    cleaned = _NON_CONTENT_RE.sub(" ", cleaned)
    return {
        tok
        for tok in cleaned.split()
        if len(tok) >= 2 and tok not in _STOPWORDS
    }


def _extract_numbers(text: str) -> set[str]:
    """Extract normalized numeric tokens (e.g., '30', '99.9%', '$49' -> '49') ignoring [1]-style citations."""
    without_citations = _CITATION_RE.sub(" ", text)
    found: set[str] = set()
    for match in _NUMBER_RE.finditer(without_citations):
        raw = match.group(0).lstrip("$").rstrip("%").replace(",", "")
        if raw:
            try:
                val = float(raw)
                found.add(str(int(val)) if val.is_integer() else f"{val:g}")
            except ValueError:
                found.add(raw)
    return found


def _split_claims(text: str) -> list[str]:
    without_citations = _CITATION_RE.sub(" ", text)
    parts = _CLAIM_SPLIT_RE.split(without_citations)
    claims: list[str] = []
    for part in parts:
        stripped = part.strip(" -*•\t\r")
        if _content_tokens(stripped) or _extract_numbers(stripped):
            claims.append(stripped)
    return claims


@dataclass(frozen=True)
class FaithfulnessScore:
    """Deterministic RAG groundedness score comparing response claims to retrieved contexts."""

    score: float
    supported_claims: int
    total_claims: int
    unsupported_claims: tuple[str, ...]
    numeric_mismatches: int
    explanation: str


def faithfulness_score(
    response: str,
    contexts: list[str] | tuple[str, ...],
    *,
    min_support_ratio: float = 0.6,
) -> FaithfulnessScore:
    """Check whether factual claims and numbers in ``response`` are supported by ``contexts``.

    Each sentence-level claim is supported when:
    1. Every number in the claim (excluding ``[n]`` citation markers) appears in the retrieved contexts.
    2. At least ``min_support_ratio`` of the claim's content tokens appear in the retrieved contexts.
    """
    claims = _split_claims(response or "")
    if not claims:
        return FaithfulnessScore(
            score=0.0,
            supported_claims=0,
            total_claims=0,
            unsupported_claims=(),
            numeric_mismatches=0,
            explanation="Response is empty",
        )

    non_empty_contexts = [c for c in contexts if isinstance(c, str) and c.strip()]
    if not non_empty_contexts:
        return FaithfulnessScore(
            score=0.0,
            supported_claims=0,
            total_claims=len(claims),
            unsupported_claims=tuple(claims),
            numeric_mismatches=0,
            explanation=f"0 of {len(claims)} claims supported (no retrieved context provided)",
        )

    context_tokens: set[str] = set()
    context_numbers: set[str] = set()
    for chunk in non_empty_contexts:
        context_tokens |= _content_tokens(chunk)
        context_numbers |= _extract_numbers(chunk)

    supported = 0
    unsupported: list[str] = []
    numeric_mismatches = 0
    for claim in claims:
        claim_numbers = _extract_numbers(claim)
        missing_numbers = claim_numbers - context_numbers
        if missing_numbers:
            numeric_mismatches += len(missing_numbers)
            unsupported.append(claim)
            continue
        claim_tokens = _content_tokens(claim)
        if not claim_tokens:
            supported += 1
            continue
        ratio = len(claim_tokens & context_tokens) / len(claim_tokens)
        if ratio >= min_support_ratio:
            supported += 1
        else:
            unsupported.append(claim)

    score = round(supported / len(claims), 4)
    explanation = f"{supported} of {len(claims)} claims supported by retrieved context"
    if numeric_mismatches:
        explanation += f" ({numeric_mismatches} unsupported number(s))"
    return FaithfulnessScore(
        score=score,
        supported_claims=supported,
        total_claims=len(claims),
        unsupported_claims=tuple(unsupported),
        numeric_mismatches=numeric_mismatches,
        explanation=explanation,
    )
