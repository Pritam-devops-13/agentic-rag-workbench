"""The watch-folder watcher: finds objects in the workspaces' watch folders that stopped changing and queues each once.

Files are put under ``workspaces/<tenant_id>/<workspace id>/watch/<file name>`` in the document bucket
(docs/folder_watch.md) and are indexed into that workspace's watch collection. The watcher
lists the prefix every few seconds (SeaweedFS has no change feed we can rely on) and, per object that has settled:

1. In the ledger with the same size and modification time: nothing to do (no read).
2. Read it once (bounded to the listed size) and hash it. An object replaced during the read is left for the next pass.
3. In the ledger with the same hash (re-uploaded identical bytes): update the row, queue nothing.
4. Create the ``ingest.document`` job directly in PostgreSQL, for the tenant and workspace named by the key, using
   the same submission helper as the upload route (the job handler resolves the workspace's watch collection; a
   workspace that does not exist or has none fails the job with a message). Admission refused: back off that tenant
   (for ``too_many_active_jobs``) or globally (for ``job_storage_full``) and try again later. Unsupported extensions
   are ignored silently by ``parse_key()``; empty or oversized files are recorded as ``rejected``. Any other error:
   leave the object unrecorded and try again on the next pass.

No authentication is involved: whoever can write to the bucket is trusted to choose the tenant and the workspace.
"""

from __future__ import annotations

import hashlib
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.ingestion_watcher import metrics
from ai_engineer_lab.ingestion_watcher.ledger import Ledger, PostgresLedger, SeenFile, Status
from ai_engineer_lab.ingestion_watcher.source import (
    Entry,
    ObjectGone,
    S3Source,
    SettleTracker,
    Source,
)
from ai_engineer_lab.jobs.admission import AdmissionRefused
from ai_engineer_lab.jobs.ingest_submission import enqueue_ingest_job
from ai_engineer_lab.jobs.repository import JobRepository, PooledDatabase
from ai_engineer_lab.messaging.liveness import Liveness
from ai_engineer_lab.rag.blob_store import s3_client_from_settings

logger = logging.getLogger(__name__)

HEALTH_FILE = Path(
    os.getenv("FOLDER_WATCH_HEALTH_FILE", "/run/folder-watcher/folder-watcher.alive")
)
WATCHDOG_SECONDS = 180.0
CREATED_BY = "folder-watcher"
UPLOADED_BY_ROLE = "admin"  # only administrators can write to the bucket


@dataclass
class PassReport:
    submitted: int = 0
    rejected: int = 0
    unchanged: int = 0
    deferred: int = 0
    pending: int = 0


class FolderWatcher:
    def __init__(
        self,
        source: Source,
        ledger: Ledger,
        repository: JobRepository,
        settings: Settings,
        *,
        settle_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        beat: Callable[[], None] = lambda: None,
        metrics_sink: metrics.WatcherMetrics | None = None,
    ) -> None:
        self._source = source
        self._ledger = ledger
        self._repo = repository
        self._settings = settings
        self._tracker = SettleTracker(settle_seconds, clock)
        self._clock = clock
        self._beat = beat
        self._metrics = metrics_sink if metrics_sink is not None else metrics.DEFAULT_METRICS
        self._global_resume_at = 0.0
        self._tenant_resume_at: dict[str, float] = {}
        # (size, mtime_ns) of objects the ledger already settled, so a steady bucket costs no database calls.
        self._settled: dict[str, tuple[int, int]] = {}

    # ── one pass ────────────────────────────────────────────────────────────

    def run_once(self) -> PassReport:
        report = PassReport()
        entries = self._source.list()
        ready = self._tracker.observe(entries)
        report.pending = len(entries)
        present = {entry.key for entry in entries}
        self._settled = {key: v for key, v in self._settled.items() if key in present}
        now = self._clock()
        self._tenant_resume_at = {
            tenant: until for tenant, until in self._tenant_resume_at.items() if now < until
        }
        for entry in ready:
            self._beat()
            if self._handle(entry, report):
                report.pending -= 1
        self._metrics.record_scan(pending=report.pending, timestamp=time.time())
        return report

    def _is_backed_off(self, tenant_id: str) -> bool:
        now = self._clock()
        return now < self._global_resume_at or now < self._tenant_resume_at.get(tenant_id, 0.0)

    def _handle(self, entry: Entry, report: PassReport) -> bool:
        """Deal with one settled object. True when it is now recorded (it no longer counts as pending)."""
        fingerprint = (entry.size_bytes, entry.mtime_ns)
        if self._settled.get(entry.key) == fingerprint:
            return True
        seen = self._ledger.get(entry.key)
        if seen is not None and (seen.size_bytes, seen.mtime_ns) == fingerprint:
            self._settled[entry.key] = fingerprint
            return True
        if self._is_backed_off(entry.tenant_id):
            return False  # backed off; the object stays unrecorded and is picked up later
        if entry.size_bytes == 0:
            return self._reject(entry, report, "The file is empty.")
        if entry.size_bytes > self._settings.rag_max_file_bytes:
            limit = f"{self._settings.rag_max_file_bytes:,}"
            return self._reject(entry, report, f"The file is larger than the {limit}-byte limit.")
        try:
            content = self._source.read(entry)
        except ObjectGone:
            self._tracker.restart(entry.key)  # replaced or removed while we read it
            return False
        except Exception as exc:
            logger.warning(
                "folder watcher: cannot read %s (%s: %s)", entry.key, type(exc).__name__, exc
            )
            return False
        sha256 = hashlib.sha256(content).hexdigest()
        if seen is not None and seen.status == "submitted" and seen.sha256 == sha256:
            recorded = self._record(entry, sha256, "submitted", seen.job_id, seen.detail)
            report.unchanged += 1
            self._metrics.inc("unchanged")
            return recorded
        return self._queue(entry, content, sha256, report)

    def _queue(self, entry: Entry, content: bytes, sha256: str, report: PassReport) -> bool:
        try:
            created = enqueue_ingest_job(
                self._repo,
                self._settings,
                tenant_id=entry.tenant_id,
                created_by=CREATED_BY,
                filename=entry.filename,
                content=content,
                # Same bytes under the same name in the same workspace deduplicate while unfinished.
                scope=entry.project_id,
                uploaded_by_role=UPLOADED_BY_ROLE,
                content_sha256=sha256,
                extra_payload={"watch_project_id": entry.project_id, "origin": "watch"},
            )
        except AdmissionRefused as exc:
            until = self._clock() + exc.retry_after
            if exc.code == "too_many_active_jobs":
                self._tenant_resume_at[entry.tenant_id] = until
            else:
                self._global_resume_at = until
            report.deferred += 1
            self._metrics.inc("deferred")
            logger.warning(
                "folder watcher: %s not accepted yet (%s); pausing %.0fs",
                entry.key,
                exc.message,
                exc.retry_after,
            )
            return False
        except (psycopg.Error, OSError) as exc:
            # A database/network error: nothing is recorded, so the next pass tries again.
            logger.warning(
                "folder watcher: %s could not be queued (%s: %s)",
                entry.key,
                type(exc).__name__,
                exc,
            )
            return False
        except Exception:
            logger.exception(
                "folder watcher: %s could not be queued (unexpected error)", entry.key
            )
            return False
        recorded = self._record(entry, sha256, "submitted", created.job.job_id, "created")
        report.submitted += 1
        self._metrics.inc("submitted")
        logger.info("folder watcher: %s queued (job %s)", entry.key, created.job.job_id)
        return recorded

    def _reject(self, entry: Entry, report: PassReport, detail: str) -> bool:
        recorded = self._record(entry, "", "rejected", None, detail)
        report.rejected += 1
        self._metrics.inc("rejected")
        logger.warning("folder watcher: %s not queued: %s", entry.key, detail)
        return recorded

    def _record(
        self, entry: Entry, sha256: str, status: Status, job_id: str | None, detail: str | None
    ) -> bool:
        try:
            self._ledger.record(
                SeenFile(entry.key, entry.size_bytes, entry.mtime_ns, sha256, status, job_id, detail)
            )
        except Exception as exc:
            logger.warning(
                "folder watcher: cannot record %s in ledger (%s: %s)",
                entry.key,
                type(exc).__name__,
                exc,
            )
            return False
        self._settled[entry.key] = (entry.size_bytes, entry.mtime_ns)
        return True

    # ── the loop ────────────────────────────────────────────────────────────

    def run(self, stop: threading.Event, poll_seconds: float) -> None:
        while not stop.is_set():
            self._beat()
            try:
                self.run_once()
            except Exception as exc:
                # The store or the database is restarting: keep going.
                logger.warning("folder watcher: scan failed (%s: %s)", type(exc).__name__, exc)
            stop.wait(poll_seconds)


def _make_watcher(
    pool: ConnectionPool, settings: Settings, *, beat: Callable[[], None]
) -> FolderWatcher:
    db = PooledDatabase(pool)
    source = S3Source(
        s3_client_from_settings(settings),
        settings.document_storage_bucket,
        settings.folder_watch_prefix,
    )
    return FolderWatcher(
        source,
        PostgresLedger(db),
        JobRepository(db),
        settings,
        settle_seconds=settings.folder_watch_settle_seconds,
        beat=beat,
    )


def build(settings: Settings, *, beat: Callable[[], None]) -> FolderWatcher:
    pool = ConnectionPool(
        settings.postgres_tracking_uri,
        min_size=1,
        max_size=2,
        kwargs={"row_factory": dict_row},
        open=True,
    )
    return _make_watcher(pool, settings, beat=beat)


@contextmanager
def open_watcher(settings: Settings, *, beat: Callable[[], None]) -> Iterator[FolderWatcher]:
    """Open the watcher with a bounded Postgres pool and close the pool cleanly on exit."""
    with ConnectionPool(
        settings.postgres_tracking_uri,
        min_size=1,
        max_size=2,
        kwargs={"row_factory": dict_row},
        open=True,
    ) as pool:
        yield _make_watcher(pool, settings, beat=beat)


def main() -> None:
    from ai_engineer_lab.core.logging_config import configure_service_logging
    from ai_engineer_lab.core.sentry import init_sentry
    from ai_engineer_lab.jobs.migrations import apply_migrations

    configure_service_logging()
    settings = get_settings()
    init_sentry(settings, service="folder-watcher")
    if not settings.document_storage_enabled:
        raise SystemExit("The watch folders live in SeaweedFS: set DOCUMENT_STORAGE_ENABLED=true.")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    liveness = Liveness(HEALTH_FILE, stall_seconds=WATCHDOG_SECONDS)
    liveness.beat()
    liveness.start()
    metrics.serve(int(os.getenv("METRICS_PORT", "9466")))
    try:
        while not stop.is_set():  # the ledger table may not exist until the first migration has run
            try:
                apply_migrations(settings.postgres_tracking_uri)
                break
            except Exception as exc:
                logger.warning("folder watcher: waiting for the database (%s)", type(exc).__name__)
                liveness.beat()
                stop.wait(5.0)
        logger.info(
            "folder watcher up: s3://%s/%s settle=%.0fs poll=%.1fs",
            settings.document_storage_bucket,
            settings.folder_watch_prefix,
            settings.folder_watch_settle_seconds,
            settings.folder_watch_poll_seconds,
        )
        with open_watcher(settings, beat=liveness.beat) as watcher:
            watcher.run(stop, settings.folder_watch_poll_seconds)
    finally:
        liveness.stop()


if __name__ == "__main__":
    main()
