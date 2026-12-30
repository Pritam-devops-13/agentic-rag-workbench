"""Numbered, forward-only migrations for the tenant document tables (versions, history, change detection).

The tables themselves are created by ``TenantPgVectorStore.setup()``, which every request runs under advisory
lock 714028692. The migrations run inside that same locked transaction, once per process: the first call reads
the ledger (``rag_schema_migrations``), applies what is missing, and commits with the rest of the setup; later
calls skip the check. Two replicas starting together therefore apply each migration exactly once, and a failed
migration rolls back completely.

Rules: append to ``MIGRATIONS`` with the next number, never edit an applied one, and never use
``CREATE INDEX CONCURRENTLY`` here (it cannot run in a transaction, and under a held lock it can wait for ever on
another replica's snapshot).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

from ai_engineer_lab.rag.versioning import filename_key

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[psycopg.Connection[Any]], None]


def _versioning(conn: psycopg.Connection[Any]) -> None:
    conn.execute("CREATE SEQUENCE IF NOT EXISTS rag_corpus_seq")
    conn.execute(
        """
        ALTER TABLE tenant_documents
            ADD COLUMN IF NOT EXISTS filename_key TEXT,
            ADD COLUMN IF NOT EXISTS latest_version INTEGER NOT NULL DEFAULT 1,
            ADD COLUMN IF NOT EXISTS published_version INTEGER,
            ADD COLUMN IF NOT EXISTS page_count INTEGER,
            ADD COLUMN IF NOT EXISTS file_type TEXT,
            ADD COLUMN IF NOT EXISTS uploaded_by_role TEXT,
            ADD COLUMN IF NOT EXISTS updated_by TEXT,
            ADD COLUMN IF NOT EXISTS blob_key TEXT,
            ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS deleted_by TEXT
        """
    )
    # One document per content was the old rule; now a name is the identity and two names may hold the same bytes.
    conn.execute(
        """
        DO $$
        DECLARE c text;
        BEGIN
            FOR c IN
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'tenant_documents'::regclass AND contype = 'u'
                  AND pg_get_constraintdef(oid) = 'UNIQUE (tenant_id, content_sha256)'
            LOOP
                EXECUTE format('ALTER TABLE tenant_documents DROP CONSTRAINT %I', c);
            END LOOP;
        END $$
        """
    )
    # Existing documents: the newest of several with one name keeps the name; the others stay separate documents
    # under "name#id", so nothing is merged or lost. Done in Python to use exactly the key rule uploads use.
    rows = conn.execute(
        """
        SELECT tenant_id, id, filename FROM tenant_documents
        WHERE filename_key IS NULL
        ORDER BY tenant_id, updated_at DESC, id DESC
        """
    ).fetchall()
    taken = {
        (r[0], r[1])
        for r in conn.execute(
            "SELECT tenant_id, filename_key FROM tenant_documents WHERE filename_key IS NOT NULL"
        ).fetchall()
    }
    for tenant_id, document_id, filename in (_values(r, 3) for r in rows):
        key = filename_key(filename) if filename.strip() else f"#{document_id}"
        if (tenant_id, key) in taken:
            key = f"{key}#{document_id}"
        taken.add((tenant_id, key))
        conn.execute(
            "UPDATE tenant_documents SET filename_key = %s WHERE tenant_id = %s AND id = %s",
            (key, tenant_id, document_id),
        )
    conn.execute("ALTER TABLE tenant_documents ALTER COLUMN filename_key SET NOT NULL")
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS tenant_documents_filename_key_idx
        ON tenant_documents (tenant_id, filename_key)
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_document_versions (
            tenant_id TEXT NOT NULL,
            document_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            state TEXT NOT NULL
                CHECK (state IN ('draft', 'published', 'superseded', 'discarded', 'withdrawn')),
            filename TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            size_bytes BIGINT NOT NULL,
            page_count INTEGER,
            file_type TEXT,
            chunk_count INTEGER NOT NULL,
            chunks_reused INTEGER NOT NULL DEFAULT 0,
            chunks_embedded INTEGER NOT NULL DEFAULT 0,
            embedding_model TEXT,
            blob_key TEXT,
            rolled_back_from INTEGER,
            uploaded_by TEXT NOT NULL,
            uploaded_by_role TEXT,
            job_id TEXT,
            correlation_id TEXT,
            created_seq BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            published_seq BIGINT,
            published_at TIMESTAMPTZ,
            published_by TEXT,
            published_by_role TEXT,
            retired_seq BIGINT,
            PRIMARY KEY (tenant_id, document_id, version),
            FOREIGN KEY (tenant_id, document_id)
                REFERENCES tenant_documents (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_document_versions_blob_idx
        ON tenant_document_versions (tenant_id, blob_key) WHERE blob_key IS NOT NULL
        """
    )
    # The ledger: every change to a document's history, in the order the corpus saw it. Kept when a document is
    # deleted (that is the point); removed only by a purge.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_document_events (
            seq BIGINT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            document_id TEXT NOT NULL,
            version INTEGER,
            event TEXT NOT NULL CHECK (event IN (
                'uploaded', 'published', 'rolled_back', 'discarded', 'deleted', 'migrated'
            )),
            actor_id TEXT NOT NULL,
            actor_role TEXT,
            filename TEXT NOT NULL,
            content_sha256 TEXT,
            detail JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_document_events_document_idx
        ON tenant_document_events (tenant_id, document_id, seq)
        """
    )

    conn.execute(
        """
        ALTER TABLE tenant_rag_chunks
            ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1,
            ADD COLUMN IF NOT EXISTS page_number INTEGER,
            ADD COLUMN IF NOT EXISTS chunk_sha256 TEXT,
            ADD COLUMN IF NOT EXISTS embedding_model TEXT,
            ADD COLUMN IF NOT EXISTS valid_from_seq BIGINT,
            ADD COLUMN IF NOT EXISTS valid_to_seq BIGINT
        """
    )
    conn.execute(
        """
        UPDATE tenant_rag_chunks SET
            chunk_sha256 = encode(sha256(convert_to(text, 'UTF8')), 'hex'),
            page_number = CASE
                WHEN (metadata->>'page') ~ '^[1-9][0-9]*$' THEN (metadata->>'page')::int
                WHEN (metadata->>'slide') ~ '^[1-9][0-9]*$' THEN (metadata->>'slide')::int
            END
        WHERE chunk_sha256 IS NULL
        """
    )
    conn.execute("ALTER TABLE tenant_rag_chunks ALTER COLUMN chunk_sha256 SET NOT NULL")

    # Every existing document becomes version 1, published, in the order it was first indexed. Its vectors keep no
    # embedding model (unknown), so they are never reused: the next version embeds afresh.
    documents = conn.execute(
        """
        SELECT tenant_id, id, filename, content_sha256, size_bytes, chunk_count, created_by, created_at,
               updated_at
        FROM tenant_documents
        WHERE published_version IS NULL AND deleted_at IS NULL
        ORDER BY created_at, tenant_id, id
        """
    ).fetchall()
    for row in documents:
        (
            tenant_id,
            document_id,
            filename,
            sha,
            size,
            chunks,
            created_by,
            created_at,
            updated_at,
        ) = _values(row, 9)
        seq = _next_seq(conn)
        conn.execute(
            """
            INSERT INTO tenant_document_versions (
                tenant_id, document_id, version, state, filename, content_sha256, size_bytes, chunk_count,
                uploaded_by, created_seq, created_at, published_seq, published_at, published_by
            ) VALUES (%s, %s, 1, 'published', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (tenant_id, document_id, filename, sha, size, chunks, created_by, seq, created_at, seq,
             updated_at, created_by),
        )  # fmt: skip
        conn.execute(
            """
            INSERT INTO tenant_document_events (
                seq, tenant_id, document_id, version, event, actor_id, filename, content_sha256, created_at
            ) VALUES (%s, %s, %s, 1, 'migrated', %s, %s, %s, %s)
            """,
            (seq, tenant_id, document_id, created_by, filename, sha, updated_at),
        )
        conn.execute(
            """
            UPDATE tenant_rag_chunks SET version = 1, valid_from_seq = %s
            WHERE tenant_id = %s AND document_id = %s AND valid_from_seq IS NULL
            """,
            (seq, tenant_id, document_id),
        )
        conn.execute(
            """
            UPDATE tenant_documents SET latest_version = 1, published_version = 1
            WHERE tenant_id = %s AND id = %s
            """,
            (tenant_id, document_id),
        )

    # Live chunks are what every query reads: index exactly them. The others serve history and change detection.
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_rag_chunks_live_idx
        ON tenant_rag_chunks (tenant_id, document_id)
        WHERE valid_from_seq IS NOT NULL AND valid_to_seq IS NULL
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_rag_chunks_version_idx
        ON tenant_rag_chunks (tenant_id, document_id, version)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_rag_chunks_reuse_idx
        ON tenant_rag_chunks (tenant_id, document_id, chunk_sha256)
        """
    )


def _values(row: Any, n: int) -> tuple[Any, ...]:
    """Rows may come as tuples or dicts (the store's connection uses ``dict_row``)."""
    values = tuple(row.values()) if isinstance(row, dict) else tuple(row)
    assert len(values) == n, values
    return values


def _next_seq(conn: psycopg.Connection[Any]) -> int:
    row = conn.execute("SELECT nextval('rag_corpus_seq')").fetchone()
    return int(_values(row, 1)[0])


def _collections(conn: psycopg.Connection[Any]) -> None:
    """Collections: the unit that decides who may read a document (docs/permission_aware_rag.md).

    A document belongs to exactly one collection, by id, with no foreign key: the default collection ``general`` is
    virtual (never a row), and a document whose collection row is missing simply is not visible to anyone, which fails
    closed. ``visibility`` is ``org`` (every member reads it, as before) or ``restricted`` (only people WorkOS says may).
    ``parent_type``/``parent_id`` name the WorkOS parent (null means the organization), so a project level can be added
    later by re-parenting, with no change to documents."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_collections (
            tenant_id TEXT NOT NULL,
            id TEXT NOT NULL,
            name TEXT NOT NULL,
            name_key TEXT NOT NULL,
            visibility TEXT NOT NULL DEFAULT 'org' CHECK (visibility IN ('org', 'restricted')),
            parent_type TEXT,
            parent_id TEXT,
            created_by TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, name_key)
        )
        """
    )
    conn.execute(
        "ALTER TABLE tenant_documents ADD COLUMN IF NOT EXISTS collection_id TEXT NOT NULL DEFAULT 'general'"
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_documents_collection_idx
        ON tenant_documents (tenant_id, collection_id)
        """
    )
    # Moving a document between collections is an access decision, so it goes in the document ledger.
    conn.execute(
        """
        DO $$
        DECLARE c text;
        BEGIN
            FOR c IN
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'tenant_document_events'::regclass AND contype = 'c'
                  AND pg_get_constraintdef(oid) LIKE '%uploaded%'
            LOOP
                EXECUTE format('ALTER TABLE tenant_document_events DROP CONSTRAINT %I', c);
            END LOOP;
        END $$
        """
    )
    conn.execute(
        """
        ALTER TABLE tenant_document_events ADD CONSTRAINT tenant_document_events_event_check
        CHECK (event IN ('uploaded', 'published', 'rolled_back', 'discarded', 'deleted', 'migrated', 'moved'))
        """
    )


def _projects(conn: psycopg.Connection[Any]) -> None:
    """Workspaces (the WorkOS resource type ``project``): a team's container for collections (and, later, agents).

    The row exists so the app can name and list them; who may see one is WorkOS's answer (role assignments on the
    project resource). A collection sits in a project through ``tenant_collections.parent_type/parent_id`` (set to
    ``project`` and the project's id; null means directly under the organization)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_projects (
            tenant_id TEXT NOT NULL,
            id TEXT NOT NULL,
            name TEXT NOT NULL,
            name_key TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, name_key)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS tenant_collections_parent_idx
        ON tenant_collections (tenant_id, parent_type, parent_id)
        """
    )


def _watch_collection(conn: psycopg.Connection[Any]) -> None:
    """The collection a workspace's watch folder indexes into (docs/folder_watch.md). Null until one is created."""
    conn.execute("ALTER TABLE tenant_projects ADD COLUMN IF NOT EXISTS watch_collection_id TEXT")


def _splitting(conn: psycopg.Connection[Any]) -> None:
    """How each version was split into passages (core/splitting.py). NULL on versions written before a person could choose:
    those were split with the server's default of the time, which is what the store assumes for them."""
    conn.execute(
        """
        ALTER TABLE tenant_document_versions
            ADD COLUMN IF NOT EXISTS chunk_size INTEGER,
            ADD COLUMN IF NOT EXISTS chunk_overlap INTEGER
        """
    )


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "document versioning", _versioning),
    Migration(2, "collections", _collections),
    Migration(3, "projects", _projects),
    Migration(4, "workspace watch collection", _watch_collection),
    Migration(5, "version splitting", _splitting),
)

# Databases (by connection string, never including the password) already brought up to date by this process.
_applied: set[str] = set()
_applied_lock = threading.Lock()


def _identity(conn: psycopg.Connection[Any]) -> str:
    return conn.info.dsn


def apply_migrations(
    conn: psycopg.Connection[Any], *, migrations: tuple[Migration, ...] = MIGRATIONS
) -> list[int]:
    """Apply what is missing, inside the caller's transaction (which must hold the store's setup lock)."""
    if migrations is MIGRATIONS:
        with _applied_lock:
            if _identity(conn) in _applied:
                return []
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    done = {
        int(_values(r, 1)[0])
        for r in conn.execute("SELECT version FROM rag_schema_migrations").fetchall()
    }
    applied = []
    for migration in sorted(migrations, key=lambda m: m.version):
        if migration.version in done:
            continue
        logger.info("applying document schema migration %s: %s", migration.version, migration.name)
        migration.apply(conn)
        conn.execute(
            "INSERT INTO rag_schema_migrations (version, name) VALUES (%s, %s)",
            (migration.version, migration.name),
        )
        applied.append(migration.version)
    return applied


def mark_applied(conn: psycopg.Connection[Any]) -> None:
    """Called after the setup transaction commits: later setups of this database in this process skip the check."""
    with _applied_lock:
        _applied.add(_identity(conn))
