from __future__ import annotations

from typing import Any

import pytest

from ai_engineer_lab.graphs.rag_agent import build_graph
from ai_engineer_lab.rag import HybridSearchResult


def _result(chunk_id: str, text: str, source: str = "guide.md") -> HybridSearchResult:
    return HybridSearchResult(chunk_id, text, source, 0, {}, 0.03, 1.0, 1, 1)


class FakeRetriever:
    def __init__(self, results: list[HybridSearchResult]) -> None:
        self.results = results
        self.calls: list[tuple[str, int]] = []

    def search(self, query: str, *, limit: int = 5, **_: Any) -> list[HybridSearchResult]:
        self.calls.append((query, limit))
        return self.results


class FakeGenerator:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.context = ""

    def generate(self, query: str, context: str) -> str:
        self.context = context
        return self.answer


def test_rag_graph_retrieves_answers_cites_and_evaluates() -> None:
    retriever = FakeRetriever([_result("checkpoint", "PostgresSaver persists graph state.")])
    generator = FakeGenerator("LangGraph state is persisted with PostgresSaver [1].")

    state = build_graph(retriever, generator=generator, retrieval_limit=3).invoke(
        {"query": "How is LangGraph state persisted?"}
    )

    assert retriever.calls == [("How is LangGraph state persisted?", 3)]
    assert "[1] PostgresSaver persists graph state." in generator.context
    assert state["citations"] == [
        {"number": 1, "chunk_id": "checkpoint", "source": "guide.md", "chunk_index": 0}
    ]
    assert state["evaluation"]["citation_validity"] == 1.0
    assert state["evaluation"]["has_answer"] is True


def test_rag_graph_handles_no_retrieval_results_without_calling_model() -> None:
    retriever = FakeRetriever([])
    generator = FakeGenerator("must not be used")

    state = build_graph(retriever, generator=generator).invoke({"query": "unknown"})

    assert generator.context == ""
    assert state["citations"] == []
    assert state["evaluation"]["retrieved_count"] == 0
    assert state["evaluation"]["has_citations"] is False


def test_rag_graph_marks_unknown_citations_invalid() -> None:
    retriever = FakeRetriever([_result("one", "Available evidence")])
    generator = FakeGenerator("Unsupported reference [9].")

    state = build_graph(retriever, generator=generator).invoke({"query": "evidence"})

    assert state["citations"] == []
    assert state["evaluation"]["citation_validity"] == 0.0


def test_rag_graph_requires_query() -> None:
    with pytest.raises(KeyError):
        build_graph(FakeRetriever([]), generator=FakeGenerator("")).invoke({})
