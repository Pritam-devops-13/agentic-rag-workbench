"""The two things a person can set on a question about documents: how many passages to use, and the least a passage must match.

"Minimum match" is the reranker's score (the share of the question's words a passage contains, 0 to 1). The vector search always
returns its nearest passages however unrelated they are, so without a floor a question the documents cannot answer still sends
five weak passages to the model; with one they are set aside before the model sees them and, when none is left, no model is
called. The documents here come from ``test_thread_focus``: for "attention transformers apple" the paper scores 0.67, the Apple
file 0.33 and the Microsoft file 0.
"""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_document_routes import _stub_mlflow
from test_thread_focus import ScriptedModel, ThreadStore, ask

import ai_engineer_lab.api.document_routes as document_routes

pytestmark = pytest.mark.unit

QUESTION = "attention transformers apple"


@pytest.fixture(autouse=True)
def _tracing_stubbed(monkeypatch) -> None:
    _stub_mlflow(monkeypatch, [])


def cited(response) -> list[str]:
    return [citation.filename for citation in response.citations]


def test_with_no_minimum_every_passage_found_is_used_as_before() -> None:
    response, _ = ask(QUESTION, ScriptedModel(rewrite=None))

    assert cited(response) == ["paper.pdf", "apple.pdf", "msft.pdf"]
    assert response.set_aside is None


def test_a_minimum_of_zero_is_no_minimum() -> None:
    response, _ = ask(QUESTION, ScriptedModel(rewrite=None), min_score=0)

    assert cited(response) == ["paper.pdf", "apple.pdf", "msft.pdf"] and response.set_aside is None


def test_passages_below_the_minimum_are_set_aside_and_counted() -> None:
    response, _ = ask(QUESTION, ScriptedModel(rewrite=None), min_score=0.5)

    assert cited(response) == ["paper.pdf"]
    assert response.set_aside == 2


def test_a_passage_exactly_at_the_minimum_is_kept() -> None:
    response, _ = ask(QUESTION, ScriptedModel(rewrite=None), min_score=0.3)

    assert cited(response) == ["paper.pdf", "apple.pdf"] and response.set_aside == 1


def test_what_is_set_aside_never_reaches_the_model() -> None:
    model = ScriptedModel(rewrite=None)

    ask(QUESTION, model, min_score=0.5)

    sent = json.dumps(model.answers[0]["messages"])
    assert "Transformers use attention" in sent
    assert "Apple Inc." not in sent and "Microsoft Corp." not in sent


def test_when_nothing_reaches_the_minimum_the_answer_says_so_and_no_model_is_asked() -> None:
    model = ScriptedModel(rewrite=None)

    with pytest.raises(HTTPException) as refused:
        ask(QUESTION, model, min_score=0.9)

    assert refused.value.status_code == 404
    assert "90%" in refused.value.detail and "Lower the minimum match" in refused.value.detail
    assert (
        model.requests == []
    )  # the saving: a question the documents cannot answer costs no tokens


class Empty(ThreadStore):
    def search(self, query, **kwargs):
        return []


def test_an_empty_search_keeps_its_own_message_even_with_a_minimum() -> None:
    with pytest.raises(HTTPException) as refused:
        ask(QUESTION, ScriptedModel(rewrite=None), store=Empty(), min_score=0.5)

    assert refused.value.status_code == 404
    assert refused.value.detail == "No indexed tenant documents contain relevant context."


def test_the_minimum_and_the_passages_to_use_work_together() -> None:
    response, _ = ask(QUESTION, ScriptedModel(rewrite=None), top_k=1, min_score=0.3)

    assert cited(response) == ["paper.pdf"]
    assert (
        response.set_aside is None
    )  # the search itself returned one passage, and it cleared the minimum


@pytest.mark.parametrize("value", [-0.01, 1.01, 5])
def test_a_minimum_outside_zero_to_one_is_refused(value: float) -> None:
    with pytest.raises(ValidationError):
        document_routes.RagQueryRequest(question="x", min_score=value)


@pytest.mark.parametrize("value", [0, 0.5, 1])
def test_the_whole_range_is_accepted(value: float) -> None:
    assert document_routes.RagQueryRequest(question="x", min_score=value).min_score == value


@pytest.mark.parametrize("top_k", [0, -1, document_routes.TOP_K_MAX + 1])
def test_passages_to_use_outside_the_limits_are_refused(top_k: int) -> None:
    with pytest.raises(ValidationError):
        document_routes.RagQueryRequest(question="x", top_k=top_k)


def test_the_most_passages_one_question_may_use_is_twenty() -> None:
    assert document_routes.TOP_K_MAX == 20
    assert document_routes.RagQueryRequest(question="x", top_k=20).top_k == 20
    assert document_routes.MAX_SAVED_CITATIONS >= document_routes.TOP_K_MAX


def test_the_options_the_screen_reads_are_the_servers_own_limits() -> None:
    from ai_engineer_lab.authz import AuthenticatedUser
    from ai_engineer_lab.core.config import Settings

    options = document_routes.retrieval_options(
        AuthenticatedUser("u1", "org_a", "member"), Settings(_env_file=None, rag_top_k=7)
    )

    assert (options.chunk_size_min, options.chunk_size_max) == (200, 4000)
    assert (options.chunk_size_default, options.chunk_overlap_default) == (1200, 150)
    assert options.max_overlap_share == 0.25
    assert (options.recommended_overlap_min, options.recommended_overlap_max) == (0.10, 0.20)
    assert options.chars_per_token == 4
    assert (options.top_k_default, options.top_k_max) == (7, 20)
