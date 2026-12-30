"""Exact Redis cache plus pgvector semantic response cache.

The tiers answer different questions:

* Redis exact cache: "Have I seen this identical request before?"
* pgvector semantic cache: "Have I answered a sufficiently similar question
  under the same model/system/retrieval scope?"

On a semantic hit, ``MultiTierCache`` promotes the response into Redis under
the new exact request key. Provider prompt caching is intentionally separate
and lives in ``clients/cache.py`` because it still performs an LLM request.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ai_engineer_lab.clients._common import canonical_json_sha256
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.rag.vector_store import Embedder


class KeyValueBackend(Protocol):
    """Small subset of redis-py's synchronous API used by the exact cache."""

    def get(self, key: str) -> bytes | str | None: ...

    def setex(self, key: str, ttl_seconds: int, value: str) -> Any: ...


class SemanticCacheBackend(Protocol):
    """Contract used by ``MultiTierCache`` for semantic lookup."""

    def get(self, query: str, *, scope: str) -> tuple[CacheEntry, float] | None: ...

    def put(self, query: str, entry: CacheEntry, *, scope: str) -> None: ...


@dataclass(frozen=True)
class CacheEntry:
    """A provider-independent cached response and its useful metadata."""

    response: str
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def from_json(cls, value: bytes | str) -> CacheEntry:
        text = value.decode("utf-8") if isinstance(value, bytes) else value
        return cls.from_mapping(json.loads(text))

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> CacheEntry:
        return cls(
            response=str(value["response"]),
            metadata=dict(value.get("metadata", {})),
            created_at=str(value["created_at"]),
        )


def make_exact_cache_key(request: Mapping[str, Any], *, namespace: str = "responses-v1") -> str:
    """Hash a canonical JSON request so dictionary key order cannot change the key."""
    return f"{namespace}:exact:{canonical_json_sha256(request)}"


class ExactMatchCache:
    """TTL-bound exact response cache backed by Redis-compatible storage."""

    def __init__(
        self,
        backend: KeyValueBackend,
        *,
        ttl_seconds: int = 3600,
        namespace: str = "responses-v1",
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be at least 1")
        self.backend = backend
        self.ttl_seconds = ttl_seconds
        self.namespace = namespace

    def get(self, request: Mapping[str, Any]) -> CacheEntry | None:
        value = self.backend.get(make_exact_cache_key(request, namespace=self.namespace))
        return CacheEntry.from_json(value) if value is not None else None

    def put(self, request: Mapping[str, Any], entry: CacheEntry) -> None:
        self.backend.setex(
            make_exact_cache_key(request, namespace=self.namespace),
            self.ttl_seconds,
            entry.to_json(),
        )


class PgVectorSemanticCache:
    """Nearest-query response cache stored in PostgreSQL with pgvector."""

    def __init__(
        self,
        connection: psycopg.Connection[Any],
        embedder: Embedder,
        *,
        similarity_threshold: float = 0.92,
        ttl_seconds: int = 3600,
    ) -> None:
        if not 0 <= similarity_threshold <= 1:
            raise ValueError("similarity_threshold must be between 0 and 1")
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be at least 1")
        self.connection = connection
        self.embedder = embedder
        self.similarity_threshold = similarity_threshold
        self.ttl_seconds = ttl_seconds

    def setup(self) -> None:
        """Create the semantic-cache table and cosine-search index."""
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(self.connection)
        self.connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS semantic_cache (
                key TEXT PRIMARY KEY,
                scope TEXT NOT NULL,
                query TEXT NOT NULL,
                response JSONB NOT NULL,
                embedding vector({self.embedder.dimension}) NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        self._validate_table_dimension()
        self.connection.execute(
            """
            CREATE INDEX IF NOT EXISTS semantic_cache_embedding_hnsw_idx
            ON semantic_cache USING hnsw (embedding vector_cosine_ops)
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS semantic_cache_scope_idx ON semantic_cache (scope)"
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS semantic_cache_expires_idx ON semantic_cache (expires_at)"
        )
        self.connection.commit()

    def get(self, query: str, *, scope: str) -> tuple[CacheEntry, float] | None:
        """Return the nearest unexpired response only when it clears the threshold."""
        normalized_query = query.strip()
        if not normalized_query:
            raise ValueError("query must not be empty")
        if not scope.strip():
            raise ValueError("scope must not be empty")
        embedding = self.embedder.embed_query(normalized_query)
        self._validate_embedding(embedding)
        query_vector = Vector(embedding)
        row = self.connection.execute(
            """
            SELECT response, 1 - (embedding <=> %s) AS similarity
            FROM semantic_cache
            WHERE scope = %s AND expires_at > now()
            ORDER BY embedding <=> %s
            LIMIT 1
            """,
            (query_vector, scope, query_vector),
        ).fetchone()
        if row is None:
            return None
        similarity = float(row["similarity"])
        if similarity < self.similarity_threshold:
            return None
        return CacheEntry.from_mapping(row["response"]), similarity

    def put(self, query: str, entry: CacheEntry, *, scope: str) -> None:
        """Embed and upsert a response under a scope-safe semantic key."""
        normalized_query = query.strip()
        normalized_scope = scope.strip()
        if not normalized_query:
            raise ValueError("query must not be empty")
        if not normalized_scope:
            raise ValueError("scope must not be empty")
        embedding = self.embedder.embed_query(normalized_query)
        self._validate_embedding(embedding)
        key_material = f"{normalized_scope}\0{normalized_query}".encode()
        key = hashlib.sha256(key_material).hexdigest()
        self.connection.execute(
            """
            INSERT INTO semantic_cache (
                key, scope, query, response, embedding, expires_at
            )
            VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => %s))
            ON CONFLICT (key) DO UPDATE SET
                response = EXCLUDED.response,
                embedding = EXCLUDED.embedding,
                expires_at = EXCLUDED.expires_at,
                updated_at = now()
            """,
            (
                key,
                normalized_scope,
                normalized_query,
                Jsonb(asdict(entry)),
                Vector(embedding),
                self.ttl_seconds,
            ),
        )
        self.connection.commit()

    def prune_expired(self) -> int:
        """Delete expired semantic rows and return the affected row count."""
        result = self.connection.execute("DELETE FROM semantic_cache WHERE expires_at <= now()")
        self.connection.commit()
        return int(result.rowcount)

    def _validate_embedding(self, embedding: list[float]) -> None:
        if len(embedding) != self.embedder.dimension:
            raise ValueError(
                f"expected embedding dimension {self.embedder.dimension}, got {len(embedding)}"
            )

    def _validate_table_dimension(self) -> None:
        row = self.connection.execute(
            """
            SELECT atttypmod AS dimension
            FROM pg_attribute
            WHERE attrelid = 'semantic_cache'::regclass
              AND attname = 'embedding'
              AND NOT attisdropped
            """
        ).fetchone()
        if row is None:
            raise ValueError("semantic_cache embedding column is missing")
        actual = int(row["dimension"])
        if actual != self.embedder.dimension:
            raise ValueError(
                "semantic_cache embedding dimension mismatch: "
                f"table={actual}, embedder={self.embedder.dimension}"
            )


class CacheSource(StrEnum):
    EXACT = "exact"
    SEMANTIC = "semantic"


@dataclass(frozen=True)
class CacheHit:
    entry: CacheEntry
    source: CacheSource
    similarity: float | None = None


@dataclass
class CacheStats:
    exact_hits: int = 0
    semantic_hits: int = 0
    misses: int = 0

    @property
    def requests(self) -> int:
        return self.exact_hits + self.semantic_hits + self.misses

    @property
    def hit_rate(self) -> float:
        return (self.exact_hits + self.semantic_hits) / self.requests if self.requests else 0.0


class MultiTierCache:
    """Read-through two-tier cache with semantic-to-exact promotion."""

    def __init__(self, exact: ExactMatchCache, semantic: SemanticCacheBackend) -> None:
        self.exact = exact
        self.semantic = semantic
        self.stats = CacheStats()

    def lookup(
        self,
        request: Mapping[str, Any],
        *,
        semantic_query: str,
        semantic_scope: str,
    ) -> CacheHit | None:
        exact_entry = self.exact.get(request)
        if exact_entry is not None:
            self.stats.exact_hits += 1
            return CacheHit(entry=exact_entry, source=CacheSource.EXACT)

        semantic_result = self.semantic.get(semantic_query, scope=semantic_scope)
        if semantic_result is not None:
            entry, similarity = semantic_result
            self.exact.put(request, entry)
            self.stats.semantic_hits += 1
            return CacheHit(entry=entry, source=CacheSource.SEMANTIC, similarity=similarity)

        self.stats.misses += 1
        return None

    def store(
        self,
        request: Mapping[str, Any],
        entry: CacheEntry,
        *,
        semantic_query: str,
        semantic_scope: str,
    ) -> None:
        self.exact.put(request, entry)
        self.semantic.put(semantic_query, entry, scope=semantic_scope)


@contextmanager
def redis_exact_cache(
    redis_url: str | None = None,
    *,
    ttl_seconds: int | None = None,
    namespace: str = "responses-v1",
) -> Iterator[ExactMatchCache]:
    """Open and close a Redis-backed exact cache using project settings."""
    try:
        from redis import Redis
    except ImportError as error:  # pragma: no cover - exercised after dependency installation
        raise RuntimeError("Install the 'redis' package to use the Redis exact cache") from error

    settings = get_settings()
    client = Redis.from_url(redis_url or settings.redis_url)
    client.ping()
    try:
        yield ExactMatchCache(
            client,
            ttl_seconds=ttl_seconds or settings.cache_ttl_seconds,
            namespace=namespace,
        )
    finally:
        client.close()


@contextmanager
def postgres_semantic_cache(
    embedder: Embedder,
    conn_string: str | None = None,
    *,
    similarity_threshold: float | None = None,
    ttl_seconds: int | None = None,
) -> Iterator[PgVectorSemanticCache]:
    """Open and prepare the pgvector semantic cache using project settings."""
    settings = get_settings()
    database_uri = conn_string or settings.postgres_tracking_uri
    with psycopg.connect(database_uri, row_factory=dict_row) as connection:
        cache = PgVectorSemanticCache(
            connection,
            embedder,
            similarity_threshold=(
                similarity_threshold
                if similarity_threshold is not None
                else settings.semantic_cache_threshold
            ),
            ttl_seconds=ttl_seconds or settings.cache_ttl_seconds,
        )
        cache.setup()
        yield cache
