"""The ledger: which watch-folder objects the watcher has already handled, and what became of them.

A row is written only after PostgreSQL accepted the ``ingest.document`` job (or local validation rejected the
object permanently), so a file that could not be queued yet is simply tried again. Each row is keyed by the full
S3 object key (``<prefix><tenant>/<workspace>/watch/<file>``), which scopes rows per tenant and workspace without
altering the ``async_folder_seen`` table schema.

The ledger is an optimisation, not the guarantee: if it is lost or a write fails after queueing, the same bytes
under the same name and workspace return the job already in flight (via the ``ingest:`` idempotency key) or
fail/deduplicate cleanly as unchanged content, so nothing is indexed twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from ai_engineer_lab.jobs.repository import ConnectingDatabase, Database

Status = Literal["submitted", "rejected"]


@dataclass(frozen=True)
class SeenFile:
    path: str  # the file name inside the folder
    size_bytes: int
    mtime_ns: int
    sha256: str
    status: Status
    job_id: str | None = None
    detail: str | None = None


class Ledger(Protocol):
    def get(self, path: str) -> SeenFile | None: ...

    def record(self, seen: SeenFile) -> None: ...


class MemoryLedger:
    """For tests."""

    def __init__(self) -> None:
        self.rows: dict[str, SeenFile] = {}

    def get(self, path: str) -> SeenFile | None:
        return self.rows.get(path)

    def record(self, seen: SeenFile) -> None:
        self.rows[seen.path] = seen


class PostgresLedger:
    """``async_folder_seen`` (migration 2), backed by a ``Database`` (connection string or pool)."""

    def __init__(self, conninfo_or_db: str | Database) -> None:
        self._db: Database = (
            ConnectingDatabase(conninfo_or_db)
            if isinstance(conninfo_or_db, str)
            else conninfo_or_db
        )

    def get(self, path: str) -> SeenFile | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT path, size_bytes, mtime_ns, sha256, status, job_id, detail "
                "FROM async_folder_seen WHERE path = %s",
                (path,),
            ).fetchone()
        if row is None:
            return None
        return SeenFile(
            path=row["path"],
            size_bytes=row["size_bytes"],
            mtime_ns=row["mtime_ns"],
            sha256=row["sha256"],
            status=row["status"],
            job_id=row["job_id"],
            detail=row["detail"],
        )

    def record(self, seen: SeenFile) -> None:
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO async_folder_seen (path, size_bytes, mtime_ns, sha256, status, job_id, detail)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (path) DO UPDATE SET
                    size_bytes = EXCLUDED.size_bytes, mtime_ns = EXCLUDED.mtime_ns, sha256 = EXCLUDED.sha256,
                    status = EXCLUDED.status, job_id = EXCLUDED.job_id, detail = EXCLUDED.detail,
                    updated_at = now()
                """,
                (
                    seen.path,
                    seen.size_bytes,
                    seen.mtime_ns,
                    seen.sha256,
                    seen.status,
                    seen.job_id,
                    seen.detail,
                ),
            )
