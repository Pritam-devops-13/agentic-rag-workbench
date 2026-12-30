"""Regression tests for ingestion_watcher hardening, tenant isolation, and shared submission helpers."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from job_fakes import make_job
from prometheus_client import CollectorRegistry

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.splitting import Splitting
from ai_engineer_lab.ingestion_watcher import metrics
from ai_engineer_lab.ingestion_watcher import source as src
from ai_engineer_lab.ingestion_watcher.ledger import MemoryLedger, PostgresLedger, SeenFile
from ai_engineer_lab.ingestion_watcher.metrics import WatcherMetrics
from ai_engineer_lab.ingestion_watcher.source import Entry, ObjectGone, S3Source
from ai_engineer_lab.ingestion_watcher.watcher import FolderWatcher
from ai_engineer_lab.jobs.admission import AdmissionRefused
from ai_engineer_lab.jobs.ingest_submission import INGEST_JOB_TYPE, ingest_idempotency_key
from ai_engineer_lab.jobs.repository import CreatedJob

pytestmark = pytest.mark.unit

T0 = datetime(2026, 10, 28, 9, 0, 0, 123456, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class StaticSource:
    def __init__(self, entries: list[Entry], contents: dict[str, bytes]) -> None:
        self.entries = entries
        self.contents = contents

    def list(self) -> list[Entry]:
        return list(self.entries)

    def read(self, entry: Entry) -> bytes:
        return self.contents[entry.key]


def _entry(key: str, tenant: str, project: str, name: str, data: bytes) -> Entry:
    return Entry(key, tenant, project, name, len(data), src._ns(T0))


def test_ns_preserves_exact_microsecond_precision() -> None:
    t1 = datetime(2026, 10, 28, 9, 0, 0, 123456, tzinfo=UTC)
    t2 = datetime(2026, 10, 28, 9, 0, 0, 123457, tzinfo=UTC)
    assert src._ns(t2) - src._ns(t1) == 1_000
    assert src._ns(t1) % 1_000_000_000 == 123_456_000


def test_parse_key_normalizes_prefix_and_rejects_traversal_and_control_chars() -> None:
    assert src.parse_key("workspaces/org_1/p1/watch/a.pdf", "workspaces") == (
        "org_1",
        "p1",
        "a.pdf",
    )
    assert src.parse_key("workspaces/org_1/p1/watch/a.pdf", "work") is None
    assert src.parse_key("workspaces/./p1/watch/a.pdf", "workspaces/") is None
    assert src.parse_key("workspaces/../p1/watch/a.pdf", "workspaces/") is None
    assert src.parse_key("workspaces/org_1/p1/watch/a\0b.pdf", "workspaces/") is None
    assert src.parse_key("workspaces/org_1/p1/watch/a\nb.pdf", "workspaces/") is None


def test_s3_read_checks_content_length_bounds_stream_read_and_closes_body() -> None:
    class FakeBody:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload
            self.closed = False
            self.read_limits: list[int | None] = []

        def read(self, amt: int | None = None) -> bytes:
            self.read_limits.append(amt)
            return self.payload if amt is None else self.payload[:amt]

        def close(self) -> None:
            self.closed = True

    entry = _entry("workspaces/org_1/p1/watch/a.pdf", "org_1", "p1", "a.pdf", b"hello")

    # Mismatched ContentLength rejects without reading and closes the body.
    oversized = FakeBody(b"hello world")
    client = Mock()
    client.get_object.return_value = {
        "Body": oversized,
        "ContentLength": len(oversized.payload),
        "LastModified": T0,
    }
    with pytest.raises(ObjectGone):
        S3Source(client, "docs", "workspaces").read(entry)
    assert oversized.read_limits == []
    assert oversized.closed is True

    # Missing ContentLength still bounds the read to size_bytes + 1 and closes the body.
    grew = FakeBody(b"hello!")
    client.get_object.return_value = {"Body": grew, "LastModified": T0}
    with pytest.raises(ObjectGone):
        S3Source(client, "docs", "workspaces").read(entry)
    assert grew.read_limits == [6]
    assert grew.closed is True

    # Valid object reads at most size_bytes + 1 and closes the body.
    valid = FakeBody(b"hello")
    client.get_object.return_value = {"Body": valid, "ContentLength": 5, "LastModified": T0}
    assert S3Source(client, "docs", "workspaces").read(entry) == b"hello"
    assert valid.read_limits == [6]
    assert valid.closed is True

    # Changed LastModified rejects without reading.
    stale = FakeBody(b"hello")
    client.get_object.return_value = {
        "Body": stale,
        "ContentLength": 5,
        "LastModified": T0 + timedelta(seconds=1),
    }
    with pytest.raises(ObjectGone):
        S3Source(client, "docs", "workspaces").read(entry)
    assert stale.read_limits == []
    assert stale.closed is True


def test_tenant_admission_refusal_does_not_block_other_tenants() -> None:
    e1 = _entry("workspaces/org_1/p1/watch/a.pdf", "org_1", "p1", "a.pdf", b"one")
    e2 = _entry("workspaces/org_2/p2/watch/b.pdf", "org_2", "p2", "b.pdf", b"two")
    clock = Clock()
    ledger = MemoryLedger()
    repo = Mock()
    repo.pending_blob_bytes.return_value = 0
    repo.count_active.side_effect = lambda tenant: 20 if tenant == "org_1" else 0
    repo.create_job.side_effect = lambda **kw: CreatedJob(
        make_job(payload={"filename": kw["payload"]["filename"]}), created=True
    )
    watcher = FolderWatcher(
        StaticSource([e1, e2], {e1.key: b"one", e2.key: b"two"}),
        ledger,
        repo,
        Settings(rag_max_file_bytes=1024, jobs_max_active_per_tenant=20),
        settle_seconds=0.0,
        clock=clock,
        metrics_sink=WatcherMetrics(CollectorRegistry()),
    )

    report = watcher.run_once()

    assert report.deferred == 1
    assert report.submitted == 1
    assert ledger.get(e1.key) is None
    assert ledger.get(e2.key) is not None
    assert repo.create_job.call_args.kwargs["tenant_id"] == "org_2"
    assert repo.create_job.call_args.kwargs["job_type"] == INGEST_JOB_TYPE

    # Global storage refusal pauses every tenant.
    e3 = _entry("workspaces/org_3/p3/watch/c.pdf", "org_3", "p3", "c.pdf", b"three")
    e4 = _entry("workspaces/org_4/p4/watch/d.pdf", "org_4", "p4", "d.pdf", b"four")
    repo2 = Mock()
    repo2.count_active.return_value = 0
    repo2.pending_blob_bytes.return_value = 0
    repo2.create_job.side_effect = AdmissionRefused("job_storage_full", "full", retry_after=60)
    watcher2 = FolderWatcher(
        StaticSource([e3, e4], {e3.key: b"three", e4.key: b"four"}),
        MemoryLedger(),
        repo2,
        Settings(rag_max_file_bytes=1024),
        settle_seconds=0.0,
        clock=clock,
        metrics_sink=WatcherMetrics(CollectorRegistry()),
    )
    report2 = watcher2.run_once()
    assert report2.deferred == 1
    assert repo2.create_job.call_count == 1


def test_ledger_record_failure_does_not_abort_scan_or_mark_settled() -> None:
    e1 = _entry("workspaces/org_1/p1/watch/a.pdf", "org_1", "p1", "a.pdf", b"one")
    e2 = _entry("workspaces/org_1/p1/watch/b.pdf", "org_1", "p1", "b.pdf", b"two")
    ledger = MemoryLedger()
    real_record = ledger.record
    attempts: list[str] = []

    def flaky_record(seen: SeenFile) -> None:
        attempts.append(seen.path)
        if seen.path == e1.key:
            raise RuntimeError("ledger down")
        real_record(seen)

    ledger.record = flaky_record  # type: ignore[method-assign]
    repo = Mock()
    repo.count_active.return_value = 0
    repo.pending_blob_bytes.return_value = 0
    repo.create_job.side_effect = lambda **kw: CreatedJob(
        make_job(payload={"filename": kw["payload"]["filename"]}), created=True
    )
    watcher = FolderWatcher(
        StaticSource([e1, e2], {e1.key: b"one", e2.key: b"two"}),
        ledger,
        repo,
        Settings(rag_max_file_bytes=1024),
        settle_seconds=0.0,
        clock=Clock(),
        metrics_sink=WatcherMetrics(CollectorRegistry()),
    )

    report = watcher.run_once()

    assert report.submitted == 2
    assert report.pending == 1  # e1 was not recorded in the ledger
    assert attempts == [e1.key, e2.key]
    assert ledger.get(e1.key) is None
    assert ledger.get(e2.key) is not None
    assert e1.key not in watcher._settled
    assert e2.key in watcher._settled


def test_postgres_ledger_uses_injected_database() -> None:
    executed: list[tuple[str, tuple[object, ...]]] = []
    stored_row = {
        "path": "workspaces/org_1/p1/watch/a.pdf",
        "size_bytes": 5,
        "mtime_ns": 123,
        "sha256": "abc",
        "status": "submitted",
        "job_id": "j1",
        "detail": "created",
    }

    class FakeCursor:
        def fetchone(self) -> dict[str, object]:
            return stored_row

    class FakeConn:
        def execute(self, sql: str, params: tuple[object, ...]) -> FakeCursor:
            executed.append((sql, params))
            return FakeCursor()

    class FakeDB:
        @contextmanager
        def connection(self):
            yield FakeConn()

    ledger = PostgresLedger(FakeDB())
    seen = ledger.get(stored_row["path"])
    assert seen == SeenFile(**stored_row)  # type: ignore[arg-type]
    ledger.record(seen)
    assert len(executed) == 2
    assert "SELECT path, size_bytes" in executed[0][0]
    assert "INSERT INTO async_folder_seen" in executed[1][0]


def test_ingest_idempotency_key_supports_scope_and_splitting() -> None:
    sha = hashlib.sha256(b"bytes").hexdigest()
    assert (
        ingest_idempotency_key(sha, "a.pdf", "p1")
        == "ingest:" + hashlib.sha256(f"{sha}\0a.pdf\0p1".encode()).hexdigest()
    )
    split = Splitting(chunk_size=400, chunk_overlap=40)
    assert (
        ingest_idempotency_key(sha, "a.pdf", "default", splitting=split)
        == "ingest:" + hashlib.sha256(f"{sha}\0a.pdf\0default\x00400/40".encode()).hexdigest()
    )


def test_isolated_watcher_metrics_do_not_pollute_global_registry() -> None:
    before = {
        sample.labels["outcome"]: sample.value
        for family in metrics.REGISTRY.collect()
        if family.name == "folder_watch_files"
        for sample in family.samples
        if sample.name == "folder_watch_files_total"
    }
    isolated = WatcherMetrics(CollectorRegistry())
    isolated.inc("submitted")
    isolated.record_scan(pending=3, timestamp=123.0)
    after = {
        sample.labels["outcome"]: sample.value
        for family in metrics.REGISTRY.collect()
        if family.name == "folder_watch_files"
        for sample in family.samples
        if sample.name == "folder_watch_files_total"
    }
    assert after == before
