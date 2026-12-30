"""PostgreSQL/pgvector storage and cosine-similarity retrieval.

The vector store accepts an embedding provider through a small protocol. The
included ``HashingEmbedder`` is deterministic and offline, making the database
flow reproducible without an API key. Replace it with a model-backed embedder
later without changing the storage or retrieval interface.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.rag.chunking import Chunk
from ai_engineer_lab.rag.stopwords import content_tokens

TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
DEFAULT_EMBEDDING_DIMENSION = 128
# Bump when the way text is turned into tokens changes: vectors made the old way are then not reused for a new version of
# a document (rag/versioning.embedding_model_id), so a re-uploaded document is embedded again, consistently.
TOKENIZER_VERSION = 2  # 2: stop words are left out (rag/stopwords.py)


class Embedder(Protocol):
    """Minimal contract supported by the vector store."""

    @property
    def dimension(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


@dataclass(frozen=True)
class SearchResult:
    """One retrieved chunk ordered by descending cosine similarity."""

    chunk_id: str
    text: str
    source: str
    chunk_index: int
    metadata: dict[str, Any]
    similarity: float


@dataclass(frozen=True)
class FullTextSearchResult:
    """One PostgreSQL full-text result ordered by lexical relevance."""

    chunk_id: str
    text: str
    source: str
    chunk_index: int
    metadata: dict[str, Any]
    relevance: float


class HashingEmbedder:
    """Offline feature-hashing embedder for infrastructure demonstrations.

    It is not a replacement for a semantic embedding model. It maps identical
    lowercase tokens to identical dimensions, which is sufficient to prove
    insertion, filtering, and nearest-neighbor ordering locally. Stop words
    ("what", "about", "the") are left out, so a question and a passage are close
    because they share content words, not because both contain "the"; text made
    only of stop words is still embedded whole.
    """

    def __init__(self, dimension: int = DEFAULT_EMBEDDING_DIMENSION) -> None:
        if not is_real_int(dimension) or dimension < 2:
            raise ValueError("embedding dimension must be at least 2")
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_id(self) -> str:
        """What the vector store records with each chunk (the dimension is appended); a subclass has its own."""
        return f"{type(self).__name__}-v{TOKENIZER_VERSION}"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        tokens = content_tokens(TOKEN_PATTERN.findall(text.lower()))
        if not tokens:
            raise ValueError("cannot embed empty text")
        counts = Counter(tokens)
        vector = [0.0] * self.dimension
        for token, count in counts.items():
            digest = hashlib.sha256(token.encode()).digest()
            position = int.from_bytes(digest[:8], "big") % self.dimension
            sign = 1.0 if digest[8] & 1 else -1.0
            vector[position] += sign * count
        magnitude = math.sqrt(sum(value * value for value in vector))
        if math.isclose(magnitude, 0.0, abs_tol=1e-12):
            return vector
        return [value / magnitude for value in vector]


class PgVectorStore:
    """Store chunks and retrieve them with pgvector cosine distance."""

    def __init__(self, connection: psycopg.Connection[Any], embedder: Embedder) -> None:
        if embedder.dimension < 1:
            raise ValueError("embedder dimension must be positive")
        self.connection = connection
        self.embedder = embedder

    def setup(self) -> None:
        """Enable pgvector and create the chunk table and HNSW index."""
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(self.connection)
        self.connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS rag_chunks (
                id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                source TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                start_char INTEGER NOT NULL,
                end_char INTEGER NOT NULL,
                strategy TEXT NOT NULL,
                metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                embedding vector({self.embedder.dimension}) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        self._validate_table_dimension()
        self.connection.execute(
            """
            CREATE INDEX IF NOT EXISTS rag_chunks_embedding_hnsw_idx
            ON rag_chunks USING hnsw (embedding vector_cosine_ops)
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS rag_chunks_source_idx ON rag_chunks (source)"
        )
        self.connection.execute(
            """
            CREATE INDEX IF NOT EXISTS rag_chunks_text_fts_idx
            ON rag_chunks USING gin (to_tsvector('english', text))
            """
        )
        self.connection.commit()

    def upsert(self, chunks: Sequence[Chunk]) -> int:
        """Embed and insert chunks, updating rows with the same stable chunk ID."""
        if not chunks:
            return 0
        embeddings = self.embedder.embed_documents([chunk.text for chunk in chunks])
        if len(embeddings) != len(chunks):
            raise ValueError("embedder returned a different number of embeddings than chunks")
        rows = []
        for chunk, embedding in zip(chunks, embeddings, strict=True):
            self._validate_embedding(embedding)
            rows.append(
                (
                    chunk.id,
                    chunk.text,
                    chunk.source,
                    chunk.index,
                    chunk.start_char,
                    chunk.end_char,
                    chunk.strategy.value,
                    Jsonb(chunk.metadata),
                    Vector(embedding),
                )
            )
        with self.connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO rag_chunks (
                    id, text, source, chunk_index, start_char, end_char,
                    strategy, metadata, embedding
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    text = EXCLUDED.text,
                    source = EXCLUDED.source,
                    chunk_index = EXCLUDED.chunk_index,
                    start_char = EXCLUDED.start_char,
                    end_char = EXCLUDED.end_char,
                    strategy = EXCLUDED.strategy,
                    metadata = EXCLUDED.metadata,
                    embedding = EXCLUDED.embedding,
                    updated_at = now()
                """,
                rows,
            )
        self.connection.commit()
        return len(rows)

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        source: str | None = None,
    ) -> list[SearchResult]:
        """Return nearest chunks using cosine similarity, optionally by source."""
        if not query.strip():
            raise ValueError("query must not be empty")
        if not is_real_int(limit) or limit < 1:
            raise ValueError("limit must be at least 1")
        embedding = self.embedder.embed_query(query)
        self._validate_embedding(embedding)
        query_vector = Vector(embedding)

        select = """
            SELECT id, text, source, chunk_index, metadata,
                   1 - (embedding <=> %s) AS similarity
            FROM rag_chunks
        """
        if source is None:
            result = self.connection.execute(
                select + " ORDER BY embedding <=> %s LIMIT %s",
                (query_vector, query_vector, limit),
            )
        else:
            result = self.connection.execute(
                select + " WHERE source = %s ORDER BY embedding <=> %s LIMIT %s",
                (query_vector, source, query_vector, limit),
            )
        return [
            SearchResult(
                chunk_id=row["id"],
                text=row["text"],
                source=row["source"],
                chunk_index=row["chunk_index"],
                metadata=row["metadata"],
                similarity=float(row["similarity"]),
            )
            for row in result.fetchall()
        ]

    def count(self) -> int:
        """Return the number of indexed chunks."""
        row = self.connection.execute("SELECT count(*) AS count FROM rag_chunks").fetchone()
        assert row is not None
        return int(row["count"])

    def search_full_text(
        self,
        query: str,
        *,
        limit: int = 5,
        source: str | None = None,
    ) -> list[FullTextSearchResult]:
        """Return lexical matches using PostgreSQL full-text search.

        This is intentionally separate from ``search``: vector similarity and
        lexical relevance have different score scales, so hybrid search fuses their
        ranks rather than trying to add their raw scores together.
        """
        if not query.strip():
            raise ValueError("query must not be empty")
        if not is_real_int(limit) or limit < 1:
            raise ValueError("limit must be at least 1")

        select = """
            SELECT id, text, source, chunk_index, metadata,
                   ts_rank_cd(
                       to_tsvector('english', text),
                       websearch_to_tsquery('english', %s)
                   ) AS relevance
            FROM rag_chunks
        """
        if source is None:
            result = self.connection.execute(
                select
                + """
                    WHERE to_tsvector('english', text)
                          @@ websearch_to_tsquery('english', %s)
                    ORDER BY relevance DESC, id ASC
                    LIMIT %s
                """,
                (query, query, limit),
            )
        else:
            result = self.connection.execute(
                select
                + """
                    WHERE source = %s
                      AND to_tsvector('english', text)
                          @@ websearch_to_tsquery('english', %s)
                    ORDER BY relevance DESC, id ASC
                    LIMIT %s
                """,
                (query, source, query, limit),
            )
        return [
            FullTextSearchResult(
                chunk_id=row["id"],
                text=row["text"],
                source=row["source"],
                chunk_index=row["chunk_index"],
                metadata=row["metadata"],
                relevance=float(row["relevance"]),
            )
            for row in result.fetchall()
        ]

    def _validate_embedding(self, embedding: Sequence[float]) -> None:
        if len(embedding) != self.embedder.dimension:
            raise ValueError(
                f"expected embedding dimension {self.embedder.dimension}, got {len(embedding)}"
            )

    def _validate_table_dimension(self) -> None:
        row = self.connection.execute(
            """
            SELECT atttypmod AS dimension
            FROM pg_attribute
            WHERE attrelid = 'rag_chunks'::regclass
              AND attname = 'embedding'
              AND NOT attisdropped
            """
        ).fetchone()
        assert row is not None
        actual = int(row["dimension"])
        if actual != self.embedder.dimension:
            raise ValueError(
                "rag_chunks embedding dimension mismatch: "
                f"table={actual}, embedder={self.embedder.dimension}"
            )


@contextmanager
def postgres_vector_store(
    embedder: Embedder,
    conn_string: str | None = None,
) -> Iterator[PgVectorStore]:
    """Open, prepare, and close a PostgreSQL-backed vector store."""
    database_uri = conn_string or get_settings().postgres_tracking_uri
    with psycopg.connect(database_uri, row_factory=dict_row) as connection:
        store = PgVectorStore(connection, embedder)
        store.setup()
        yield store
