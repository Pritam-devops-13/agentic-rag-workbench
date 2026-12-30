"""Tenant-scoped, versioned document metadata and pgvector chunk storage.

A document is a name within an organization (``versioning.filename_key``); each upload of different content is a
new version. A version starts as a *draft* (indexed, never searched) and becomes *published* (searched); the
previous published version is *superseded*. Chunks are never overwritten: each carries the corpus sequence number
from which it was live and the one at which it stopped, so the corpus at any past moment can be queried again and
an answer traced to exactly the text it was given. Rolling back publishes a copy of an older version as a new one,
so history is only ever appended to. ``versioning`` explains the rules; ``document_schema`` holds the migrations.
"""

from __future__ import annotations

import contextlib
import hashlib
import uuid
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.splitting import Splitting
from ai_engineer_lab.persistence.locks import AdvisoryLock
from ai_engineer_lab.rag import document_schema
from ai_engineer_lab.rag.chunking import Chunk
from ai_engineer_lab.rag.vector_store import (
    Embedder,
    FullTextSearchResult,
    SearchResult,
)
from ai_engineer_lab.rag.versioning import (
    Change,
    chunk_sha256,
    document_id_for,
    embedding_model_id,
    filename_key,
    page_number,
)

_SQL_AND = " AND "
_NAME_TAKEN = "That name is taken."
_INDEX_DOCUMENT_OPTIONS = frozenset(
    {
        "filename",
        "content_sha256",
        "size_bytes",
        "created_by",
        "chunks",
        "uploaded_by_role",
        "page_count",
        "file_type",
        "blob_key",
        "job_id",
        "correlation_id",
        "publish",
        "collection_id",
        "splitting",
        "assumed_splitting",
    }
)


def _replace_document(document: IndexedDocument, **changes: Any) -> IndexedDocument:
    return cast(IndexedDocument, replace(document, **changes))


@dataclass(frozen=True)
class IndexedDocument:
    document_id: str
    filename: str
    content_sha256: str
    size_bytes: int
    chunk_count: int
    created_by: str  # the owner: whoever uploaded the first version
    created_at: Any
    latest_version: int = 1
    published_version: int | None = 1
    page_count: int | None = None
    file_type: str | None = None
    uploaded_by_role: str | None = None
    updated_by: str | None = None
    updated_at: Any = None
    blob_key: str | None = None
    deleted_at: Any = None
    collection_id: str = (
        "general"  # DEFAULT_COLLECTION, spelled out because it is defined further down
    )
    # What the call that returned this did (``index_document`` only).
    change: Change | None = None
    version: int | None = None  # the version that call wrote or found
    chunks_reused: int = 0
    chunks_embedded: int = 0


@dataclass(frozen=True)
class DocumentVersion:
    document_id: str
    version: int
    state: str
    filename: str
    content_sha256: str
    size_bytes: int
    page_count: int | None
    file_type: str | None
    chunk_count: int
    chunks_reused: int
    chunks_embedded: int
    embedding_model: str | None
    blob_key: str | None
    rolled_back_from: int | None
    uploaded_by: str
    uploaded_by_role: str | None
    job_id: str | None
    correlation_id: str | None
    created_seq: int
    created_at: Any
    published_seq: int | None
    published_at: Any
    published_by: str | None
    published_by_role: str | None
    retired_seq: int | None
    # How it was split into passages; None for a version written before a person could choose (core/splitting.py).
    chunk_size: int | None = None
    chunk_overlap: int | None = None


@dataclass(frozen=True)
class DocumentEvent:
    seq: int
    document_id: str
    version: int | None
    event: str
    actor_id: str
    actor_role: str | None
    filename: str
    content_sha256: str | None
    detail: dict[str, Any]
    created_at: Any


@dataclass(frozen=True)
class DiffChunk:
    chunk_sha256: str
    chunk_index: int
    page_number: int | None
    text: str


@dataclass(frozen=True)
class VersionDiff:
    document_id: str
    from_version: int
    to_version: int
    removed: list[DiffChunk]
    added: list[DiffChunk]
    unchanged: int


class VersionStateError(ValueError):
    """The version is not in a state that allows the operation (e.g. publishing a discarded draft)."""


DEFAULT_COLLECTION = "general"  # virtual: always exists, always open to the whole organization
SETUP_LOCK_ID = AdvisoryLock.TENANT_STORE_SETUP
OPEN = "org"  # every member of the organization may read the collection (the way documents always were)
RESTRICTED = "restricted"  # only the people and groups WorkOS says may
MAX_COLLECTION_NAME = 80
# The collection every workspace's watch folder indexes into.
WATCH_COLLECTION_NAME = "Watched files"


def watch_collection_name(workspace_name: str) -> str:
    """Collection names are unique in an organization, so each workspace's watch collection carries its workspace's name."""
    return f"{WATCH_COLLECTION_NAME} - {workspace_name}"[:MAX_COLLECTION_NAME]


class CollectionNotFound(KeyError):
    pass


class CollectionNameTaken(ValueError):
    pass


class CollectionNotEmpty(ValueError):
    pass


class CollectionMismatch(ValueError):
    """An upload named a collection, but the document of that name already lives in another one."""


class DuplicateContent(ValueError):
    """The bytes being uploaded are already indexed under another name, in the collection they would go into.

    ``existing`` is that document. Raised before anything is read, embedded or stored (see ``find_duplicate``)."""

    def __init__(self, existing: IndexedDocument) -> None:
        super().__init__(
            f"This file's content is already indexed as \u201c{existing.filename}\u201d in the same collection, "
            "so it was not processed again."
        )
        self.existing = existing


PROJECT_PARENT = "project"  # the value of ``parent_type`` for a collection inside a workspace


class ProjectNotFound(KeyError):
    pass


class ProjectNameTaken(ValueError):
    pass


class ProjectNotEmpty(ValueError):
    pass


@dataclass(frozen=True)
class Project:
    """A workspace: a team's container for collections (the WorkOS resource type ``project``)."""

    project_id: str
    name: str
    description: str = ""
    created_by: str | None = None
    created_at: Any = None
    collection_count: int = 0
    # Where files dropped in the workspace's watch folder are indexed.
    watch_collection_id: str | None = None


@dataclass(frozen=True)
class Collection:
    collection_id: str
    name: str
    visibility: str
    created_by: str | None = None
    created_at: Any = None
    parent_type: str | None = None  # the WorkOS parent; None means the organization
    parent_id: str | None = None
    document_count: int = 0

    @property
    def restricted(self) -> bool:
        return self.visibility == RESTRICTED

    @property
    def project_id(self) -> str | None:
        """The workspace this collection is in, or None when it sits directly under the organization."""
        return self.parent_id if self.parent_type == PROJECT_PARENT else None

    @property
    def governed(self) -> bool:
        """Whether WorkOS (not the role table) decides who may *write* here: restricted, or inside a workspace."""
        return self.restricted or self.project_id is not None


def collection_name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


_DOCUMENT_COLUMNS = """
    id, filename, content_sha256, size_bytes, chunk_count, created_by, created_at, latest_version,
    published_version, page_count, file_type, uploaded_by_role, updated_by, updated_at, blob_key, deleted_at,
    collection_id
"""
_VERSION_COLUMNS = """
    document_id, version, state, filename, content_sha256, size_bytes, page_count, file_type, chunk_count,
    chunks_reused, chunks_embedded, embedding_model, blob_key, rolled_back_from, uploaded_by, uploaded_by_role,
    job_id, correlation_id, created_seq, created_at, published_seq, published_at, published_by,
    published_by_role, retired_seq, chunk_size, chunk_overlap
"""


def _stored_chunk_id(document_id: str, chunk_id: str) -> str:
    """A chunk's own id hashes its file name, position and text, and says nothing about which document it is in,
    while the table's key is (tenant, chunk id). A re-saved copy of a file (the bytes change, the words do not) is
    a new document with the same chunk ids, and indexing it failed on the key. Scoping the stored id to the document
    keeps two documents' chunks apart, and re-indexing one document still replaces exactly its own chunks."""
    return hashlib.sha256(f"{document_id}\0{chunk_id}".encode()).hexdigest()[:24]


def _versioned_chunk_id(document_id: str, version: int, chunk_id: str) -> str:
    """Every version keeps its own chunk rows (history is never overwritten), so the id includes the version."""
    return _stored_chunk_id(f"{document_id}\0v{version}", chunk_id)


class _Fetched:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return self._rows


class TenantPgVectorStore:
    """A vector store bound to exactly one authenticated WorkOS organization."""

    def __init__(
        self,
        connection: psycopg.Connection[Any],
        embedder: Embedder,
        tenant_id: str,
    ) -> None:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        self.connection = connection
        self.embedder = embedder
        self.tenant_id = tenant_id
        # What searches see: the published corpus now (default), as it was at a past sequence number, or now with
        # one draft version in place of its document's published one.
        self._as_of_seq: int | None = None
        self._preview: tuple[str, int] | None = None
        # None: no restriction (what every caller had before collections). Otherwise the restricted collections the
        # caller may read; searches and listings then see those plus every open collection, and nothing else.
        self._readable: frozenset[str] | None = None
        # None: no further limit. Otherwise searches and listings see exactly these collections (and only those that
        # ``_readable`` also allows): a channel answers from its workspace's collections and nothing else.
        self._only: frozenset[str] | None = None
        # None: no further limit. Otherwise *searches* look in exactly these documents (and only those the limits above also allow):
        # a follow-up question looks first in the documents its conversation has been using. Listings are not affected.
        self._documents: frozenset[str] | None = None

    def _view(self) -> TenantPgVectorStore:
        view = TenantPgVectorStore(self.connection, self.embedder, self.tenant_id)
        view._as_of_seq = self._as_of_seq
        view._preview = self._preview
        view._readable = self._readable  # a derived view must never lose the restriction
        view._only = self._only
        view._documents = self._documents
        return view

    def as_of(self, seq: int) -> TenantPgVectorStore:
        """A view of the same store that searches the corpus as it was at ``seq``."""
        if seq < 0:
            raise ValueError("seq must not be negative")
        view = self._view()
        view._as_of_seq = seq
        view._preview = None
        return view

    def previewing(self, document_id: str, version: int) -> TenantPgVectorStore:
        """A view that searches the published corpus with ``version`` of ``document_id`` in place of the
        published one (to try a draft before publishing it)."""
        view = self._view()
        view._as_of_seq = None
        view._preview = (document_id, version)
        return view

    def visible_to(self, restricted_collection_ids: Sequence[str]) -> TenantPgVectorStore:
        """A view that searches and lists only the open collections and the given restricted ones.

        This is where "the agent answers only from what the asker may read" is enforced: the caller works out which
        restricted collections the person may read (with WorkOS) and passes exactly those. A view that is already
        restricted can only be narrowed, never widened."""
        view = self._view()
        given = frozenset(restricted_collection_ids)
        view._readable = given if self._readable is None else given & self._readable
        return view

    def within(self, collection_ids: Sequence[str]) -> TenantPgVectorStore:
        """A view that searches and lists exactly these collections and no others (not even the default one unless it
        is named). Like ``visible_to`` it can only narrow: asked after ``visible_to`` it keeps what both allow, and
        an empty list sees nothing."""
        view = self._view()
        given = frozenset(collection_ids)
        view._only = given if self._only is None else given & self._only
        return view

    def focused_on(self, document_ids: Sequence[str]) -> TenantPgVectorStore:
        """A view whose searches look only in these documents (the other limits of this view still apply, so it can only narrow:
        a document the caller may not read is not found by naming it). An empty list finds nothing. The point in time
        (``as_of``) and a draft being previewed are kept."""
        view = self._view()
        given = frozenset(document_ids)
        view._documents = given if self._documents is None else given & self._documents
        return view

    def _collection_scope(self, alias: str) -> tuple[str, list[Any]] | None:
        """The SQL condition on a ``tenant_documents`` row (named ``alias``) that limits it to the collections this view
        may read, and its parameters; None when the view is not restricted."""
        parts: list[str] = []
        params: list[Any] = []
        if self._readable is not None:
            parts.append(
                f"({alias}.collection_id = %s OR {alias}.collection_id = ANY(%s::text[]) OR {alias}.collection_id IN "
                f"(SELECT k.id FROM tenant_collections k "
                f"WHERE k.tenant_id = {alias}.tenant_id AND k.visibility = 'org'))"
            )
            params += [DEFAULT_COLLECTION, sorted(self._readable)]
        if self._only is not None:
            parts.append(f"{alias}.collection_id = ANY(%s::text[])")
            params.append(sorted(self._only))
        if not parts:
            return None
        return _SQL_AND.join(parts), params

    def _chunk_scope(self) -> tuple[str, list[Any]] | None:
        """The same limit, for a chunk (alias ``c``): through the document it belongs to, so moving a document between
        collections is one row update and no chunk ever carries a stale collection."""
        parts: list[str] = []
        params: list[Any] = []
        scope = self._collection_scope("d")
        if scope is not None:
            sql, scope_params = scope
            parts.append(
                "EXISTS (SELECT 1 FROM tenant_documents d "
                f"WHERE d.tenant_id = c.tenant_id AND d.id = c.document_id AND {sql})"
            )
            params += scope_params
        if self._documents is not None:
            parts.append("c.document_id = ANY(%s::text[])")
            params.append(sorted(self._documents))
        return (_SQL_AND.join(parts), params) if parts else None

    def setup(self) -> None:
        # Serialize first-run DDL across API workers. PostgreSQL releases this
        # transaction-scoped lock when the setup transaction commits.
        self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
        self.connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(self.connection)
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS tenant_documents (
                tenant_id TEXT NOT NULL,
                id TEXT NOT NULL,
                filename TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                size_bytes BIGINT NOT NULL,
                chunk_count INTEGER NOT NULL,
                created_by TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (tenant_id, id),
                UNIQUE (tenant_id, content_sha256)
            )
            """
        )
        self.connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS tenant_rag_chunks (
                tenant_id TEXT NOT NULL,
                document_id TEXT NOT NULL,
                id TEXT NOT NULL,
                text TEXT NOT NULL,
                source TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                start_char INTEGER NOT NULL,
                end_char INTEGER NOT NULL,
                strategy TEXT NOT NULL,
                metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                embedding vector({self.embedder.dimension}) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (tenant_id, id),
                FOREIGN KEY (tenant_id, document_id)
                    REFERENCES tenant_documents (tenant_id, id) ON DELETE CASCADE
            )
            """
        )
        self._validate_table_dimension()
        self.connection.execute(
            """
            CREATE INDEX IF NOT EXISTS tenant_rag_chunks_embedding_hnsw_idx
            ON tenant_rag_chunks USING hnsw (embedding vector_cosine_ops)
            """
        )
        self.connection.execute(
            """
            CREATE INDEX IF NOT EXISTS tenant_rag_chunks_tenant_idx
            ON tenant_rag_chunks (tenant_id, document_id)
            """
        )
        self.connection.execute(
            """
            CREATE INDEX IF NOT EXISTS tenant_rag_chunks_text_fts_idx
            ON tenant_rag_chunks USING gin (to_tsvector('english', text))
            """
        )
        document_schema.apply_migrations(self.connection)
        self.connection.commit()
        document_schema.mark_applied(self.connection)

    def _read(self, query: Any, params: Any = ()) -> _Fetched:
        """Run a read and, unless a transaction was already open, end the one it started.

        psycopg is not in autocommit mode, so a bare SELECT opens a transaction that stays open. A write after it
        would then run in a savepoint of that transaction and commit only when the request ends, holding its row
        locks (and blocking other requests' setup) for the whole request.
        """
        info = getattr(self.connection, "info", None)
        was_idle = getattr(info, "transaction_status", None) == psycopg.pq.TransactionStatus.IDLE
        rows = self.connection.execute(query, params).fetchall()
        if was_idle:
            self.connection.commit()
        return _Fetched(rows)

    def _writable(self) -> None:
        """Every write commits when it returns. A read left open by a caller (an implicit transaction) is ended first,
        or the write would run in a savepoint of it and stay uncommitted, holding its locks. Inside a transaction
        block the caller opened explicitly, psycopg refuses the commit and the caller keeps control."""
        info = getattr(self.connection, "info", None)
        if getattr(info, "transaction_status", None) == psycopg.pq.TransactionStatus.INTRANS:
            with contextlib.suppress(psycopg.ProgrammingError):
                self.connection.commit()

    # ── reading ──────────────────────────────────────────────────────────────

    def find_by_filename(self, filename: str) -> IndexedDocument | None:
        """The document that an upload named ``filename`` would become a new version of (deleted ones too)."""
        row = self._read(
            f"SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents WHERE tenant_id = %s AND filename_key = %s",
            (self.tenant_id, filename_key(filename)),
        ).fetchone()
        return None if row is None else self._map_document(row)

    def find_unchanged(
        self,
        filename: str,
        content_sha256: str,
        splitting: Splitting | None = None,
        *,
        assumed: Splitting | None = None,
    ) -> IndexedDocument | None:
        """The current document if uploading these bytes under this name, split this way, would change nothing, else None.

        Without ``splitting`` only the bytes are compared. With it, the same bytes split another way are not "unchanged": they
        are a new version with the same content and different passages (see ``_unchanged``).
        """
        existing = self.find_by_filename(filename)
        return (
            None
            if existing is None
            else self._unchanged(existing, content_sha256, splitting, assumed)
        )

    def find_duplicate(
        self, content_sha256: str, *, filename: str, collection_id: str | None = None
    ) -> IndexedDocument | None:
        """Another document, in the collection an upload of ``filename`` would go into, that already holds these bytes.

        This is the whole point of keeping a hash: comparing 64 characters costs one indexed lookup, and it lets an upload be
        refused *before* the expensive part. The same bytes uploaded again would be read out of the file, split into chunks,
        embedded (a paid model call per chunk), stored as an original, written as rows and vectors that every later search has
        to scan, and would then compete with the first copy for the same slots in every answer (two identical passages in the
        top results mean one fewer different one, and are sent to the language model, which charges for them again as input
        tokens, on every question). None of that buys anything.

        Only the collection the upload goes into is compared. The same file kept in two collections is a real case (each has its
        own readers), and looking across collections would also tell someone that a file exists in one they may not read.
        A document of the same name is not a duplicate here: that is a new version, or no change at all (``find_unchanged``).
        Deleted documents, and versions that were discarded or withdrawn, do not count: that content is not indexed.
        """
        existing = self.find_by_filename(filename)
        target = collection_id or (existing.collection_id if existing is not None else DEFAULT_COLLECTION)
        row = self._read(
            f"""
            SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents
            WHERE tenant_id = %s AND deleted_at IS NULL AND collection_id = %s AND filename_key <> %s
              AND id IN (
                SELECT document_id FROM tenant_document_versions
                WHERE tenant_id = %s AND content_sha256 = %s AND state IN ('draft', 'published')
              )
            ORDER BY created_at, id LIMIT 1
            """,
            (self.tenant_id, target, filename_key(filename), self.tenant_id, content_sha256),
        ).fetchone()
        return None if row is None else self._map_document(row)

    def latest_version(self, document_id: str) -> DocumentVersion | None:
        row = self._read(
            f"""
            SELECT {_VERSION_COLUMNS} FROM tenant_document_versions
            WHERE tenant_id = %s AND document_id = %s ORDER BY version DESC LIMIT 1
            """,
            (self.tenant_id, document_id),
        ).fetchone()
        return None if row is None else _map_version(row)

    def get_document(self, document_id: str, *, include_deleted: bool = False) -> IndexedDocument:
        row = self._read(
            f"SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, document_id),
        ).fetchone()
        if row is None or (row["deleted_at"] is not None and not include_deleted):
            raise KeyError(document_id)
        return self._map_document(row)

    def list_documents(self) -> list[IndexedDocument]:
        scope = self._collection_scope("tenant_documents")
        rows = self._read(
            f"""
            SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents
            WHERE tenant_id = %s AND deleted_at IS NULL{_SQL_AND + scope[0] if scope else ""}
            ORDER BY created_at DESC, id DESC
            """,
            (self.tenant_id, *(scope[1] if scope else [])),
        ).fetchall()
        return [self._map_document(row) for row in rows]

    # ── collections ──────────────────────────────────────────────────────────

    _COLLECTION_COLUMNS = "id, name, visibility, parent_type, parent_id, created_by, created_at"

    def _map_collection(self, row: dict[str, Any], count: int = 0) -> Collection:
        return Collection(
            collection_id=row["id"],
            name=row["name"],
            visibility=row["visibility"],
            created_by=row.get("created_by"),
            created_at=row.get("created_at"),
            parent_type=row.get("parent_type"),
            parent_id=row.get("parent_id"),
            document_count=count,
        )

    def _general(self) -> Collection:
        row = self._read(
            "SELECT count(*) AS n FROM tenant_documents "
            "WHERE tenant_id = %s AND collection_id = %s AND deleted_at IS NULL",
            (self.tenant_id, DEFAULT_COLLECTION),
        ).fetchone()
        return Collection(DEFAULT_COLLECTION, "General", OPEN, document_count=int(row["n"]))

    def _may_see_collection(self, collection: Collection) -> bool:
        return (self._only is None or collection.collection_id in self._only) and (
            self._readable is None
            or not collection.restricted
            or collection.collection_id in self._readable
        )

    def list_collections(self) -> list[Collection]:
        """The collections this view may know about: the default one, the open ones and the restricted ones it may read
        (a restricted collection's existence is not shown to anyone else)."""
        rows = self._read(
            f"""
            SELECT {", ".join("k." + c for c in self._COLLECTION_COLUMNS.split(", "))},
                   count(d.id) FILTER (WHERE d.deleted_at IS NULL) AS document_count
            FROM tenant_collections k
            LEFT JOIN tenant_documents d ON d.tenant_id = k.tenant_id AND d.collection_id = k.id
            WHERE k.tenant_id = %s
            GROUP BY k.tenant_id, k.id
            ORDER BY lower(k.name), k.id
            """,
            (self.tenant_id,),
        ).fetchall()
        found = [self._map_collection(row, int(row["document_count"])) for row in rows]
        general = [self._general()] if self._only is None or DEFAULT_COLLECTION in self._only else []
        return [*general, *(c for c in found if self._may_see_collection(c))]

    def restricted_collections(self) -> list[Collection]:
        """Every restricted collection of the organization (not filtered by what this view may read): the set a request
        has to ask WorkOS about. Empty for an organization that restricts nothing, which then never needs to ask."""
        rows = self._read(
            f"SELECT {self._COLLECTION_COLUMNS} FROM tenant_collections "
            "WHERE tenant_id = %s AND visibility = 'restricted' ORDER BY id",
            (self.tenant_id,),
        ).fetchall()
        return [self._map_collection(row) for row in rows]

    def get_collection(self, collection_id: str) -> Collection:
        if collection_id == DEFAULT_COLLECTION:
            if self._only is not None and DEFAULT_COLLECTION not in self._only:
                raise CollectionNotFound(collection_id)
            return self._general()
        row = self._read(
            f"SELECT {self._COLLECTION_COLUMNS} FROM tenant_collections WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, collection_id),
        ).fetchone()
        if row is None:
            raise CollectionNotFound(collection_id)
        collection = self._map_collection(row)
        if not self._may_see_collection(collection):
            raise CollectionNotFound(
                collection_id
            )  # indistinguishable from one that does not exist
        return collection

    def create_collection(
        self,
        name: str,
        *,
        created_by: str,
        visibility: str = OPEN,
        project_id: str | None = None,
    ) -> Collection:
        """A new collection, directly under the organization or inside the workspace ``project_id``."""
        clean = " ".join(name.split())
        if not clean:
            raise ValueError("A collection needs a name.")
        if len(clean) > MAX_COLLECTION_NAME:
            raise ValueError(f"A collection name is at most {MAX_COLLECTION_NAME} characters.")
        if visibility not in (OPEN, RESTRICTED):
            raise ValueError("visibility must be 'org' or 'restricted'")
        key = collection_name_key(clean)
        if key == collection_name_key("General"):
            raise CollectionNameTaken(
                _NAME_TAKEN
            )  # the default collection is virtual but reserved
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            if project_id is not None:
                self._share_lock_project(cursor, project_id)
            row = cursor.execute(
                f"""
                INSERT INTO tenant_collections (
                    tenant_id, id, name, name_key, visibility, parent_type, parent_id, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, name_key) DO NOTHING
                RETURNING {self._COLLECTION_COLUMNS}
                """,
                (
                    self.tenant_id,
                    uuid.uuid4().hex,
                    clean,
                    key,
                    visibility,
                    PROJECT_PARENT if project_id else None,
                    project_id,
                    created_by,
                ),
            ).fetchone()
        if row is None:
            raise CollectionNameTaken(_NAME_TAKEN)
        return self._map_collection(row)

    def move_collection(self, collection_id: str, project_id: str | None) -> Collection:
        """Put a collection inside a workspace, or back directly under the organization (``project_id=None``).

        This changes who can read it: the workspace's roles start (or stop) applying to it. The caller re-parents the
        WorkOS resource in the same step (the route does), so the two never disagree for long."""
        if collection_id == DEFAULT_COLLECTION:
            raise ValueError("The General collection stays where it is.")
        if self._is_watch_collection(collection_id):
            raise ValueError("The workspace's watch collection stays in its workspace.")
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            if project_id is not None:
                self._share_lock_project(cursor, project_id)
            row = cursor.execute(
                f"""
                UPDATE tenant_collections SET parent_type = %s, parent_id = %s
                WHERE tenant_id = %s AND id = %s RETURNING {self._COLLECTION_COLUMNS}
                """,
                (PROJECT_PARENT if project_id else None, project_id, self.tenant_id, collection_id),
            ).fetchone()
        if row is None:
            raise CollectionNotFound(collection_id)
        return self._map_collection(row)

    # ── projects (workspaces) ────────────────────────────────────────────────

    def _share_lock_project(self, cursor: psycopg.Cursor[Any], project_id: str) -> None:
        held = cursor.execute(
            "SELECT 1 AS ok FROM tenant_projects WHERE tenant_id = %s AND id = %s FOR SHARE",
            (self.tenant_id, project_id),
        ).fetchone()
        if held is None:
            raise ProjectNotFound(project_id)

    @staticmethod
    def _map_project(row: dict[str, Any], collections: int = 0) -> Project:
        return Project(
            project_id=row["id"],
            name=row["name"],
            description=row.get("description") or "",
            created_by=row.get("created_by"),
            created_at=row.get("created_at"),
            collection_count=collections,
            watch_collection_id=row.get("watch_collection_id"),
        )

    def list_projects(self) -> list[Project]:
        rows = self._read(
            """
            SELECT p.id, p.name, p.description, p.created_by, p.created_at, p.watch_collection_id,
                   count(k.id) AS collections
            FROM tenant_projects p
            LEFT JOIN tenant_collections k
              ON k.tenant_id = p.tenant_id AND k.parent_type = 'project' AND k.parent_id = p.id
            WHERE p.tenant_id = %s
            GROUP BY p.tenant_id, p.id
            ORDER BY lower(p.name), p.id
            """,
            (self.tenant_id,),
        ).fetchall()
        return [self._map_project(row, int(row["collections"])) for row in rows]

    def get_project(self, project_id: str) -> Project:
        row = self._read(
            "SELECT id, name, description, created_by, created_at, watch_collection_id FROM tenant_projects "
            "WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, project_id),
        ).fetchone()
        if row is None:
            raise ProjectNotFound(project_id)
        return self._map_project(row)

    def create_project(self, name: str, *, created_by: str, description: str = "") -> Project:
        clean = " ".join(name.split())
        if not clean or len(clean) > MAX_COLLECTION_NAME:
            raise ValueError(f"A workspace name is 1 to {MAX_COLLECTION_NAME} characters.")
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            row = cursor.execute(
                """
                INSERT INTO tenant_projects (tenant_id, id, name, name_key, description, created_by)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, name_key) DO NOTHING
                RETURNING id, name, description, created_by, created_at, watch_collection_id
                """,
                (
                    self.tenant_id,
                    uuid.uuid4().hex,
                    clean,
                    collection_name_key(clean),
                    description.strip()[:500],
                    created_by,
                ),
            ).fetchone()
        if row is None:
            raise ProjectNameTaken(_NAME_TAKEN)
        return self._map_project(row)

    def rename_project(
        self, project_id: str, name: str | None = None, description: str | None = None
    ) -> Project:
        sets, params = [], []
        if name is not None:
            clean = " ".join(name.split())
            if not clean or len(clean) > MAX_COLLECTION_NAME:
                raise ValueError(f"A workspace name is 1 to {MAX_COLLECTION_NAME} characters.")
            sets += ["name = %s", "name_key = %s"]
            params += [clean, collection_name_key(clean)]
        if description is not None:
            sets.append("description = %s")
            params.append(description.strip()[:500])
        if not sets:
            return self.get_project(project_id)
        self._writable()
        try:
            with self.connection.transaction(), self.connection.cursor() as cursor:
                row = cursor.execute(
                    f"UPDATE tenant_projects SET {', '.join(sets)} WHERE tenant_id = %s AND id = %s "
                    "RETURNING id, name, description, created_by, created_at, watch_collection_id",
                    (*params, self.tenant_id, project_id),
                ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise ProjectNameTaken(_NAME_TAKEN) from None
        if row is None:
            raise ProjectNotFound(project_id)
        return self._map_project(row)

    def set_watch_collection(self, project_id: str, collection_id: str) -> Project:
        """Name the collection the workspace's watch folder indexes into (it must be a collection of that workspace)."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            inside = cursor.execute(
                "SELECT 1 AS ok FROM tenant_collections WHERE tenant_id = %s AND id = %s "
                "AND parent_type = 'project' AND parent_id = %s",
                (self.tenant_id, collection_id, project_id),
            ).fetchone()
            if inside is None:
                raise CollectionNotFound(collection_id)
            row = cursor.execute(
                "UPDATE tenant_projects SET watch_collection_id = %s WHERE tenant_id = %s AND id = %s "
                "RETURNING id, name, description, created_by, created_at, watch_collection_id",
                (collection_id, self.tenant_id, project_id),
            ).fetchone()
        if row is None:
            raise ProjectNotFound(project_id)
        return self._map_project(row)

    def delete_project(self, project_id: str) -> None:
        """Only an empty workspace can go: its collections are moved out (or deleted) first. Its watch collection goes
        with it when it holds no document; one that does still blocks, like any other collection."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            row = cursor.execute(
                "SELECT id, watch_collection_id FROM tenant_projects WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (self.tenant_id, project_id),
            ).fetchone()
            if row is None:
                raise ProjectNotFound(project_id)
            watch = row["watch_collection_id"]
            held = cursor.execute(
                "SELECT count(*) AS n FROM tenant_collections "
                "WHERE tenant_id = %s AND parent_type = 'project' AND parent_id = %s AND id IS DISTINCT FROM %s",
                (self.tenant_id, project_id, watch),
            ).fetchone()
            if held is not None and int(held["n"]) > 0:
                raise ProjectNotEmpty(
                    f"It still holds {int(held['n'])} collection(s); move or delete them first."
                )
            if watch is not None:
                documents = cursor.execute(
                    "SELECT count(*) AS n FROM tenant_documents WHERE tenant_id = %s AND collection_id = %s",
                    (self.tenant_id, watch),
                ).fetchone()
                if documents is not None and int(documents["n"]) > 0:
                    raise ProjectNotEmpty(
                        f"Its watch collection still holds {int(documents['n'])} document(s); move or purge them first."
                    )
                cursor.execute(
                    "DELETE FROM tenant_collections WHERE tenant_id = %s AND id = %s",
                    (self.tenant_id, watch),
                )
            cursor.execute(
                "DELETE FROM tenant_projects WHERE tenant_id = %s AND id = %s",
                (self.tenant_id, project_id),
            )

    def _is_watch_collection(self, collection_id: str) -> bool:
        rows = self._read(
            "SELECT 1 AS ok FROM tenant_projects WHERE tenant_id = %s AND watch_collection_id = %s",
            (self.tenant_id, collection_id),
        ).fetchall()
        return bool(rows)

    def rename_collection(self, collection_id: str, name: str) -> Collection:
        clean = " ".join(name.split())
        if collection_id == DEFAULT_COLLECTION:
            raise ValueError("The General collection cannot be renamed.")
        if not clean or len(clean) > MAX_COLLECTION_NAME:
            raise ValueError(f"A collection name is 1 to {MAX_COLLECTION_NAME} characters.")
        key = collection_name_key(clean)
        if key == collection_name_key("General"):
            raise CollectionNameTaken(_NAME_TAKEN)
        if self._is_watch_collection(collection_id):
            raise ValueError("The workspace's watch collection cannot be renamed.")
        self._writable()
        try:
            with self.connection.transaction(), self.connection.cursor() as cursor:
                row = cursor.execute(
                    f"""
                    UPDATE tenant_collections SET name = %s, name_key = %s
                    WHERE tenant_id = %s AND id = %s RETURNING {self._COLLECTION_COLUMNS}
                    """,
                    (clean, key, self.tenant_id, collection_id),
                ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise CollectionNameTaken(_NAME_TAKEN) from None
        if row is None:
            raise CollectionNotFound(collection_id)
        return self._map_collection(row)

    def set_collection_visibility(self, collection_id: str, visibility: str) -> Collection:
        if collection_id == DEFAULT_COLLECTION:
            raise ValueError("The General collection is always open to the organization.")
        if visibility not in (OPEN, RESTRICTED):
            raise ValueError("visibility must be 'org' or 'restricted'")
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            row = cursor.execute(
                f"""
                UPDATE tenant_collections SET visibility = %s
                WHERE tenant_id = %s AND id = %s RETURNING {self._COLLECTION_COLUMNS}
                """,
                (visibility, self.tenant_id, collection_id),
            ).fetchone()
        if row is None:
            raise CollectionNotFound(collection_id)
        return self._map_collection(row)

    def delete_collection(self, collection_id: str) -> None:
        """Only an empty collection can go: its documents (deleted ones too, their history is kept) are moved or purged
        first, so nothing is ever left pointing at a collection that is gone."""
        if collection_id == DEFAULT_COLLECTION:
            raise ValueError("The General collection cannot be deleted.")
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            row = cursor.execute(
                "SELECT id FROM tenant_collections WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (self.tenant_id, collection_id),
            ).fetchone()
            if row is None:
                raise CollectionNotFound(collection_id)
            if self._is_watch_collection(collection_id):
                raise ValueError("The workspace's watch collection cannot be deleted.")
            held = cursor.execute(
                "SELECT count(*) AS n FROM tenant_documents WHERE tenant_id = %s AND collection_id = %s",
                (self.tenant_id, collection_id),
            ).fetchone()
            if held is not None and int(held["n"]) > 0:
                raise CollectionNotEmpty(
                    f"It still holds {int(held['n'])} document(s); move or purge them first."
                )
            cursor.execute(
                "DELETE FROM tenant_collections WHERE tenant_id = %s AND id = %s",
                (self.tenant_id, collection_id),
            )

    def move_document(
        self,
        document_id: str,
        collection_id: str,
        *,
        actor_id: str,
        actor_role: str | None = None,
    ) -> IndexedDocument:
        """Put a document in another collection. This changes who can read it, so it is recorded in the document ledger
        (event ``moved``, with the collection it left and the one it joined). Moving to where it already is changes
        nothing. Reads follow the document's collection *now*, including searches of past corpus states."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            if collection_id != DEFAULT_COLLECTION:
                target = cursor.execute(
                    "SELECT 1 AS ok FROM tenant_collections WHERE tenant_id = %s AND id = %s FOR SHARE",
                    (self.tenant_id, collection_id),
                ).fetchone()
                if target is None:
                    raise CollectionNotFound(collection_id)
            row = self._lock(cursor, document_id)
            if row["deleted_at"] is not None:
                raise KeyError(document_id)
            before = row.get("collection_id") or DEFAULT_COLLECTION
            if before != collection_id:
                cursor.execute(
                    "UPDATE tenant_documents SET collection_id = %s, updated_at = now() "
                    "WHERE tenant_id = %s AND id = %s",
                    (collection_id, self.tenant_id, document_id),
                )
                self._event(
                    cursor, self._next_seq(cursor), document_id, None, "moved", actor_id, actor_role,
                    row["filename"], row["content_sha256"], {"from": before, "to": collection_id},
                )  # fmt: skip
        return self.get_document(document_id)

    def list_versions(self, document_id: str) -> list[DocumentVersion]:
        rows = self._read(
            f"""
            SELECT {_VERSION_COLUMNS} FROM tenant_document_versions
            WHERE tenant_id = %s AND document_id = %s ORDER BY version DESC
            """,
            (self.tenant_id, document_id),
        ).fetchall()
        return [_map_version(row) for row in rows]

    def get_version(self, document_id: str, version: int) -> DocumentVersion:
        row = self._read(
            f"""
            SELECT {_VERSION_COLUMNS} FROM tenant_document_versions
            WHERE tenant_id = %s AND document_id = %s AND version = %s
            """,
            (self.tenant_id, document_id, version),
        ).fetchone()
        if row is None:
            raise KeyError((document_id, version))
        return _map_version(row)

    def list_events(self, document_id: str) -> list[DocumentEvent]:
        rows = self._read(
            """
            SELECT seq, document_id, version, event, actor_id, actor_role, filename, content_sha256, detail,
                   created_at
            FROM tenant_document_events WHERE tenant_id = %s AND document_id = %s ORDER BY seq
            """,
            (self.tenant_id, document_id),
        ).fetchall()
        return [
            DocumentEvent(
                seq=int(r["seq"]), document_id=r["document_id"], version=r["version"], event=r["event"],
                actor_id=r["actor_id"], actor_role=r["actor_role"], filename=r["filename"],
                content_sha256=r["content_sha256"], detail=dict(r["detail"] or {}), created_at=r["created_at"],
            )
            for r in rows
        ]  # fmt: skip

    def corpus_seq(self) -> int:
        """The organization's latest change number: a search now sees exactly the corpus as of this number."""
        row = self._read(
            "SELECT coalesce(max(seq), 0) AS seq FROM tenant_document_events WHERE tenant_id = %s",
            (self.tenant_id,),
        ).fetchone()
        return int(row["seq"]) if row else 0

    def diff_versions(self, document_id: str, from_version: int, to_version: int) -> VersionDiff:
        """What text a version removed and added compared with another (chunks compared by content hash)."""

        def chunks(version: int) -> list[DiffChunk]:
            self.get_version(document_id, version)  # KeyError when it does not exist
            rows = self._read(
                """
                SELECT chunk_sha256, chunk_index, page_number, text FROM tenant_rag_chunks
                WHERE tenant_id = %s AND document_id = %s AND version = %s ORDER BY chunk_index
                """,
                (self.tenant_id, document_id, version),
            ).fetchall()
            return [
                DiffChunk(r["chunk_sha256"], int(r["chunk_index"]), r["page_number"], r["text"])
                for r in rows
            ]

        old, new = chunks(from_version), chunks(to_version)
        old_hashes, new_hashes = (
            Counter(c.chunk_sha256 for c in old),
            Counter(c.chunk_sha256 for c in new),
        )
        kept = old_hashes & new_hashes
        removed_budget, added_budget = old_hashes - kept, new_hashes - kept

        def take(items: list[DiffChunk], budget: Counter[str]) -> list[DiffChunk]:
            out = []
            for item in items:
                if budget[item.chunk_sha256] > 0:
                    budget[item.chunk_sha256] -= 1
                    out.append(item)
            return out

        return VersionDiff(
            document_id=document_id,
            from_version=from_version,
            to_version=to_version,
            removed=take(old, removed_budget),
            added=take(new, added_budget),
            unchanged=sum(kept.values()),
        )

    # ── writing ──────────────────────────────────────────────────────────────

    def _prepare_chunk_vectors(
        self, existing: IndexedDocument | None, chunks: Sequence[Chunk]
    ) -> tuple[str, list[str], list[Any], int, int]:
        model = embedding_model_id(self.embedder)
        hashes = [chunk_sha256(chunk.text) for chunk in chunks]
        reusable = (
            self._reusable_vectors(existing.document_id, model, hashes)
            if existing is not None
            else {}
        )
        missing = [chunk.text for chunk, h in zip(chunks, hashes, strict=True) if h not in reusable]
        fresh = self.embedder.embed_documents(missing) if missing else []
        if len(fresh) != len(missing):
            raise ValueError("embedder returned a different number of embeddings than chunks")
        fresh_iter = iter(fresh)
        vectors: list[Any] = []
        for h in hashes:
            vector = reusable[h] if h in reusable else next(fresh_iter)
            if len(vector) != self.embedder.dimension:
                raise ValueError(
                    f"expected embedding dimension {self.embedder.dimension}, got {len(vector)}"
                )
            vectors.append(vector)
        return model, hashes, vectors, len(chunks) - len(missing), len(missing)

    def _lock_and_load_document_row(
        self,
        cursor: psycopg.Cursor[Any],
        *,
        key: str,
        filename: str,
        content_sha256: str,
        size_bytes: int,
        chunk_count: int,
        created_by: str,
        collection_id: str | None,
    ) -> dict[str, Any]:
        if collection_id is not None and collection_id != DEFAULT_COLLECTION:
            # Shared lock: deleting the collection waits for this upload, and an upload waits for a delete.
            held = cursor.execute(
                "SELECT 1 AS ok FROM tenant_collections WHERE tenant_id = %s AND id = %s FOR SHARE",
                (self.tenant_id, collection_id),
            ).fetchone()
            if held is None:
                raise CollectionNotFound(collection_id)
        cursor.execute(
            """
            INSERT INTO tenant_documents (
                tenant_id, id, filename, filename_key, content_sha256, size_bytes, chunk_count, created_by,
                latest_version, published_version, collection_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, NULL, %s)
            ON CONFLICT (tenant_id, filename_key) DO NOTHING
            """,
            (self.tenant_id, document_id_for(self.tenant_id, key), filename, key, content_sha256,
             size_bytes, chunk_count, created_by, collection_id or DEFAULT_COLLECTION),
        )  # fmt: skip
        doc = cursor.execute(
            f"""
            SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents
            WHERE tenant_id = %s AND filename_key = %s FOR UPDATE
            """,
            (self.tenant_id, key),
        ).fetchone()
        assert doc is not None
        return doc

    def _persist_document_version(
        self,
        cursor: psycopg.Cursor[Any],
        document: IndexedDocument,
        doc: dict[str, Any],
        options: dict[str, Any],
        *,
        chunks: Sequence[Chunk],
        hashes: list[str],
        vectors: list[Any],
        model: str,
        reused: int,
        embedded: int,
    ) -> tuple[int, Change]:
        filename: str = options["filename"]
        content_sha256: str = options["content_sha256"]
        size_bytes: int = options["size_bytes"]
        created_by: str = options["created_by"]
        uploaded_by_role: str | None = options.get("uploaded_by_role")
        page_count: int | None = options.get("page_count")
        file_type: str | None = options.get("file_type")
        blob_key: str | None = options.get("blob_key")
        job_id: str | None = options.get("job_id")
        correlation_id: str | None = options.get("correlation_id")
        splitting: Splitting | None = options.get("splitting")
        version = int(doc["latest_version"]) + 1
        if version == 1:
            change = Change.CREATED
        elif document.deleted_at is not None:
            change = Change.RESTORED
        else:
            change = Change.UPDATED
        seq = self._next_seq(cursor)
        cursor.execute(
            """
            INSERT INTO tenant_document_versions (
                tenant_id, document_id, version, state, filename, content_sha256, size_bytes, page_count,
                file_type, chunk_count, chunks_reused, chunks_embedded, embedding_model, blob_key,
                uploaded_by, uploaded_by_role, job_id, correlation_id, created_seq, chunk_size, chunk_overlap
            ) VALUES (%s, %s, %s, 'draft', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (self.tenant_id, document.document_id, version, filename, content_sha256, size_bytes,
             page_count, file_type, len(chunks), reused, embedded, model, blob_key, created_by,
             uploaded_by_role, job_id, correlation_id, seq,
             splitting.chunk_size if splitting else None, splitting.chunk_overlap if splitting else None),
        )  # fmt: skip
        cursor.executemany(
            """
            INSERT INTO tenant_rag_chunks (
                tenant_id, document_id, id, text, source, chunk_index, start_char, end_char, strategy,
                metadata, embedding, version, page_number, chunk_sha256, embedding_model
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (self.tenant_id, document.document_id,
                 _versioned_chunk_id(document.document_id, version, chunk.id), chunk.text, chunk.source,
                 chunk.index, chunk.start_char, chunk.end_char, chunk.strategy.value, Jsonb(chunk.metadata),
                 Vector(vector), version, page_number(chunk.metadata), h, model)
                for chunk, vector, h in zip(chunks, vectors, hashes, strict=True)
            ],
        )  # fmt: skip
        cursor.execute(
            """
            UPDATE tenant_documents SET
                filename = %s, content_sha256 = %s, size_bytes = %s, chunk_count = %s, page_count = %s,
                file_type = %s, uploaded_by_role = %s, updated_by = %s, blob_key = %s, latest_version = %s,
                updated_at = now()
            WHERE tenant_id = %s AND id = %s
            """,
            (filename, content_sha256, size_bytes, len(chunks), page_count, file_type, uploaded_by_role,
             created_by, blob_key, version, self.tenant_id, document.document_id),
        )  # fmt: skip
        detail: dict[str, Any] = {
            "change": change.value,
            "chunks_reused": reused,
            "chunks_embedded": embedded,
        }
        if splitting:
            detail["chunk_size"] = splitting.chunk_size
            detail["chunk_overlap"] = splitting.chunk_overlap
        if job_id:
            detail["job_id"] = job_id
        if correlation_id:
            detail["correlation_id"] = correlation_id
        self._event(
            cursor, seq, document.document_id, version, "uploaded", created_by, uploaded_by_role,
            filename, content_sha256, detail,
        )  # fmt: skip
        if options.get("publish", True):
            self._publish(cursor, document.document_id, version, created_by, uploaded_by_role)
        return version, change

    def index_document(self, **options: Any) -> IndexedDocument:
        """Make ``chunks`` the next version of the document named ``filename`` (publishing it unless told not to).

        ``splitting`` is how ``chunks`` were cut; it is kept on the version, and bytes already indexed under a *different*
        splitting are a new version rather than "unchanged" (``_unchanged``, where ``assumed_splitting`` is explained).

        Content identical to the latest version, split the same way, changes nothing (``change=UNCHANGED``). Chunks whose text the
        document already had, embedded by the same model, keep their vectors; only new text is embedded.
        Safe to repeat: a retry after a crash finds the version already written and changes nothing.

        ``collection_id`` is where a *new* document goes (the default collection when omitted). A document that
        exists already keeps its collection: naming a different one raises ``CollectionMismatch``, so a new version
        can never be slipped into another collection (that is a move, which is its own, recorded step).
        """
        unexpected = set(options) - _INDEX_DOCUMENT_OPTIONS
        if unexpected:
            names = ", ".join(sorted(unexpected))
            raise TypeError(f"index_document() got unexpected keyword argument(s): {names}")
        filename: str = options["filename"]
        content_sha256: str = options["content_sha256"]
        size_bytes: int = options["size_bytes"]
        created_by: str = options["created_by"]
        chunks: Sequence[Chunk] = options["chunks"]
        collection_id: str | None = options.get("collection_id")
        splitting: Splitting | None = options.get("splitting")
        assumed_splitting: Splitting | None = options.get("assumed_splitting")
        if not chunks:
            raise ValueError("at least one chunk is required")
        if collection_id is not None:
            self.get_collection(collection_id)  # CollectionNotFound before anything is embedded
        key = filename_key(filename)
        existing = self.find_by_filename(filename)
        if existing is not None:
            if collection_id is not None and existing.collection_id != collection_id:
                raise CollectionMismatch(
                    "A document with this name is already in another collection; move it first."
                )
            unchanged = self._unchanged(existing, content_sha256, splitting, assumed_splitting)
            if unchanged is not None:
                return unchanged

        model, hashes, vectors, reused, embedded = self._prepare_chunk_vectors(existing, chunks)
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            doc = self._lock_and_load_document_row(
                cursor,
                key=key,
                filename=filename,
                content_sha256=content_sha256,
                size_bytes=size_bytes,
                chunk_count=len(chunks),
                created_by=created_by,
                collection_id=collection_id,
            )
            document = self._map_document(doc)
            if collection_id is not None and document.collection_id != collection_id:
                # Under the lock, so a concurrent move cannot slip between the first check and the write.
                raise CollectionMismatch(
                    "A document with this name is already in another collection; move it first."
                )
            # Re-checked under the lock: a concurrent upload of the same content may have won the race.
            unchanged = self._unchanged(document, content_sha256, splitting, assumed_splitting)
            if unchanged is not None:
                return unchanged
            version, change = self._persist_document_version(
                cursor,
                document,
                doc,
                options,
                chunks=chunks,
                hashes=hashes,
                vectors=vectors,
                model=model,
                reused=reused,
                embedded=embedded,
            )
        result = self.get_document(document.document_id)
        return _replace_document(
            result,
            change=change,
            version=version,
            chunks_reused=reused,
            chunks_embedded=embedded,
        )

    def publish_version(
        self, document_id: str, version: int, *, actor_id: str, actor_role: str | None
    ) -> IndexedDocument:
        """Make a draft the version that searches see. Publishing the version already published is a no-op."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            self._lock(cursor, document_id)
            current = self._version_state(cursor, document_id, version)
            if current == "draft":
                self._publish(cursor, document_id, version, actor_id, actor_role)
            elif current != "published":
                raise VersionStateError(
                    f"version {version} is {current}; only a draft can be published"
                )
        return self.get_document(document_id)

    def rollback_to(
        self, document_id: str, version: int, *, actor_id: str, actor_role: str | None
    ) -> IndexedDocument:
        """Publish the content of an earlier version again, as a new version (history is appended, not edited)."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            doc = self._lock(cursor, document_id)
            target = self._version_row(cursor, document_id, version)
            if target["state"] not in ("published", "superseded", "withdrawn"):
                raise VersionStateError(
                    f"version {version} was never published ({target['state']}); publish it instead"
                )
            if doc["published_version"] == version:
                return _replace_document(self._map_document(doc), change=Change.UNCHANGED, version=version)
            new_version = int(doc["latest_version"]) + 1
            seq = self._next_seq(cursor)
            cursor.execute(
                """
                INSERT INTO tenant_document_versions (
                    tenant_id, document_id, version, state, filename, content_sha256, size_bytes, page_count,
                    file_type, chunk_count, chunks_reused, chunks_embedded, embedding_model, blob_key,
                    rolled_back_from, uploaded_by, uploaded_by_role, created_seq, chunk_size, chunk_overlap
                )
                SELECT tenant_id, document_id, %s, 'draft', filename, content_sha256, size_bytes, page_count,
                       file_type, chunk_count, chunk_count, 0, embedding_model, blob_key, version, %s, %s, %s,
                       chunk_size, chunk_overlap
                FROM tenant_document_versions WHERE tenant_id = %s AND document_id = %s AND version = %s
                """,
                (new_version, actor_id, actor_role, seq, self.tenant_id, document_id, version),
            )
            cursor.execute(
                """
                INSERT INTO tenant_rag_chunks (
                    tenant_id, document_id, id, text, source, chunk_index, start_char, end_char, strategy,
                    metadata, embedding, version, page_number, chunk_sha256, embedding_model
                )
                SELECT tenant_id, document_id,
                       substr(encode(sha256(convert_to(id || ':rollback-v' || %s::text, 'UTF8')), 'hex'), 1, 24),
                       text, source, chunk_index, start_char, end_char, strategy, metadata, embedding, %s,
                       page_number, chunk_sha256, embedding_model
                FROM tenant_rag_chunks WHERE tenant_id = %s AND document_id = %s AND version = %s
                """,
                (new_version, new_version, self.tenant_id, document_id, version),
            )
            cursor.execute(
                """
                UPDATE tenant_documents d SET
                    filename = v.filename, content_sha256 = v.content_sha256, size_bytes = v.size_bytes,
                    chunk_count = v.chunk_count, page_count = v.page_count, file_type = v.file_type,
                    blob_key = v.blob_key, latest_version = %s, updated_by = %s, uploaded_by_role = %s,
                    updated_at = now()
                FROM tenant_document_versions v
                WHERE d.tenant_id = %s AND d.id = %s
                  AND v.tenant_id = d.tenant_id AND v.document_id = d.id AND v.version = %s
                """,
                (new_version, actor_id, actor_role, self.tenant_id, document_id, version),
            )
            self._event(
                cursor, seq, document_id, new_version, "rolled_back", actor_id, actor_role, target["filename"],
                target["content_sha256"], {"rolled_back_to": version},
            )  # fmt: skip
            self._publish(cursor, document_id, new_version, actor_id, actor_role)
        return _replace_document(self.get_document(document_id), change=Change.UPDATED, version=new_version)

    def discard_draft(
        self, document_id: str, version: int, *, actor_id: str, actor_role: str | None
    ) -> None:
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            self._lock(cursor, document_id)
            row = self._version_row(cursor, document_id, version)
            if row["state"] != "draft":
                raise VersionStateError(
                    f"version {version} is {row['state']}; only a draft can be discarded"
                )
            seq = self._next_seq(cursor)
            cursor.execute(
                """
                UPDATE tenant_document_versions SET state = 'discarded', retired_seq = %s
                WHERE tenant_id = %s AND document_id = %s AND version = %s
                """,
                (seq, self.tenant_id, document_id, version),
            )
            # Never live, so nothing in history refers to these rows.
            cursor.execute(
                "DELETE FROM tenant_rag_chunks WHERE tenant_id = %s AND document_id = %s AND version = %s",
                (self.tenant_id, document_id, version),
            )
            self._event(
                cursor, seq, document_id, version, "discarded", actor_id, actor_role, row["filename"],
                row["content_sha256"], {},
            )  # fmt: skip

    def delete_document(
        self, document_id: str, *, actor_id: str = "unknown", actor_role: str | None = None
    ) -> bool:
        """Take the document out of search and listings, keeping its history (``purge_document`` erases it)."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            doc = cursor.execute(
                f"""
                SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents
                WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL FOR UPDATE
                """,
                (self.tenant_id, document_id),
            ).fetchone()
            if doc is None:
                return False
            seq = self._next_seq(cursor)
            cursor.execute(
                """
                UPDATE tenant_rag_chunks SET valid_to_seq = %s
                WHERE tenant_id = %s AND document_id = %s AND valid_from_seq IS NOT NULL AND valid_to_seq IS NULL
                """,
                (seq, self.tenant_id, document_id),
            )
            cursor.execute(
                """
                UPDATE tenant_document_versions SET state = 'withdrawn', retired_seq = %s
                WHERE tenant_id = %s AND document_id = %s AND state = 'published'
                """,
                (seq, self.tenant_id, document_id),
            )
            cursor.execute(
                """
                DELETE FROM tenant_rag_chunks c USING tenant_document_versions v
                WHERE c.tenant_id = %s AND c.document_id = %s AND v.tenant_id = c.tenant_id
                  AND v.document_id = c.document_id AND v.version = c.version AND v.state = 'draft'
                """,
                (self.tenant_id, document_id),
            )
            cursor.execute(
                """
                UPDATE tenant_document_versions SET state = 'discarded', retired_seq = %s
                WHERE tenant_id = %s AND document_id = %s AND state = 'draft'
                """,
                (seq, self.tenant_id, document_id),
            )
            cursor.execute(
                """
                UPDATE tenant_documents SET deleted_at = now(), deleted_by = %s, published_version = NULL,
                    updated_at = now()
                WHERE tenant_id = %s AND id = %s
                """,
                (actor_id, self.tenant_id, document_id),
            )
            self._event(
                cursor, seq, document_id, doc["published_version"], "deleted", actor_id, actor_role,
                doc["filename"], doc["content_sha256"], {},
            )  # fmt: skip
        return True

    def purge_document(self, document_id: str) -> list[str]:
        """Erase a document and all its history. Returns the stored originals no other version still refers to,
        for the caller to delete from the blob store after this commits."""
        self._writable()
        with self.connection.transaction(), self.connection.cursor() as cursor:
            if (
                cursor.execute(
                    "SELECT 1 FROM tenant_documents WHERE tenant_id = %s AND id = %s FOR UPDATE",
                    (self.tenant_id, document_id),
                ).fetchone()
                is None
            ):
                raise KeyError(document_id)
            keys = {
                r["blob_key"]
                for r in cursor.execute(
                    """
                    SELECT DISTINCT blob_key FROM tenant_document_versions
                    WHERE tenant_id = %s AND document_id = %s AND blob_key IS NOT NULL
                    """,
                    (self.tenant_id, document_id),
                ).fetchall()
            }
            cursor.execute(
                "DELETE FROM tenant_document_events WHERE tenant_id = %s AND document_id = %s",
                (self.tenant_id, document_id),
            )
            cursor.execute(  # versions and chunks go with it (ON DELETE CASCADE)
                "DELETE FROM tenant_documents WHERE tenant_id = %s AND id = %s",
                (self.tenant_id, document_id),
            )
            if not keys:
                return []
            still_used = {
                r["blob_key"]
                for r in cursor.execute(
                    """
                    SELECT DISTINCT blob_key FROM tenant_document_versions
                    WHERE tenant_id = %s AND blob_key = ANY(%s)
                    """,
                    (self.tenant_id, sorted(keys)),
                ).fetchall()
            }
        return sorted(keys - still_used)

    # ── internals ────────────────────────────────────────────────────────────

    def _unchanged(
        self,
        document: IndexedDocument,
        content_sha256: str,
        splitting: Splitting | None = None,
        assumed: Splitting | None = None,
    ) -> IndexedDocument | None:
        """The latest version already holds these bytes, split this way (and is not deleted or discarded): nothing to do.

        A person may choose how a file is split. The same bytes split differently are different passages, so asking for another
        splitting is a request to re-split, answered with a new version (same content, new passages) and not with "already
        indexed". Without a ``splitting`` only the bytes count, as before.

        A version written before the splitting was recorded has none stored; it was split with the server's default of the time,
        which the caller passes as ``assumed``. So uploading an old file again with the default changes nothing, and uploading it
        with another splitting re-splits it. With neither, an old version matches any splitting (nothing is known to differ).
        """
        if document.deleted_at is not None:
            return None
        latest = self.latest_version(document.document_id)
        if latest is None or latest.state in ("discarded", "withdrawn"):
            return None
        if latest.content_sha256 != content_sha256:
            return None
        if splitting is not None:
            held = (
                Splitting(latest.chunk_size, latest.chunk_overlap)
                if latest.chunk_size is not None and latest.chunk_overlap is not None
                else assumed
            )
            if held is not None and held != splitting:
                return None
        return _replace_document(document, change=Change.UNCHANGED, version=latest.version)

    def _reusable_vectors(self, document_id: str, model: str, hashes: list[str]) -> dict[str, Any]:
        rows = self._read(
            """
            SELECT DISTINCT ON (chunk_sha256) chunk_sha256, embedding FROM tenant_rag_chunks
            WHERE tenant_id = %s AND document_id = %s AND embedding_model = %s AND chunk_sha256 = ANY(%s)
            ORDER BY chunk_sha256, version DESC
            """,
            (self.tenant_id, document_id, model, sorted(set(hashes))),
        ).fetchall()
        # pgvector 0.5 hands back a ``Vector`` (no ``len``, and ``Vector(Vector)`` is refused); older versions gave a
        # list or array. A plain list works with both, and is what ``index_document`` checks and re-wraps.
        return {
            row["chunk_sha256"]: row["embedding"].to_list()
            if hasattr(row["embedding"], "to_list")
            else row["embedding"]
            for row in rows
        }

    def _lock(self, cursor: psycopg.Cursor[Any], document_id: str) -> dict[str, Any]:
        row = cursor.execute(
            f"""
            SELECT {_DOCUMENT_COLUMNS} FROM tenant_documents
            WHERE tenant_id = %s AND id = %s FOR UPDATE
            """,
            (self.tenant_id, document_id),
        ).fetchone()
        if row is None:
            raise KeyError(document_id)
        return dict(row)

    def _version_row(
        self, cursor: psycopg.Cursor[Any], document_id: str, version: int
    ) -> dict[str, Any]:
        row = cursor.execute(
            f"""
            SELECT {_VERSION_COLUMNS} FROM tenant_document_versions
            WHERE tenant_id = %s AND document_id = %s AND version = %s
            """,
            (self.tenant_id, document_id, version),
        ).fetchone()
        if row is None:
            raise KeyError((document_id, version))
        return dict(row)

    def _version_state(self, cursor: psycopg.Cursor[Any], document_id: str, version: int) -> str:
        return str(self._version_row(cursor, document_id, version)["state"])

    def _publish(
        self,
        cursor: psycopg.Cursor[Any],
        document_id: str,
        version: int,
        actor_id: str,
        actor_role: str | None,
    ) -> int:
        """Inside a transaction holding the document row: retire the published version, make ``version`` live."""
        doc = cursor.execute(
            "SELECT published_version, filename, content_sha256 FROM tenant_documents "
            "WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, document_id),
        ).fetchone()
        assert doc is not None
        seq = self._next_seq(cursor)
        previous = doc["published_version"]
        if previous is not None:
            cursor.execute(
                """
                UPDATE tenant_rag_chunks SET valid_to_seq = %s
                WHERE tenant_id = %s AND document_id = %s AND version = %s AND valid_to_seq IS NULL
                """,
                (seq, self.tenant_id, document_id, previous),
            )
            cursor.execute(
                """
                UPDATE tenant_document_versions SET state = 'superseded', retired_seq = %s
                WHERE tenant_id = %s AND document_id = %s AND version = %s
                """,
                (seq, self.tenant_id, document_id, previous),
            )
        cursor.execute(
            """
            UPDATE tenant_rag_chunks SET valid_from_seq = %s
            WHERE tenant_id = %s AND document_id = %s AND version = %s
            """,
            (seq, self.tenant_id, document_id, version),
        )
        published = cursor.execute(
            """
            UPDATE tenant_document_versions SET state = 'published', published_seq = %s, published_at = now(),
                published_by = %s, published_by_role = %s
            WHERE tenant_id = %s AND document_id = %s AND version = %s
            RETURNING filename, content_sha256
            """,
            (seq, actor_id, actor_role, self.tenant_id, document_id, version),
        ).fetchone()
        assert published is not None
        cursor.execute(
            """
            UPDATE tenant_documents SET published_version = %s, deleted_at = NULL, deleted_by = NULL,
                updated_at = now()
            WHERE tenant_id = %s AND id = %s
            """,
            (version, self.tenant_id, document_id),
        )
        self._event(
            cursor, seq, document_id, version, "published", actor_id, actor_role, published["filename"],
            published["content_sha256"], {"replaced_version": previous} if previous is not None else {},
        )  # fmt: skip
        return seq

    @staticmethod
    def _next_seq(cursor: psycopg.Cursor[Any]) -> int:
        row = cursor.execute("SELECT nextval('rag_corpus_seq') AS seq").fetchone()
        assert row is not None
        return int(row["seq"])

    def _event(
        self,
        cursor: psycopg.Cursor[Any],
        seq: int,
        document_id: str,
        version: int | None,
        event: str,
        actor_id: str,
        actor_role: str | None,
        filename: str,
        content_sha256: str | None,
        detail: dict[str, Any],
    ) -> None:
        cursor.execute(
            """
            INSERT INTO tenant_document_events (
                seq, tenant_id, document_id, version, event, actor_id, actor_role, filename, content_sha256, detail
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (seq, self.tenant_id, document_id, version, event, actor_id, actor_role, filename,
             content_sha256, Jsonb(detail)),
        )  # fmt: skip

    def _visibility(self) -> tuple[str, list[Any]]:
        """The SQL condition (on alias ``c``) choosing which chunks a search sees, and its parameters."""
        if self._as_of_seq is not None:
            return (
                "c.valid_from_seq <= %s AND (c.valid_to_seq IS NULL OR c.valid_to_seq > %s)",
                [self._as_of_seq, self._as_of_seq],
            )
        live = "c.valid_from_seq IS NOT NULL AND c.valid_to_seq IS NULL"
        if self._preview is not None:
            document_id, version = self._preview
            return (
                f"(({live} AND c.document_id <> %s) OR (c.document_id = %s AND c.version = %s))",
                [document_id, document_id, version],
            )
        return live, []

    def _search_where(
        self, query: str, limit: int, source: str | None
    ) -> tuple[list[str], list[Any]]:
        if not query.strip():
            raise ValueError("query must not be empty")
        if not is_real_int(limit) or limit < 1:
            raise ValueError("limit must be at least 1")
        visible, visible_params = self._visibility()
        conditions = ["c.tenant_id = %s", visible]
        params: list[Any] = [self.tenant_id, *visible_params]
        if source is not None:
            conditions.append("c.source = %s")
            params.append(source)
        scope = self._chunk_scope()
        if scope is not None:
            conditions.append(scope[0])
            params.extend(scope[1])
        return conditions, params

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        source: str | None = None,
    ) -> list[SearchResult]:
        conditions, where_params = self._search_where(query, limit, source)
        embedding = self.embedder.embed_query(query)
        query_vector = Vector(embedding)
        params: list[Any] = [query_vector, *where_params, query_vector, limit]
        rows = self._read(
            f"""
            SELECT {_CHUNK_COLUMNS},
                   1 - (c.embedding <=> %s) AS similarity
            FROM tenant_rag_chunks c {_VERSION_JOIN}
            WHERE """
            + _SQL_AND.join(conditions)
            + " ORDER BY c.embedding <=> %s LIMIT %s",
            tuple(params),
        ).fetchall()
        return [
            SearchResult(
                chunk_id=row["id"],
                text=row["text"],
                source=row["source"],
                chunk_index=row["chunk_index"],
                metadata=_provenance(row),
                similarity=float(row["similarity"]),
            )
            for row in rows
        ]

    def search_full_text(
        self,
        query: str,
        *,
        limit: int = 5,
        source: str | None = None,
    ) -> list[FullTextSearchResult]:
        conditions, where_params = self._search_where(query, limit, source)
        conditions.append("to_tsvector('english', c.text) @@ websearch_to_tsquery('english', %s)")
        params: list[Any] = [query, *where_params, query, limit]
        rows = self._read(
            f"""
            SELECT {_CHUNK_COLUMNS},
                   ts_rank_cd(
                       to_tsvector('english', c.text),
                       websearch_to_tsquery('english', %s)
                   ) AS relevance
            FROM tenant_rag_chunks c {_VERSION_JOIN}
            WHERE """
            + _SQL_AND.join(conditions)
            + " ORDER BY relevance DESC, c.id ASC LIMIT %s",
            tuple(params),
        ).fetchall()
        return [
            FullTextSearchResult(
                chunk_id=row["id"],
                text=row["text"],
                source=row["source"],
                chunk_index=row["chunk_index"],
                metadata=_provenance(row),
                relevance=float(row["relevance"]),
            )
            for row in rows
        ]

    @staticmethod
    def _map_document(row: dict[str, Any]) -> IndexedDocument:
        return IndexedDocument(
            document_id=row["id"],
            filename=row["filename"],
            content_sha256=row["content_sha256"],
            size_bytes=int(row["size_bytes"]),
            chunk_count=int(row["chunk_count"]),
            created_by=row["created_by"],
            created_at=row["created_at"],
            latest_version=int(row.get("latest_version") or 1),
            published_version=row.get("published_version"),
            page_count=row.get("page_count"),
            file_type=row.get("file_type"),
            uploaded_by_role=row.get("uploaded_by_role"),
            updated_by=row.get("updated_by"),
            updated_at=row.get("updated_at"),
            blob_key=row.get("blob_key"),
            deleted_at=row.get("deleted_at"),
            collection_id=row.get("collection_id") or DEFAULT_COLLECTION,
        )

    def _validate_table_dimension(self) -> None:
        row = self.connection.execute(
            """
            SELECT atttypmod AS dimension
            FROM pg_attribute
            WHERE attrelid = 'tenant_rag_chunks'::regclass
              AND attname = 'embedding'
              AND NOT attisdropped
            """
        ).fetchone()
        assert row is not None
        actual = int(row["dimension"])
        if actual != self.embedder.dimension:
            raise ValueError(
                "tenant_rag_chunks embedding dimension mismatch: "
                f"table={actual}, embedder={self.embedder.dimension}"
            )


_CHUNK_COLUMNS = """
    c.id, c.text, c.source, c.chunk_index, c.metadata, c.document_id, c.version, c.page_number, c.chunk_sha256,
    v.filename AS version_filename, v.content_sha256, v.published_at
"""
_VERSION_JOIN = """
    LEFT JOIN tenant_document_versions v
        ON v.tenant_id = c.tenant_id AND v.document_id = c.document_id AND v.version = c.version
"""


def _provenance(row: dict[str, Any]) -> dict[str, Any]:
    """A chunk's metadata plus exactly which document version and page it is (what a citation must name)."""
    published_at = row.get("published_at")
    return {
        **(row.get("metadata") or {}),
        "document_id": row.get("document_id"),
        "version": row.get("version"),
        "page_number": row.get("page_number"),
        "chunk_sha256": row.get("chunk_sha256"),
        "content_sha256": row.get("content_sha256"),
        "published_at": published_at.isoformat()
        if isinstance(published_at, datetime)
        else published_at,
    }


def _map_version(row: dict[str, Any]) -> DocumentVersion:
    return DocumentVersion(
        document_id=row["document_id"],
        version=int(row["version"]),
        state=row["state"],
        filename=row["filename"],
        content_sha256=row["content_sha256"],
        size_bytes=int(row["size_bytes"]),
        page_count=row["page_count"],
        file_type=row["file_type"],
        chunk_count=int(row["chunk_count"]),
        chunks_reused=int(row["chunks_reused"]),
        chunks_embedded=int(row["chunks_embedded"]),
        embedding_model=row["embedding_model"],
        blob_key=row["blob_key"],
        rolled_back_from=row["rolled_back_from"],
        uploaded_by=row["uploaded_by"],
        uploaded_by_role=row["uploaded_by_role"],
        job_id=row["job_id"],
        correlation_id=row["correlation_id"],
        created_seq=int(row["created_seq"]),
        created_at=row["created_at"],
        published_seq=row["published_seq"],
        published_at=row["published_at"],
        published_by=row["published_by"],
        published_by_role=row["published_by_role"],
        retired_seq=row["retired_seq"],
        chunk_size=row.get("chunk_size"),
        chunk_overlap=row.get("chunk_overlap"),
    )


@contextmanager
def postgres_tenant_vector_store(
    embedder: Embedder,
    tenant_id: str,
    conn_string: str | None = None,
) -> Iterator[TenantPgVectorStore]:
    database_uri = conn_string or get_settings().postgres_tracking_uri
    with psycopg.connect(database_uri, row_factory=dict_row) as connection:
        store = TenantPgVectorStore(connection, embedder, tenant_id)
        store.setup()
        yield store
