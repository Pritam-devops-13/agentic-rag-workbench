"""The inbox watcher: what it lists, when it reads, how often it queues, and what each answer of the job system means.

The source is an in-memory stand-in (or a fake S3 client for the listing rules), the ledger is in memory and the
repository is a mock; the SQL of ``PostgresLedger`` and a real drop into SeaweedFS need the stack (see
docs/folder_watch.md).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import yaml
from botocore.exceptions import ClientError
from job_fakes import make_job
from prometheus_client import CollectorRegistry

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.ingestion_watcher import source as src
from ai_engineer_lab.ingestion_watcher.ledger import MemoryLedger
from ai_engineer_lab.ingestion_watcher.metrics import WatcherMetrics
from ai_engineer_lab.ingestion_watcher.source import Entry, ObjectGone, S3Source
from ai_engineer_lab.ingestion_watcher.watcher import FolderWatcher
from ai_engineer_lab.jobs.admission import AdmissionRefused
from ai_engineer_lab.jobs.repository import CreatedJob

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT / "docker" / "docker-compose.folder-watch.yml"
MAX_BYTES = 1024 * 1024
PREFIX = "workspaces/"
T0 = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ── fakes ────────────────────────────────────────────────────────────────────


class FakeS3:
    """Just enough of boto3's S3 client: a paginated listing and get_object."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, datetime]] = {}
        self.get_error: ClientError | None = None

    def put(self, key: str, content: bytes, *, at: datetime = T0) -> None:
        self.objects[key] = (content, at)

    def get_paginator(self, name: str) -> Any:
        assert name == "list_objects_v2"
        outer = self

        class Paginator:
            def paginate(self, *, Bucket: str, Prefix: str):
                keys = sorted(k for k in outer.objects if k.startswith(Prefix))
                for start in range(0, max(len(keys), 1), 2):  # two per page: paging is exercised
                    yield {
                        "Contents": [
                            {
                                "Key": k,
                                "Size": len(outer.objects[k][0]),
                                "LastModified": outer.objects[k][1],
                            }
                            for k in keys[start : start + 2]
                        ]
                    }

        return Paginator()

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        if self.get_error:
            raise self.get_error
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        content, at = self.objects[Key]
        body = Mock()
        body.read.return_value = content
        return {"Body": body, "LastModified": at}


def make(
    s3: FakeS3 | None = None,
    *,
    repository: Mock | None = None,
    ledger: MemoryLedger | None = None,
    settings: Settings | None = None,
) -> tuple[FolderWatcher, FakeS3, MemoryLedger, Clock, Mock]:
    clock = Clock()
    s3 = s3 if s3 is not None else FakeS3()
    ledger = ledger if ledger is not None else MemoryLedger()
    if repository is None:
        repository = Mock()
        repository.count_active.return_value = 0
        repository.pending_blob_bytes.return_value = 0
        repository.create_job.side_effect = lambda **kw: CreatedJob(
            make_job(payload={"filename": kw["payload"]["filename"]}), created=True
        )
    settings = settings or Settings(rag_max_file_bytes=MAX_BYTES)
    watcher = FolderWatcher(
        S3Source(s3, "documents", PREFIX),
        ledger,
        repository,
        settings,
        settle_seconds=10.0,
        clock=clock,
        metrics_sink=WatcherMetrics(CollectorRegistry()),
    )
    return watcher, s3, ledger, clock, repository


def key(name: str = "a.pdf", tenant: str = "org_1", project: str = "p1") -> str:
    return f"{PREFIX}{tenant}/{project}/watch/{name}"


def settle(watcher: FolderWatcher, clock: Clock) -> None:
    watcher.run_once()  # first sight starts the wait
    clock.now += 11.0


# ── which objects count ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name, expected",
    [
        ("report.pdf", True),
        ("Report.DOCX", True),
        ("sheet.xlsx", True),
        ("deck.pptx", True),
        ("notes.txt", False),
        ("report.pdf.part", False),
        ("report.pdf.crdownload", False),
        ("~$report.docx", False),
        (".hidden.pdf", False),
        ("report.pdf~", False),
        ("noextension", False),
    ],
)
def test_only_finished_supported_files_are_candidates(name: str, expected: bool) -> None:
    assert src.is_candidate(name) is expected


@pytest.mark.parametrize(
    "object_key, expected",
    [
        ("workspaces/org_1/p1/watch/a.pdf", ("org_1", "p1", "a.pdf")),
        ("workspaces/org_1/p_2-x/watch/a (1).pdf", ("org_1", "p_2-x", "a (1).pdf")),
        (
            "workspaces/org_1/a.pdf",
            None,
        ),  # no workspace folder: the old inbox/<tenant>/<file> shape
        ("inbox/org_1/a.pdf", None),  # the old inbox prefix is not scanned
        ("workspaces/a.pdf", None),  # no tenant
        ("workspaces/org_1/p1/watch/sub/a.pdf", None),  # no sub-folders
        (
            "workspaces/org_1/p1/watch/.originals/" + "0" * 64 + "/a.pdf",
            None,
        ),  # the app's own copies
        (
            "workspaces/org_1/p1/uploads/" + "0" * 64 + "/a.pdf",
            None,
        ),  # the uploads folder is not watched
        ("workspaces/org_1/p1/other/a.pdf", None),  # only the folder named watch
        ("workspaces//p1/watch/a.pdf", None),  # empty tenant
        ("workspaces/org_1//watch/a.pdf", None),  # empty workspace
        ("workspaces/org 1/p1/watch/a.pdf", None),  # a tenant is an identifier, not free text
        ("workspaces/org_1/p 1/watch/a.pdf", None),  # so is a workspace id
        ("workspaces/org_1/p.1/watch/a.pdf", None),  # workspace ids have no dots
        ("workspaces/org_1/" + "p" * 65 + "/watch/a.pdf", None),  # and are at most 64 characters
        ("workspaces/org_1/p1/watch/", None),  # the folder marker some clients create
        ("workspaces/org_1/p1/watch/notes.txt", None),
        ("blobs/org_1/a.pdf", None),  # another prefix of the same bucket
    ],
)
def test_the_tenant_and_workspace_come_from_the_key_and_nothing_else_is_accepted(
    object_key: str, expected: tuple[str, str, str] | None
) -> None:
    assert src.parse_key(object_key, PREFIX) == expected


def test_listing_follows_every_page_and_ignores_what_is_not_a_watch_folder_document() -> None:
    s3 = FakeS3()
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        s3.put(key(name), b"x")
    s3.put(key("d.pdf", tenant="org_2", project="p9"), b"x")
    s3.put(key("e.pdf", project="p2"), b"x")
    s3.put("blobs/org_1/" + "0" * 64, b"x")
    s3.put("workspaces/org_1/p1/uploads/" + "0" * 64 + "/a.pdf", b"x")
    s3.put("workspaces/org_1/p1/watch/.originals/" + "0" * 64 + "/a.pdf", b"x")
    s3.put(key("notes.txt"), b"x")

    entries = S3Source(s3, "documents", PREFIX).list()

    assert [(e.tenant_id, e.project_id, e.filename) for e in entries] == [
        ("org_1", "p1", "a.pdf"),
        ("org_1", "p1", "b.pdf"),
        ("org_1", "p1", "c.pdf"),
        ("org_1", "p2", "e.pdf"),
        ("org_2", "p9", "d.pdf"),
    ]


def test_reading_refuses_an_object_that_was_replaced_or_removed_since_it_was_listed() -> None:
    s3 = FakeS3()
    s3.put(key(), b"first")
    source = S3Source(s3, "documents", PREFIX)
    entry = source.list()[0]
    assert source.read(entry) == b"first"

    s3.put(key(), b"second, longer", at=T0 + timedelta(seconds=5))
    with pytest.raises(ObjectGone):
        source.read(entry)

    del s3.objects[key()]
    with pytest.raises(ObjectGone):
        source.read(entry)


def test_a_store_error_other_than_a_missing_key_is_not_mistaken_for_a_removed_object() -> None:
    s3 = FakeS3()
    s3.put(key(), b"x")
    source = S3Source(s3, "documents", PREFIX)
    entry = source.list()[0]
    s3.get_error = ClientError({"Error": {"Code": "InternalError"}}, "GetObject")

    with pytest.raises(ClientError):
        source.read(entry)


# ── settling ─────────────────────────────────────────────────────────────────


def test_an_object_is_read_only_after_it_stopped_changing() -> None:
    watcher, s3, ledger, clock, repo = make()
    s3.put(key(), b"first")
    assert watcher.run_once().submitted == 0
    clock.now += 6.0
    s3.put(key(), b"first and more", at=T0 + timedelta(seconds=3))  # replaced: the wait starts over
    assert watcher.run_once().submitted == 0
    clock.now += 6.0
    assert watcher.run_once().submitted == 0
    assert not repo.create_job.called

    clock.now += 11.0
    report = watcher.run_once()

    assert report.submitted == 1
    assert ledger.get(key()).status == "submitted"  # type: ignore[union-attr]


def test_an_object_replaced_while_it_is_read_is_not_queued() -> None:
    watcher, s3, ledger, clock, repo = make()
    s3.put(key(), b"first")
    settle(watcher, clock)
    real = S3Source.read

    def read_then_replace(self: S3Source, entry: Entry) -> bytes:
        s3.put(key(), b"replaced during the read", at=T0 + timedelta(seconds=9))
        return real(self, entry)

    S3Source.read = read_then_replace  # type: ignore[method-assign]
    try:
        watcher.run_once()
    finally:
        S3Source.read = real  # type: ignore[method-assign]

    assert not repo.create_job.called
    assert ledger.get(key()) is None


# ── the tenant ───────────────────────────────────────────────────────────────


def test_the_job_belongs_to_the_tenant_named_by_the_key() -> None:
    watcher, s3, _, clock, repo = make()
    s3.put(key("a.pdf", tenant="org_1"), b"one")
    s3.put(key("b.pdf", tenant="org_2"), b"two")
    settle(watcher, clock)

    watcher.run_once()

    tenants = {
        c.kwargs["payload"]["filename"]: c.kwargs["tenant_id"]
        for c in repo.create_job.call_args_list
    }
    assert tenants == {"a.pdf": "org_1", "b.pdf": "org_2"}
    for call in repo.create_job.call_args_list:
        assert call.kwargs["job_type"] == "ingest.document"
        assert call.kwargs["created_by"] == "folder-watcher"
        assert call.kwargs["blob_sha256"] == hashlib.sha256(call.kwargs["blob"]).hexdigest()
        assert call.kwargs["payload"]["content_sha256"] == call.kwargs["blob_sha256"]


def test_the_idempotency_key_is_the_one_the_upload_route_uses() -> None:
    watcher, s3, _, clock, repo = make()
    s3.put(key("a.pdf"), b"bytes")
    settle(watcher, clock)

    watcher.run_once()

    sha = hashlib.sha256(b"bytes").hexdigest()
    expected = "ingest:" + hashlib.sha256(f"{sha}\0a.pdf\0p1".encode()).hexdigest()
    assert repo.create_job.call_args.kwargs["idempotency_key"] == expected


def test_the_job_names_the_workspace_whose_watch_folder_the_file_was_in() -> None:
    watcher, s3, _, clock, repo = make()
    s3.put(key("a.pdf", project="alpha"), b"one")
    s3.put(key("b.pdf", project="beta"), b"two")
    settle(watcher, clock)

    watcher.run_once()

    payloads = {
        c.kwargs["payload"]["filename"]: c.kwargs["payload"] for c in repo.create_job.call_args_list
    }
    assert payloads["a.pdf"]["watch_project_id"] == "alpha"
    assert payloads["b.pdf"]["watch_project_id"] == "beta"
    assert all(
        p["origin"] == "watch" and p["uploaded_by_role"] == "admin" for p in payloads.values()
    )
    assert all(
        "collection_id" not in p for p in payloads.values()
    )  # the handler picks the collection


def test_the_same_bytes_and_name_in_two_workspaces_are_two_jobs() -> None:
    watcher, s3, _, clock, repo = make()
    s3.put(key("a.pdf", project="alpha"), b"same")
    s3.put(key("a.pdf", project="beta"), b"same")
    settle(watcher, clock)

    watcher.run_once()

    keys = {c.kwargs["idempotency_key"] for c in repo.create_job.call_args_list}
    assert len(keys) == 2


# ── never twice ──────────────────────────────────────────────────────────────


def test_an_object_is_queued_once_however_many_scans_see_it() -> None:
    watcher, s3, _, clock, repo = make()
    s3.put(key(), b"x")
    settle(watcher, clock)

    for _ in range(5):
        watcher.run_once()
        clock.now += 5.0

    assert repo.create_job.call_count == 1


def test_a_restart_does_not_queue_objects_the_ledger_knows() -> None:
    watcher, s3, ledger, clock, repo = make()
    s3.put(key(), b"x")
    settle(watcher, clock)
    watcher.run_once()
    assert repo.create_job.call_count == 1

    second, _, _, clock2, repo2 = make(s3, ledger=ledger)  # a new process, the same ledger
    settle(second, clock2)
    second.run_once()

    assert repo2.create_job.call_count == 0


def test_putting_identical_bytes_again_queues_nothing_but_new_bytes_do() -> None:
    watcher, s3, ledger, clock, repo = make()
    s3.put(key(), b"v1")
    settle(watcher, clock)
    watcher.run_once()

    s3.put(key(), b"v1", at=T0 + timedelta(seconds=60))  # the same file uploaded again
    clock.now += 1.0
    watcher.run_once()
    clock.now += 11.0
    report = watcher.run_once()
    assert repo.create_job.call_count == 1
    assert report.unchanged == 1
    assert ledger.get(key()).mtime_ns == src._ns(T0 + timedelta(seconds=60))  # type: ignore[union-attr]

    s3.put(key(), b"v2 is different", at=T0 + timedelta(seconds=120))
    clock.now += 1.0
    watcher.run_once()
    clock.now += 11.0
    watcher.run_once()
    assert repo.create_job.call_count == 2
    assert ledger.get(key()).sha256 == hashlib.sha256(b"v2 is different").hexdigest()  # type: ignore[union-attr]


def test_the_same_bytes_under_another_name_or_tenant_are_separate_documents() -> None:
    watcher, s3, _, clock, repo = make()
    s3.put(key("a.pdf"), b"same")
    s3.put(key("a (1).pdf"), b"same")
    s3.put(key("a.pdf", tenant="org_2"), b"same")
    settle(watcher, clock)

    watcher.run_once()

    assert repo.create_job.call_count == 3


# ── what each answer of the job system means ─────────────────────────────────


def test_a_busy_tenant_stops_the_pass_and_keeps_the_objects_for_later() -> None:
    watcher, s3, ledger, clock, repo = make()
    repo.count_active.return_value = 20  # the cap
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        s3.put(key(name), b"x" + name.encode())
    settle(watcher, clock)

    report = watcher.run_once()
    assert report.deferred == 1
    assert not repo.create_job.called
    assert ledger.rows == {}

    clock.now += 20.0
    repo.count_active.reset_mock()
    watcher.run_once()
    assert not repo.count_active.called  # still inside the wait: the system was not asked again

    repo.count_active.return_value = 0
    clock.now += 40.0
    watcher.run_once()
    assert sorted(ledger.rows) == [key("a.pdf"), key("b.pdf"), key("c.pdf")]


def test_the_admission_refusal_carries_its_own_wait() -> None:
    watcher, s3, _, clock, repo = make()
    repo.create_job.side_effect = AdmissionRefused("job_storage_full", "full", retry_after=60)
    s3.put(key(), b"x")
    settle(watcher, clock)

    watcher.run_once()
    clock.now += 59.0
    repo.create_job.reset_mock()
    watcher.run_once()
    assert not repo.create_job.called
    clock.now += 2.0
    watcher.run_once()
    assert repo.create_job.called


def test_a_database_error_records_nothing_and_the_object_is_tried_again() -> None:
    watcher, s3, ledger, clock, repo = make()
    good = repo.create_job.side_effect
    repo.create_job.side_effect = ConnectionError("lost")
    s3.put(key(), b"x")
    settle(watcher, clock)

    report = watcher.run_once()
    assert report.submitted == 0
    assert ledger.rows == {}

    repo.create_job.side_effect = good
    report = watcher.run_once()
    assert report.submitted == 1


def test_a_failing_store_read_does_not_stop_the_other_objects() -> None:
    watcher, s3, ledger, clock, _ = make()
    s3.put(key("a.pdf"), b"a")
    s3.put(key("b.pdf"), b"b")
    settle(watcher, clock)
    s3.get_error = ClientError({"Error": {"Code": "InternalError"}}, "GetObject")

    report = watcher.run_once()

    assert report.submitted == 0
    assert ledger.rows == {}
    s3.get_error = None
    assert watcher.run_once().submitted == 2


def test_empty_and_oversized_objects_are_refused_without_being_read() -> None:
    watcher, s3, ledger, clock, repo = make()
    s3.put(key("empty.pdf"), b"")
    s3.put(key("huge.pdf"), b"x" * (MAX_BYTES + 1))
    settle(watcher, clock)
    s3.get_error = ClientError(
        {"Error": {"Code": "InternalError"}}, "GetObject"
    )  # a read would fail

    report = watcher.run_once()

    assert report.rejected == 2
    assert not repo.create_job.called
    assert {s.status for s in ledger.rows.values()} == {"rejected"}


def test_a_rejected_object_is_not_judged_again_until_it_is_replaced() -> None:
    watcher, s3, ledger, clock, repo = make()
    s3.put(key(), b"")
    settle(watcher, clock)
    watcher.run_once()
    for _ in range(3):
        clock.now += 11.0
        assert watcher.run_once().rejected == 0

    s3.put(key(), b"now it has content", at=T0 + timedelta(seconds=30))
    clock.now += 1.0
    watcher.run_once()
    clock.now += 11.0
    watcher.run_once()

    assert repo.create_job.call_count == 1
    assert ledger.get(key()).status == "submitted"  # type: ignore[union-attr]


def test_pending_counts_only_what_is_not_recorded_yet() -> None:
    watcher, s3, _, clock, _ = make()
    s3.put(key("a.pdf"), b"a")
    s3.put(key("b.pdf"), b"b")
    assert watcher.run_once().pending == 2  # still settling
    clock.now += 11.0
    assert watcher.run_once().pending == 0


# ── the overlay ──────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def service() -> dict:
    return yaml.safe_load(OVERLAY.read_text())["services"]["folder-watcher"]


def test_the_overlay_mounts_no_host_folder_and_publishes_nothing(service: dict) -> None:
    assert "volumes" not in service
    assert "ports" not in service
    assert service["pull_policy"] == "never"
    assert service["read_only"] is True


def test_the_overlay_pins_auth_off_and_requires_only_the_keys_it_needs() -> None:
    text = OVERLAY.read_text()
    assert set(re.findall(r"\$\{([A-Z_]+):\?", text)) == {
        "POSTGRES_PASSWORD",
        "DOCUMENT_STORAGE_ACCESS_KEY",
        "DOCUMENT_STORAGE_SECRET_KEY",
    }
    env = yaml.safe_load(text)["services"]["folder-watcher"]["environment"]
    assert env["AUTH_ENABLED"] == "false"
    assert env["DOCUMENT_STORAGE_ENABLED"] == "true"


def test_the_overlay_waits_for_the_bucket_to_exist(service: dict) -> None:
    assert service["depends_on"]["storage-setup"]["condition"] == "service_completed_successfully"


def test_every_overlay_setting_exists_and_its_default_equals_the_applications(
    service: dict,
) -> None:
    fields = Settings.model_fields
    for name, value in service["environment"].items():
        if name in {"METRICS_PORT", "FOLDER_WATCH_HEALTH_FILE"}:
            continue
        assert name.lower() in fields, f"{name} is not a setting"
        default = re.fullmatch(r"\$\{[A-Z_]+:-(.*)\}", str(value))
        if default and default.group(1):
            assert str(fields[name.lower()].default) == default.group(1), name


def test_the_healthcheck_reads_the_file_the_watcher_writes(service: dict) -> None:
    from ai_engineer_lab.ingestion_watcher import watcher

    assert str(watcher.HEALTH_FILE) in " ".join(service["healthcheck"]["test"])


def test_the_default_prefix_matches_the_documented_layout() -> None:
    assert Settings.model_fields["folder_watch_prefix"].default == PREFIX
