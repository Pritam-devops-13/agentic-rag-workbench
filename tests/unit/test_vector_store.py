from __future__ import annotations

import math
from typing import Any

import pytest

from ai_engineer_lab.rag.vector_store import HashingEmbedder, PgVectorStore


class StaticEmbedder:
    dimension = 3

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0]


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class FakeConnection:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.query = ""
        self.parameters: tuple[Any, ...] = ()

    def execute(self, query: str, parameters: tuple[Any, ...]) -> FakeResult:
        self.query = query
        self.parameters = parameters
        return FakeResult(self.rows)


def test_hashing_embedder_is_deterministic_and_normalized() -> None:
    embedder = HashingEmbedder(dimension=32)

    first = embedder.embed_query("Postgres vector retrieval vector")
    second = embedder.embed_query("Postgres vector retrieval vector")

    assert first == second
    assert len(first) == 32
    assert math.sqrt(sum(value * value for value in first)) == pytest.approx(1.0)


def test_search_uses_cosine_distance_and_maps_results() -> None:
    connection = FakeConnection(
        [
            {
                "id": "chunk-1",
                "text": "checkpoint replay",
                "source": "langgraph.md",
                "chunk_index": 2,
                "metadata": {"section": "replay"},
                "similarity": 0.875,
            }
        ]
    )
    store = PgVectorStore(connection, StaticEmbedder())  # type: ignore[arg-type]

    results = store.search("checkpoint", limit=2, source="langgraph.md")

    assert "embedding <=> %s" in connection.query
    assert "WHERE source = %s" in connection.query
    assert connection.parameters[1] == "langgraph.md"
    assert results[0].chunk_id == "chunk-1"
    assert results[0].similarity == pytest.approx(0.875)


def test_full_text_search_uses_postgres_fts_and_maps_results() -> None:
    connection = FakeConnection(
        [
            {
                "id": "chunk-2",
                "text": "durable Postgres checkpoints",
                "source": "langgraph.md",
                "chunk_index": 3,
                "metadata": {"section": "persistence"},
                "relevance": 0.625,
            }
        ]
    )
    store = PgVectorStore(connection, StaticEmbedder())  # type: ignore[arg-type]

    results = store.search_full_text("Postgres checkpoints", limit=2, source="langgraph.md")

    assert "websearch_to_tsquery" in connection.query
    assert "ts_rank_cd" in connection.query
    assert "WHERE source = %s" in connection.query
    assert connection.parameters == (
        "Postgres checkpoints",
        "langgraph.md",
        "Postgres checkpoints",
        2,
    )
    assert results[0].chunk_id == "chunk-2"
    assert results[0].relevance == pytest.approx(0.625)


@pytest.mark.parametrize(("query", "limit"), [("", 1), ("valid", 0)])
def test_search_validates_inputs(query: str, limit: int) -> None:
    store = PgVectorStore(FakeConnection([]), StaticEmbedder())  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        store.search(query, limit=limit)
