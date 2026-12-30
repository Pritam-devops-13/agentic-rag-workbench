from __future__ import annotations

from typing import Any

import pytest

from ai_engineer_lab.caching.cache import (
    CacheEntry,
    CacheSource,
    ExactMatchCache,
    MultiTierCache,
    PgVectorSemanticCache,
    make_exact_cache_key,
)


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.last_ttl = 0

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def setex(self, key: str, ttl_seconds: int, value: str) -> None:
        self.last_ttl = ttl_seconds
        self.values[key] = value


class FakeSemanticCache:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], CacheEntry] = {}
        self.get_calls = 0

    @staticmethod
    def _meaning(query: str) -> str:
        return query.removeprefix("please ").removesuffix(" now")

    def get(self, query: str, *, scope: str) -> tuple[CacheEntry, float] | None:
        self.get_calls += 1
        entry = self.values.get((scope, self._meaning(query)))
        return (entry, 0.97) if entry is not None else None

    def put(self, query: str, entry: CacheEntry, *, scope: str) -> None:
        self.values[(scope, self._meaning(query))] = entry


class StaticEmbedder:
    dimension = 3

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0]


class FakeResult:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row
        self.rowcount = 0

    def fetchone(self) -> dict[str, Any] | None:
        return self.row


class FakeConnection:
    def __init__(self, row: dict[str, Any] | None = None) -> None:
        self.row = row
        self.query = ""
        self.parameters: tuple[Any, ...] = ()

    def execute(self, query: str, parameters: tuple[Any, ...]) -> FakeResult:
        self.query = query
        self.parameters = parameters
        return FakeResult(self.row)


def test_exact_key_is_stable_across_dictionary_order() -> None:
    first = {"model": "demo", "messages": [{"role": "user", "content": "hello"}]}
    second = {"messages": [{"content": "hello", "role": "user"}], "model": "demo"}

    assert make_exact_cache_key(first) == make_exact_cache_key(second)


def test_exact_cache_round_trip_uses_ttl() -> None:
    redis = FakeRedis()
    cache = ExactMatchCache(redis, ttl_seconds=90)
    request = {"query": "What is MLflow?"}
    entry = CacheEntry("MLflow tracks experiments.", {"model": "demo"})

    cache.put(request, entry)

    assert cache.get(request) == entry
    assert redis.last_ttl == 90


def test_multitier_cache_promotes_semantic_hit_to_exact() -> None:
    exact = ExactMatchCache(FakeRedis())
    semantic = FakeSemanticCache()
    cache = MultiTierCache(exact, semantic)
    entry = CacheEntry("Use PostgresSaver.")
    cache.store(
        {"query": "checkpoint persistence"},
        entry,
        semantic_query="checkpoint persistence",
        semantic_scope="model:prefix",
    )

    request = {"query": "please checkpoint persistence now"}
    first = cache.lookup(
        request,
        semantic_query="please checkpoint persistence now",
        semantic_scope="model:prefix",
    )
    second = cache.lookup(
        request,
        semantic_query="please checkpoint persistence now",
        semantic_scope="model:prefix",
    )

    assert first is not None and first.source is CacheSource.SEMANTIC
    assert first.similarity == pytest.approx(0.97)
    assert second is not None and second.source is CacheSource.EXACT
    assert semantic.get_calls == 1
    assert cache.stats.hit_rate == 1.0


def test_semantic_cache_never_crosses_scope() -> None:
    exact = ExactMatchCache(FakeRedis())
    semantic = FakeSemanticCache()
    cache = MultiTierCache(exact, semantic)
    cache.store(
        {"query": "same question", "scope": "a"},
        CacheEntry("answer from scope A"),
        semantic_query="same question",
        semantic_scope="scope-a",
    )

    hit = cache.lookup(
        {"query": "same question", "scope": "b"},
        semantic_query="same question",
        semantic_scope="scope-b",
    )

    assert hit is None
    assert cache.stats.misses == 1


def test_pgvector_semantic_cache_applies_scope_and_similarity_threshold() -> None:
    connection = FakeConnection(
        {
            "response": {
                "response": "cached answer",
                "metadata": {},
                "created_at": "2026-08-18T00:00:00+00:00",
            },
            "similarity": 0.95,
        }
    )
    cache = PgVectorSemanticCache(  # type: ignore[arg-type]
        connection,
        StaticEmbedder(),
        similarity_threshold=0.9,
    )

    result = cache.get("similar question", scope="model:prefix")

    assert result is not None
    assert result[0].response == "cached answer"
    assert result[1] == pytest.approx(0.95)
    assert "expires_at > now()" in connection.query
    assert connection.parameters[1] == "model:prefix"


def test_pgvector_semantic_cache_rejects_below_threshold() -> None:
    connection = FakeConnection(
        {
            "response": {
                "response": "wrong answer",
                "metadata": {},
                "created_at": "2026-08-18T00:00:00+00:00",
            },
            "similarity": 0.7,
        }
    )
    cache = PgVectorSemanticCache(  # type: ignore[arg-type]
        connection,
        StaticEmbedder(),
        similarity_threshold=0.9,
    )

    assert cache.get("different question", scope="model:prefix") is None
