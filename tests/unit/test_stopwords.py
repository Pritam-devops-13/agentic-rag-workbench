"""Stop words are left out of the two lexical parts of retrieval: the local reranker and the hashing embedder."""

from __future__ import annotations

import math

import pytest

from ai_engineer_lab.rag.reranker import RerankCandidate, TokenOverlapReranker
from ai_engineer_lab.rag.stopwords import STOP_WORDS, content_tokens, without_stop_words
from ai_engineer_lab.rag.vector_store import HashingEmbedder
from ai_engineer_lab.rag.versioning import embedding_model_id

pytestmark = pytest.mark.unit


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# ── the list itself ──────────────────────────────────────────────────────────


def test_only_function_words_are_dropped() -> None:
    assert without_stop_words(["what", "about", "campusmind"]) == ["campusmind"]
    assert without_stop_words(["the", "return", "window", "of", "a", "product"]) == [
        "return",
        "window",
        "product",
    ]


@pytest.mark.parametrize(
    "word", ["not", "no", "nor", "must", "shall", "may", "can", "will", "all", "any", "only", "each", "before", "after"]
)
def test_the_words_a_contract_turns_on_are_kept(word: str) -> None:
    assert word not in STOP_WORDS


def test_text_of_nothing_but_stop_words_is_kept_whole() -> None:
    assert content_tokens(["what", "is", "it"]) == ["what", "is", "it"]
    assert content_tokens([]) == []
    assert content_tokens(["what", "is", "campusmind"]) == ["campusmind"]


# ── the reranker ─────────────────────────────────────────────────────────────


def ranked(query: str, *texts: str) -> list[str]:
    candidates = [RerankCandidate(f"c{i}", text, "doc", i, 0.5) for i, text in enumerate(texts)]
    results = TokenOverlapReranker().rerank(query, candidates, limit=len(texts))
    return [r.candidate.text for r in results]


def test_a_passage_that_only_repeats_the_question_words_no_longer_beats_one_that_names_the_subject() -> None:
    about_nothing = "What about the weather? What about lunch? Ask about it."
    about_the_subject = "CampusMind is the platform that runs the admissions workflow."

    assert ranked("what about campusmind?", about_nothing, about_the_subject)[0] == about_the_subject


def test_the_score_counts_content_words_only() -> None:
    candidate = RerankCandidate("c", "CampusMind handles admissions.", "doc", 0, 0.1)

    [result] = TokenOverlapReranker().rerank("What is the CampusMind?", [candidate], limit=1)

    assert result.score == 1.0  # one content word asked for, and it is there (it was a quarter before)


def test_a_negation_still_counts() -> None:
    refundable = "Opened items are refundable within thirty days."
    not_refundable = "Opened items are not refundable."

    assert ranked("is it not refundable", refundable, not_refundable)[0] == not_refundable


def test_a_question_made_only_of_stop_words_is_still_scored() -> None:
    assert ranked("what is it", "nothing here", "what it is")[0] == "what it is"


def test_a_question_with_no_words_at_all_is_still_refused() -> None:
    with pytest.raises(ValueError, match="alphanumeric"):
        TokenOverlapReranker().rerank("?!", [RerankCandidate("c", "text", "doc", 0, 0.1)], limit=1)


# ── the hashing embedder ─────────────────────────────────────────────────────


def test_a_question_and_a_bare_subject_embed_the_same() -> None:
    embedder = HashingEmbedder()

    assert embedder.embed_query("What about CampusMind?") == embedder.embed_query("CampusMind")
    assert embedder.embed_documents(["The CampusMind platform"]) == embedder.embed_documents(
        ["CampusMind platform"]
    )


def test_a_passage_full_of_question_words_is_no_longer_near_the_question() -> None:
    embedder = HashingEmbedder()
    question = embedder.embed_query("what about campusmind")
    chatter = embedder.embed_documents(["what about the weather and what about lunch"])[0]
    subject = embedder.embed_documents(["campusmind admissions workflow"])[0]

    assert cosine(question, subject) > cosine(question, chatter)


def test_text_of_only_stop_words_is_still_embedded_and_normalised() -> None:
    vector = HashingEmbedder(dimension=32).embed_query("what is it")

    assert len(vector) == 32 and math.sqrt(sum(v * v for v in vector)) == pytest.approx(1.0)


def test_text_with_no_words_is_still_refused() -> None:
    with pytest.raises(ValueError, match="empty"):
        HashingEmbedder().embed_query("?!")


def test_vectors_made_with_the_old_tokenizer_are_not_taken_for_these() -> None:
    class Sub(HashingEmbedder):
        pass

    assert embedding_model_id(HashingEmbedder()) == "HashingEmbedder-v2:128"
    assert embedding_model_id(Sub()) == "Sub-v2:128"
