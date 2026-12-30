"""What ``POST /rag/documents`` does, pinned before its body was shared with the background job.

The synchronous upload and the ingestion job must behave identically, so both are checked against this one
description: the same document, the same MLflow run, the same authorization grant, the same refusals.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import mlflow
import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from job_fakes import FakeRepository, make_job

import ai_engineer_lab.api.document_routes as document_routes
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    job_repository_dependency,
    settings_dependency,
    tenant_document_store_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.core.splitting import Splitting
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import ErrorClass, JobCancelled, PermanentError, classify
from ai_engineer_lab.jobs.states import JobState
from ai_engineer_lab.rag.tenant_store import IndexedDocument, TenantPgVectorStore
from ai_engineer_lab.rag.versioning import Change

pytestmark = pytest.mark.unit


def _docx(*paragraphs: str) -> bytes:
    import docx

    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


TEXT = _docx("Revenue grew in the third quarter.", "Costs were flat.", "Headcount rose by ten.")


class FakeEmbedder:
    pass


class FakeStore:
    def __init__(self) -> None:
        self.embedder = FakeEmbedder()
        self.indexed: list[dict] = []

    def find_by_filename(self, filename):
        return None  # every upload here is a new document; versioning has its own tests

    def find_unchanged(self, filename, content_sha256, splitting=None, **kwargs):
        self.unchanged_asked = (filename, content_sha256, splitting, kwargs)
        return None

    def find_duplicate(self, content_sha256, **kwargs):
        return None

    def index_document(self, **kwargs):
        self.indexed.append(kwargs)
        digest = hashlib.sha256(kwargs["content_sha256"].encode()).hexdigest()[:32]
        return IndexedDocument(
            document_id=digest,
            filename=kwargs["filename"],
            content_sha256=kwargs["content_sha256"],
            size_bytes=kwargs["size_bytes"],
            chunk_count=len(kwargs["chunks"]),
            created_by=kwargs["created_by"],
            created_at=datetime(2026, 10, 22, tzinfo=UTC),
            change=Change.CREATED,
            version=1,
        )


class Recorder:
    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.params: dict = {}
        self.metrics: dict = {}
        self.tags: dict = {}
        self.grants: list[tuple] = []
        self.workspaces: list[str] = []
        self.experiments: list[str] = []


def _patch_where_it_lives(monkeypatch, name: str, value) -> None:
    """Patch a name in whichever module uses it: the route today, the shared ingestion module after."""
    for module_name in ("ai_engineer_lab.api.document_routes", "ai_engineer_lab.rag.ingestion"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        if hasattr(module, name):
            monkeypatch.setattr(module, name, value)


@pytest.fixture
def rec(monkeypatch) -> Recorder:
    r = Recorder()

    @contextmanager
    def workspace(settings, tenant_id):
        r.workspaces.append(tenant_id)
        yield "ws-" + tenant_id

    @contextmanager
    def start_run(**kwargs):
        r.runs.append(kwargs)
        yield SimpleNamespace(info=SimpleNamespace(run_id="run-1"))

    def experiment_id(name):
        r.experiments.append(name)
        return "exp-1"

    _patch_where_it_lives(monkeypatch, "tenant_mlflow_workspace", workspace)
    _patch_where_it_lives(monkeypatch, "workspace_experiment_id", experiment_id)
    _patch_where_it_lives(
        monkeypatch, "grant_sync", lambda resource, user: r.grants.append((resource, user))
    )
    monkeypatch.setattr(mlflow, "start_run", start_run)
    monkeypatch.setattr(mlflow, "log_params", lambda values: r.params.update(values))
    monkeypatch.setattr(mlflow, "log_metrics", lambda values: r.metrics.update(values))
    monkeypatch.setattr(mlflow, "set_tag", lambda key, value: r.tags.__setitem__(key, value))
    monkeypatch.setattr(mlflow, "set_tags", lambda values: r.tags.update(values))
    return r


def upload(
    content: bytes,
    filename: str | None = "notes.docx",
    *,
    limit: int | None = None,
    store=None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
):
    settings = Settings(_env_file=None, **({"rag_max_file_bytes": limit} if limit else {}))
    store = store or FakeStore()
    response = document_routes.upload_document(
        request=SimpleNamespace(state=SimpleNamespace(user_id="u1"), headers={}),
        file=UploadFile(file=io.BytesIO(content), filename=filename),
        user=AuthenticatedUser("u1", "org_a", "admin"),
        tenant_id="org_a",
        store=store,
        settings=settings,
        blob_store=None,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    return response, store


def test_an_upload_indexes_the_document_for_the_callers_organization(rec) -> None:
    response, store = upload(TEXT)

    assert response.filename == "notes.docx" and response.created_by == "u1"
    assert response.content_sha256 == hashlib.sha256(TEXT).hexdigest()
    assert response.size_bytes == len(TEXT) and response.chunk_count >= 1
    assert response.mlflow_workspace == "ws-org_a"
    call = store.indexed[0]
    assert call["created_by"] == "u1" and call["size_bytes"] == len(TEXT)
    assert response.chunk_count == len(call["chunks"])


def test_the_path_is_stripped_from_the_filename(rec) -> None:
    response, _ = upload(TEXT, filename="../../etc/passwd.docx")

    assert response.filename == "passwd.docx"


def test_the_upload_is_tracked_in_a_run_in_the_tenant_workspace(rec) -> None:
    response, _ = upload(TEXT)

    assert rec.workspaces == ["org_a"]
    assert len(rec.experiments) == 1
    assert rec.runs == [{"experiment_id": "exp-1", "run_name": "document-upload"}]
    assert rec.params == {
        "file_type": "docx",
        "chunk_strategy": "paragraph",
        "chunk_size": 1200,  # the server's default, since this upload chose none: the run says how its passages were cut
        "chunk_overlap": 150,
        "embedding": "FakeEmbedder",
    }
    assert set(rec.metrics) == {
        "file_bytes", "extracted_sections", "chunk_count", "chunks_reused", "chunks_embedded",
    }  # fmt: skip
    assert rec.metrics["file_bytes"] == float(len(TEXT))
    assert rec.metrics["chunk_count"] == float(response.chunk_count)
    assert rec.tags == {
        "document_id": response.document_id,
        # Which version this run indexed, and exactly which bytes: an answer can be traced back to it.
        "document_version": "1",
        "document_change": "created",
        "content_sha256": hashlib.sha256(TEXT).hexdigest(),
        "published": "true",
        "uploaded_by_role": "admin",
    }


def test_the_uploader_becomes_the_owner_in_the_authorization_seam(rec) -> None:
    response, _ = upload(TEXT)

    ((resource, owner),) = rec.grants
    assert owner == "u1"
    assert (resource.type.value, resource.tenant_id, resource.owner_id) == (
        "document",
        "org_a",
        "u1",
    )
    assert resource.id == response.document_id


def test_a_file_over_the_limit_is_413_and_nothing_is_started(rec) -> None:
    with pytest.raises(HTTPException) as caught:
        upload(b"x" * 1025, limit=1024)

    assert caught.value.status_code == 413 and "1,024-byte upload limit" in caught.value.detail
    assert rec.runs == [] and rec.grants == []


def test_a_missing_filename_is_422(rec) -> None:
    with pytest.raises(HTTPException) as caught:
        upload(TEXT, filename="")

    assert caught.value.status_code == 422 and rec.runs == []


def test_a_file_that_cannot_be_read_is_422_before_any_run_or_index(rec) -> None:
    store = FakeStore()
    with pytest.raises(HTTPException) as caught:
        upload(b"this is not a pdf", filename="broken.pdf", store=store)

    assert caught.value.status_code == 422
    assert store.indexed == [] and rec.runs == [] and rec.workspaces == [] and rec.grants == []


def test_an_unsupported_type_is_422(rec) -> None:
    with pytest.raises(HTTPException) as caught:
        upload(b"MZ\x90\x00", filename="tool.exe")

    assert caught.value.status_code == 422 and rec.runs == []


# ═══ the same bytes again: recognised by their hash, and nothing is processed ═══════════════════════════
#
# A duplicate is turned away before it is queued, read, embedded or stored. Each of those costs something (a worker's
# time, a paid embedding call per chunk, object storage, rows every search must scan) and none of it adds anything.


def _held(filename="handbook.docx", *, change=Change.CREATED, version=1) -> IndexedDocument:
    """A document already in the index, holding exactly the bytes of ``TEXT``."""
    return IndexedDocument(
        document_id="d-held",
        filename=filename,
        content_sha256=hashlib.sha256(TEXT).hexdigest(),
        size_bytes=len(TEXT),
        chunk_count=3,
        created_by="alice",
        created_at=datetime(2026, 10, 22, tzinfo=UTC),
        change=change,
        version=version,
    )


class HoldingStore(FakeStore):
    """A store that already has these bytes: under another name (``twin``) or under this one (``current``)."""

    def __init__(self, *, twin=None, current=None) -> None:
        super().__init__()
        self.twin, self.current = twin, current
        self.asked: list[tuple] = []

    def find_unchanged(self, filename, content_sha256, splitting=None, **kwargs):
        self.unchanged_asked = (filename, content_sha256, splitting, kwargs)
        return self.current

    def find_duplicate(self, content_sha256, **kwargs):
        self.asked.append((content_sha256, kwargs))
        return self.twin


@pytest.fixture
def nothing_is_read(monkeypatch):
    """Fails the test if anything is parsed: the whole point is that a duplicate is never read."""

    def boom(*args, **kwargs):
        raise AssertionError("a duplicate must not be read")

    _patch_where_it_lives(monkeypatch, "extract_documents", boom)


def test_the_same_content_under_another_name_is_refused_and_nothing_is_processed(
    rec, nothing_is_read
) -> None:
    store = HoldingStore(twin=_held())

    with pytest.raises(HTTPException) as caught:
        upload(TEXT, filename="copy.docx", store=store)

    assert caught.value.status_code == 409
    assert "\u201chandbook.docx\u201d" in caught.value.detail and "not processed again" in caught.value.detail
    assert store.indexed == [] and rec.runs == [] and rec.workspaces == [] and rec.grants == []
    assert store.asked == [(hashlib.sha256(TEXT).hexdigest(), {"filename": "copy.docx", "collection_id": None})]


def test_the_same_name_and_bytes_is_answered_as_unchanged_and_nothing_is_processed(
    rec, nothing_is_read
) -> None:
    store = HoldingStore(current=_held("report.docx", change=Change.UNCHANGED, version=3))

    response, _ = upload(TEXT, filename="report.docx", store=store)

    assert response.status_code == 200  # nothing was created
    body = json.loads(response.body)
    assert (body["filename"], body["change"], body["version"]) == ("report.docx", "unchanged", 3)
    assert store.indexed == [] and store.asked == [] and rec.runs == [] and rec.grants == []


def test_other_content_is_not_held_back(rec) -> None:
    store = HoldingStore()

    response, _ = upload(TEXT, filename="new.docx", store=store)

    assert response.filename == "new.docx" and len(store.indexed) == 1


def test_a_duplicate_is_turned_away_before_it_is_queued(client, rec, nothing_is_read) -> None:
    store = HoldingStore(twin=_held())
    app.dependency_overrides[tenant_document_store_dependency] = lambda: store

    response = post(client, name="copy.docx")

    assert response.status_code == 409 and "handbook.docx" in response.json()["detail"]
    # Not stored as a job's blob, not given a worker.
    assert client.repo.created == [] and store.indexed == []


def test_the_same_file_again_is_not_queued_either(client, rec, nothing_is_read) -> None:
    store = HoldingStore(current=_held("report.docx", change=Change.UNCHANGED, version=2))
    app.dependency_overrides[tenant_document_store_dependency] = lambda: store

    response = post(client)

    assert response.status_code == 200 and response.json()["change"] == "unchanged"
    assert "preference-applied" not in response.headers  # no job to follow
    assert client.repo.created == []


def test_a_copy_that_slips_past_the_request_still_fails_the_job_at_once_and_unprocessed(
    worker_side, rec, nothing_is_read
) -> None:
    # Indexed by someone else after the request's check, or dropped in the watch folder: the worker looks again.
    worker_side.store.find_duplicate = lambda content_sha256, **kwargs: _held()

    with pytest.raises(PermanentError) as caught:
        run_job(worker_side, filename="copy.docx")

    assert caught.value.code == "duplicate_content" and "handbook.docx" in caught.value.safe_message
    assert worker_side.store.indexed == [] and rec.grants == []
    assert worker_side.repo.progress_calls == []  # not even "extracting" was reported


def test_the_same_file_again_succeeds_the_job_without_reading_or_embedding_it(
    worker_side, rec, nothing_is_read
) -> None:
    worker_side.store.find_unchanged = lambda filename, content_sha256, *args, **kwargs: _held(
        "report.docx", change=Change.UNCHANGED, version=4
    )

    _, result = run_job(worker_side)

    assert (result["change"], result["version"]) == ("unchanged", 4)
    assert worker_side.store.indexed == []
    assert "extracted_sections" not in rec.metrics  # nothing was extracted, so none is claimed


# ═══ the same upload, as a background job ═══════════════════════════════════════════════════════════════
#
# `Prefer: respond-async` turns the request into "accept it now, index it later". Without the header, or with
# jobs switched off, the behaviour above is exactly what happens.

ASYNC = {"Prefer": "respond-async"}
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
def client(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    repo = FakeRepository()
    store = FakeStore()
    state = SimpleNamespace(repo=repo, store=store)
    state.settings = get_settings().model_copy(update={"jobs_enabled": True})
    app.dependency_overrides[current_user] = lambda: AuthenticatedUser("u1", "org_a", "admin")
    app.dependency_overrides[tenant_id_dependency] = lambda: "org_a"
    app.dependency_overrides[tenant_document_store_dependency] = lambda: store
    app.dependency_overrides[job_repository_dependency] = lambda: repo
    app.dependency_overrides[settings_dependency] = lambda: state.settings
    state.http = TestClient(app)
    yield state
    app.dependency_overrides.clear()


def post(state, content=TEXT, name="report.docx", headers=ASYNC, data=None):
    return state.http.post(
        "/rag/documents", files={"file": (name, content, DOCX)}, headers=headers, data=data
    )


def test_asking_to_respond_async_queues_the_file_and_does_no_work_in_the_request(
    client, rec
) -> None:
    response = post(client)

    assert response.status_code == 202
    assert response.headers["preference-applied"] == "respond-async"
    job = response.json()
    assert response.headers["location"] == f"/jobs/{job['job_id']}"
    assert job["type"] == "ingest.document" and job["state"] == "PENDING"
    assert client.store.indexed == [] and rec.runs == [] and rec.grants == []
    made = client.repo.created[0]
    assert (made["tenant_id"], made["created_by"], made["job_type"]) == (
        "org_a",
        "dev-user",
        "ingest.document",
    )
    assert made["lane"] == "ingest.fast" and made["blob"] == TEXT
    assert (
        made["payload"]
        == {
            "title": "report.docx",
            "filename": "report.docx",
            "content_sha256": hashlib.sha256(TEXT).hexdigest(),
            "size_bytes": len(TEXT),
            "uploaded_by_role": "admin",  # the worker has no session: the role it records comes from here
        }
    )
    assert made["correlation_id"], "the request id must reach the job"


def test_without_the_header_the_upload_is_synchronous_and_creates_no_job(client, rec) -> None:
    response = post(client, headers={})

    assert response.status_code == 201 and response.json()["filename"] == "report.docx"
    assert client.repo.created == [] and len(client.store.indexed) == 1


@pytest.mark.parametrize("prefer", ["return=minimal", "wait=10", "respond-sync", ""])
def test_other_preferences_do_not_make_an_upload_asynchronous(client, rec, prefer) -> None:
    assert post(client, headers={"Prefer": prefer}).status_code == 201


@pytest.mark.parametrize(
    "prefer",
    ["respond-async", "RESPOND-ASYNC", "return=minimal, respond-async", "respond-async; wait=5"],
)
def test_the_header_is_read_as_a_list_of_preferences(client, rec, prefer) -> None:
    assert post(client, headers={"Prefer": prefer}).status_code == 202


def test_with_jobs_switched_off_the_preference_is_ignored_and_the_upload_works_as_before(
    client, rec
) -> None:
    client.settings = client.settings.model_copy(update={"jobs_enabled": False})

    response = post(client)

    assert response.status_code == 201 and client.repo.created == []


def test_a_large_file_goes_to_the_bulk_lane_so_it_cannot_delay_small_ones(client, rec) -> None:
    small = _docx("tiny")
    big = _docx(
        *[f"Paragraph {i}: " + "words that make the document larger. " * 40 for i in range(80)]
    )
    client.settings = client.settings.model_copy(
        update={"jobs_fast_lane_max_bytes": (len(small) + len(big)) // 2}
    )

    post(client, content=big, name="big.docx")
    post(client, content=small, name="tiny.docx")

    assert [c["lane"] for c in client.repo.created] == ["ingest.bulk", "ingest.fast"]


def test_a_file_no_worker_could_read_is_refused_at_once_not_queued_to_fail(client, rec) -> None:
    unsupported = post(client, content=b"MZ\x90", name="tool.exe")
    empty = post(client, content=b"", name="empty.docx")

    assert unsupported.status_code == 422 and "supported formats" in unsupported.json()["detail"]
    assert empty.status_code == 422 and "empty" in empty.json()["detail"]
    assert client.repo.created == []


def test_the_size_limit_still_applies_to_asynchronous_uploads(client, rec) -> None:
    client.settings = client.settings.model_copy(update={"rag_max_file_bytes": 1024})

    response = post(client, content=b"x" * 1025)

    assert response.status_code == 413 and client.repo.created == []


def test_uploading_the_same_file_twice_while_it_is_queued_returns_the_same_job(client, rec) -> None:
    first = post(client)
    second = post(client)
    renamed = post(client, name="copy.docx")

    assert first.status_code == 202 and second.status_code == 200
    assert second.json()["job_id"] == first.json()["job_id"]
    assert second.headers["idempotent-replay"] == "true"
    assert renamed.status_code == 202 and renamed.json()["job_id"] != first.json()["job_id"]


def test_a_tenant_with_too_many_unfinished_jobs_is_asked_to_wait(client, rec) -> None:
    for _ in range(client.settings.jobs_max_active_per_tenant):
        client.repo.add(state=JobState.RUNNING)

    response = post(client)

    assert response.status_code == 429 and response.headers["retry-after"] == "30"
    assert client.repo.created == []


def test_a_database_outage_is_a_503_with_a_retry_hint(client, rec) -> None:
    import psycopg

    client.repo.fail_with = psycopg.OperationalError("connection refused")

    response = post(client)

    assert response.status_code == 503 and response.headers["retry-after"] == "5"
    assert "connection refused" not in response.text


# ── the handler that runs the job ────────────────────────────────────────────


@pytest.fixture
def worker_side(rec, monkeypatch):
    import ai_engineer_lab.jobs.handlers.ingest as handler

    store = FakeStore()

    @contextmanager
    def open_store(embedder, tenant_id):
        store.tenant_id = tenant_id
        yield store

    monkeypatch.setattr(handler, "postgres_tenant_vector_store", open_store)
    monkeypatch.setattr(handler, "get_settings", lambda: Settings(_env_file=None))
    repo = FakeRepository()
    return SimpleNamespace(handler=handler, store=store, repo=repo)


def run_job(
    side, content=TEXT, *, filename="report.docx", payload_overrides=None, job_overrides=None
):
    sha = hashlib.sha256(content).hexdigest()
    job = make_job(
        job_type="ingest.document",
        state=JobState.RUNNING,
        attempt=2,
        correlation_id="req-42",
        created_by="u1",
        payload={
            "filename": filename,
            "content_sha256": sha,
            "size_bytes": len(content),
            **(payload_overrides or {}),
        },
        **(job_overrides or {}),
    )
    side.repo.jobs[job.job_id] = job
    side.repo.blobs[job.job_id] = content
    ctx = JobContext(job, side.repo, min_progress_interval=0)
    return ctx, side.handler.ingest(ctx)


def test_the_job_indexes_exactly_what_the_synchronous_upload_would_have(worker_side, rec) -> None:
    sync_response, sync_store = upload(TEXT, filename="report.docx")
    rec.runs.clear()

    _, result = run_job(worker_side)

    background = worker_side.store.indexed[0]
    assert background["filename"] == sync_store.indexed[0]["filename"]
    assert background["content_sha256"] == sync_store.indexed[0]["content_sha256"]
    assert [c.text for c in background["chunks"]] == [
        c.text for c in sync_store.indexed[0]["chunks"]
    ]
    assert background["created_by"] == "u1"
    assert result["chunk_count"] == sync_response.chunk_count
    assert result["document_id"] == sync_response.document_id
    assert worker_side.store.tenant_id == "org_a"  # the tenant is the job's, never a payload field


def test_the_job_reports_each_stage_and_tags_the_mlflow_run_with_the_job(worker_side, rec) -> None:
    run_job(worker_side)

    stages = [c["stage"] for c in worker_side.repo.progress_calls]
    assert stages == ["extracting", "chunking", "indexing"]
    assert (
        rec.tags["job_id"]
        and rec.tags["job_attempt"] == "2"
        and rec.tags["correlation_id"] == "req-42"
    )
    assert "document_id" in rec.tags


def test_an_owner_is_recorded_in_the_seam_for_the_creator_not_the_worker(worker_side, rec) -> None:
    run_job(worker_side)

    ((resource, owner),) = rec.grants
    assert owner == "u1" and resource.owner_id == "u1" and resource.tenant_id == "org_a"


def test_a_file_that_cannot_be_read_fails_the_job_permanently_with_a_message_for_the_user(
    worker_side, rec
) -> None:
    with pytest.raises(Exception) as caught:
        run_job(worker_side, b"not really a pdf", filename="scan.pdf")

    error = classify(caught.value)
    assert error.error_class is ErrorClass.PERMANENT and error.code == "document_unreadable"
    assert worker_side.store.indexed == [] and rec.grants == []


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ("missing", "file_missing"),
        ("corrupt", "file_corrupt"),
    ],
)
def test_a_missing_or_altered_stored_file_is_never_indexed(worker_side, rec, setup, code) -> None:
    job = make_job(
        job_type="ingest.document",
        state=JobState.RUNNING,
        payload={"filename": "a.docx", "content_sha256": hashlib.sha256(TEXT).hexdigest()},
    )
    worker_side.repo.jobs[job.job_id] = job
    if setup == "corrupt":
        worker_side.repo.blobs[job.job_id] = TEXT + b"tampered"

    with pytest.raises(PermanentError) as caught:
        worker_side.handler.ingest(JobContext(job, worker_side.repo))

    assert caught.value.code == code and worker_side.store.indexed == []


def test_a_cancel_request_stops_the_job_before_anything_is_written(worker_side, rec) -> None:
    job = make_job(
        job_type="ingest.document", state=JobState.RUNNING, payload={"filename": "a.docx"}
    )
    worker_side.repo.blobs[job.job_id] = TEXT
    ctx = JobContext(job, worker_side.repo, min_progress_interval=0)
    ctx.cancel.set()

    with pytest.raises(JobCancelled):
        worker_side.handler.ingest(ctx)

    assert worker_side.store.indexed == [] and rec.runs == []


def test_a_deleted_experiment_fails_closed_and_a_database_outage_is_retried(
    worker_side, rec, monkeypatch
) -> None:
    import psycopg

    from ai_engineer_lab.api.errors import ExperimentUnavailableError

    def deleted(name):
        raise ExperimentUnavailableError(name)

    _patch_where_it_lives(monkeypatch, "workspace_experiment_id", deleted)
    with pytest.raises(ExperimentUnavailableError) as caught:
        run_job(worker_side)
    assert classify(caught.value).error_class is ErrorClass.PERMANENT

    _patch_where_it_lives(monkeypatch, "workspace_experiment_id", lambda name: "exp-1")
    worker_side.store.index_document = lambda **kw: (_ for _ in ()).throw(
        psycopg.OperationalError("down")
    )
    with pytest.raises(psycopg.OperationalError) as caught:
        run_job(worker_side)
    assert classify(caught.value).error_class is ErrorClass.TRANSIENT


def test_running_the_job_twice_leaves_one_document_and_one_owner(worker_side, rec) -> None:
    """A retry after a crash, or an administrator's replay, is harmless: same content, same document."""
    _, first = run_job(worker_side)
    _, second = run_job(worker_side)

    assert first["document_id"] == second["document_id"]
    assert {i["content_sha256"] for i in worker_side.store.indexed} == {
        hashlib.sha256(TEXT).hexdigest()
    }


def test_a_tenant_or_owner_smuggled_into_the_payload_changes_nothing(worker_side, rec) -> None:
    """Identity comes from the job row, which only the API writes from the verified session."""
    run_job(
        worker_side,
        payload_overrides={"tenant_id": "org_evil", "created_by": "mallory", "user_id": "mallory"},
    )

    assert worker_side.store.tenant_id == "org_a"
    ((resource, owner),) = rec.grants
    assert (resource.tenant_id, owner) == ("org_a", "u1")
    assert rec.workspaces == ["org_a"]


def test_a_member_cannot_upload_without_a_workspace_collection() -> None:
    """Documents belong to a workspace: with no collection (the default) only an administrator may upload."""
    with pytest.raises(HTTPException) as refused:
        document_routes.upload_document(
            request=SimpleNamespace(state=SimpleNamespace(user_id="u1"), headers={}),
            file=UploadFile(file=io.BytesIO(TEXT), filename="notes.docx"),
            user=AuthenticatedUser("u1", "org_a", "member"),
            tenant_id="org_a",
            store=FakeStore(),
            settings=Settings(_env_file=None),
            blob_store=None,
        )
    assert refused.value.status_code == 403 and "workspace" in refused.value.detail


# ── how a person chooses to split a document (core/splitting.py) ────────────────────────────────────────────────────────────

LONG = _docx(*[f"Paragraph {n}: " + ("word " * 40).strip() for n in range(30)])  # about 6,000 characters in 30 paragraphs


def test_a_person_may_choose_how_the_document_is_split(rec) -> None:
    short, short_store = upload(LONG, chunk_size=400, chunk_overlap=40)
    long, long_store = upload(LONG, chunk_size=3000, chunk_overlap=300)

    assert short.chunk_count > long.chunk_count
    assert all(len(chunk.text) <= 400 for chunk in short_store.indexed[0]["chunks"])
    # What was chosen is what the version records, so a re-upload can tell it from another cut.
    assert short_store.indexed[0]["splitting"] == Splitting(400, 40)
    assert long_store.indexed[0]["splitting"] == Splitting(3000, 300)


def test_without_a_choice_the_servers_default_applies_and_is_recorded(rec) -> None:
    _, store = upload(LONG)

    assert store.indexed[0]["splitting"] == Splitting(1200, 150)
    assert store.indexed[0]["assumed_splitting"] == Splitting(1200, 150)
    assert (rec.params["chunk_size"], rec.params["chunk_overlap"]) == (1200, 150)


def test_a_choice_is_recorded_in_the_mlflow_run(rec) -> None:
    upload(LONG, chunk_size=500, chunk_overlap=50)

    assert (rec.params["chunk_size"], rec.params["chunk_overlap"]) == (500, 50)


@pytest.mark.parametrize(
    ("size", "overlap", "says"),
    [
        (100, 0, "between 200 and 4,000"),  # too short to mean anything
        (5000, 0, "between 200 and 4,000"),  # longer than any source recommends
        (1000, 300, "at most 25%"),  # 30% of the passage is repeated
        (1000, 1000, "at most 25%"),  # the whole passage repeated: no progress along the text
        (1000, -1, "negative"),
    ],
)
def test_a_choice_that_breaks_the_rules_is_422_with_the_reason_and_nothing_is_read(
    rec, nothing_is_read, size, overlap, says
) -> None:
    store = FakeStore()
    with pytest.raises(HTTPException) as refused:
        upload(LONG, store=store, chunk_size=size, chunk_overlap=overlap)

    assert refused.value.status_code == 422 and says in refused.value.detail
    assert store.indexed == [] and rec.runs == []


@pytest.mark.parametrize("given", [{"chunk_size": 500}, {"chunk_overlap": 50}])
def test_half_a_choice_is_refused_rather_than_guessed(rec, given) -> None:
    with pytest.raises(HTTPException) as refused:
        upload(LONG, **given)

    assert refused.value.status_code == 422 and "both" in refused.value.detail.lower()


def test_the_edge_of_the_rules_is_allowed(rec) -> None:
    for size, overlap in ((200, 0), (200, 50), (4000, 1000), (1200, 150)):
        _, store = upload(LONG, chunk_size=size, chunk_overlap=overlap)
        assert store.indexed[0]["splitting"] == Splitting(size, overlap)


def test_the_unchanged_check_is_asked_with_the_splitting_and_the_servers_default(rec) -> None:
    store = HoldingStore()
    upload(TEXT, store=store, chunk_size=600, chunk_overlap=60)

    _, _, splitting, kwargs = store.unchanged_asked
    assert splitting == Splitting(600, 60)
    assert kwargs == {"assumed": Splitting(1200, 150)}  # what a version with no recorded splitting is taken to have


def test_an_upload_with_no_choice_is_asked_about_as_the_default(rec) -> None:
    store = HoldingStore()
    upload(TEXT, store=store)

    assert store.unchanged_asked[2] == Splitting(1200, 150)


def test_the_choice_is_refused_over_http_with_the_reason(client, rec) -> None:
    response = post(client, headers={}, data={"chunk_size": "1000", "chunk_overlap": "400"})

    assert response.status_code == 422
    assert "at most 25%" in response.json()["detail"] and "300 characters" in response.json()["detail"]
    assert client.store.indexed == []


def test_a_chosen_splitting_travels_with_the_queued_job(client, rec) -> None:
    response = post(client, data={"chunk_size": "600", "chunk_overlap": "60"})

    assert response.status_code == 202
    assert client.repo.created[0]["payload"]["splitting"] == {"chunk_size": 600, "chunk_overlap": 60}


def test_the_same_file_cut_another_way_is_another_job_and_the_same_cut_is_the_same_job(client, rec) -> None:
    first = post(client, data={"chunk_size": "600", "chunk_overlap": "60"})
    again = post(client, data={"chunk_size": "600", "chunk_overlap": "60"})
    other = post(client, data={"chunk_size": "300", "chunk_overlap": "30"})
    default = post(client)

    assert again.status_code == 200 and again.json()["job_id"] == first.json()["job_id"]
    assert other.status_code == 202 and other.json()["job_id"] != first.json()["job_id"]
    assert default.status_code == 202 and default.json()["job_id"] not in (first.json()["job_id"], other.json()["job_id"])


def test_the_job_applies_the_splitting_it_carries(worker_side, rec) -> None:
    run_job(worker_side, LONG, payload_overrides={"splitting": {"chunk_size": 400, "chunk_overlap": 40}})

    call = worker_side.store.indexed[0]
    assert call["splitting"] == Splitting(400, 40)
    assert all(len(chunk.text) <= 400 for chunk in call["chunks"])


def test_a_job_with_no_splitting_uses_the_default(worker_side, rec) -> None:
    run_job(worker_side, LONG)

    assert worker_side.store.indexed[0]["splitting"] == Splitting(1200, 150)


@pytest.mark.parametrize(
    "bad",
    [
        {"chunk_size": 100, "chunk_overlap": 0},
        {"chunk_size": 1000, "chunk_overlap": 900},
        {"chunk_size": "600", "chunk_overlap": 60},
        {"chunk_size": True, "chunk_overlap": 0},
        {"chunk_size": 600},
        "600/60",
    ],
)
def test_a_job_carrying_an_unreadable_or_forbidden_splitting_fails_at_once_and_unread(
    worker_side, rec, nothing_is_read, bad
) -> None:
    with pytest.raises(PermanentError) as failed:
        run_job(worker_side, LONG, payload_overrides={"splitting": bad})

    assert failed.value.code == "invalid_splitting"
    assert worker_side.store.indexed == []


def _store_whose_latest_version_is(latest) -> TenantPgVectorStore:
    store = object.__new__(TenantPgVectorStore)
    store.latest_version = lambda document_id: latest  # type: ignore[method-assign]
    return store


def _version(*, sha="a" * 64, state="published", size=None, overlap=None, number=3):
    return SimpleNamespace(
        content_sha256=sha, state=state, chunk_size=size, chunk_overlap=overlap, version=number
    )


DOCUMENT = IndexedDocument(
    document_id="d1",
    filename="report.docx",
    content_sha256="a" * 64,
    size_bytes=10,
    chunk_count=2,
    created_by="u1",
    created_at=datetime(2026, 12, 7, tzinfo=UTC),
)
DEFAULT = Splitting(1200, 150)


def test_the_same_bytes_cut_the_same_way_change_nothing() -> None:
    store = _store_whose_latest_version_is(_version(size=600, overlap=60))

    found = store._unchanged(DOCUMENT, "a" * 64, Splitting(600, 60), DEFAULT)

    assert found is not None and (found.change, found.version) == (Change.UNCHANGED, 3)


def test_the_same_bytes_cut_another_way_are_a_new_version_not_unchanged() -> None:
    store = _store_whose_latest_version_is(_version(size=600, overlap=60))

    assert store._unchanged(DOCUMENT, "a" * 64, Splitting(300, 30), DEFAULT) is None
    assert store._unchanged(DOCUMENT, "a" * 64, Splitting(600, 0), DEFAULT) is None  # the overlap alone differs


def test_with_no_splitting_asked_only_the_bytes_count() -> None:
    store = _store_whose_latest_version_is(_version(size=600, overlap=60))

    assert store._unchanged(DOCUMENT, "a" * 64) is not None


def test_different_bytes_are_never_unchanged() -> None:
    store = _store_whose_latest_version_is(_version(size=600, overlap=60))

    assert store._unchanged(DOCUMENT, "b" * 64, Splitting(600, 60), DEFAULT) is None


def test_a_version_with_no_recorded_splitting_was_cut_with_the_default() -> None:
    old = _store_whose_latest_version_is(_version())  # written before a person could choose

    assert old._unchanged(DOCUMENT, "a" * 64, DEFAULT, DEFAULT) is not None  # the same file again: still "already indexed"
    assert old._unchanged(DOCUMENT, "a" * 64, Splitting(600, 60), DEFAULT) is None  # another cut: re-split it


def test_a_version_with_no_recorded_splitting_matches_when_nothing_is_known_to_differ() -> None:
    old = _store_whose_latest_version_is(_version())

    assert old._unchanged(DOCUMENT, "a" * 64, Splitting(600, 60)) is not None  # no default to compare with


@pytest.mark.parametrize("state", ["discarded", "withdrawn"])
def test_a_version_that_is_not_in_play_is_never_unchanged(state) -> None:
    store = _store_whose_latest_version_is(_version(state=state, size=600, overlap=60))

    assert store._unchanged(DOCUMENT, "a" * 64, Splitting(600, 60), DEFAULT) is None
