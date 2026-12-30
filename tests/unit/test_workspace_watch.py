"""A workspace's folders in the document bucket: where originals go, and how a watched file finds its collection.

Fakes for the store, the blob store and MLflow; the real routes and database are in tests/integration.
"""

from __future__ import annotations

import contextlib
import hashlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from job_fakes import make_job

from ai_engineer_lab.jobs.errors import PermanentError
from ai_engineer_lab.jobs.handlers import ingest as ingest_handler
from ai_engineer_lab.rag import ingestion, workspace_folders
from ai_engineer_lab.rag.tenant_store import (
    Collection,
    CollectionNotFound,
    Project,
    ProjectNotFound,
    watch_collection_name,
)

pytestmark = pytest.mark.unit

TENANT = "org_a"


def test_the_folders_of_a_workspace() -> None:
    assert workspace_folders.workspace_prefix(TENANT, "p1") == "workspaces/org_a/p1"
    assert workspace_folders.uploads_folder(TENANT, "p1") == "workspaces/org_a/p1/uploads"
    assert workspace_folders.watch_folder(TENANT, "p1") == "workspaces/org_a/p1/watch"
    assert (
        workspace_folders.watch_originals_folder(TENANT, "p1")
        == "workspaces/org_a/p1/watch/.originals"
    )


def test_a_watch_collection_is_named_after_its_workspace() -> None:
    assert watch_collection_name("Finance") == "Watched files - Finance"
    assert len(watch_collection_name("x" * 80)) == 80


class FakeStore:
    def __init__(
        self, collections: dict[str, str | None], projects: dict[str, Project] | None = None
    ):
        self.collections = (
            collections  # collection id -> its workspace (None: under the organization)
        )
        self.projects = projects or {}

    def get_collection(self, collection_id: str) -> Collection:
        if collection_id not in self.collections:
            raise CollectionNotFound(collection_id)
        project = self.collections[collection_id]
        return Collection(
            collection_id,
            "x",
            "restricted",
            parent_type="project" if project else None,
            parent_id=project,
        )

    def get_project(self, project_id: str) -> Project:
        if project_id not in self.projects:
            raise ProjectNotFound(project_id)
        return self.projects[project_id]


@pytest.mark.parametrize(
    "collection, origin, expected",
    [
        ("c1", "upload", "workspaces/org_a/p1/uploads"),
        ("c1", "watch", "workspaces/org_a/p1/watch/.originals"),
        ("legacy", "upload", None),  # directly under the organization: the legacy key
        ("general", "upload", None),
        (None, "upload", None),
    ],
)
def test_the_folder_of_an_original_follows_its_collections_workspace(
    collection: str | None, origin: str, expected: str | None
) -> None:
    store = FakeStore({"c1": "p1", "legacy": None})
    assert ingestion._original_folder(store, TENANT, collection, origin) == expected  # type: ignore[arg-type]


def test_an_unknown_collection_is_refused_before_anything_is_stored() -> None:
    with pytest.raises(CollectionNotFound):
        ingestion._original_folder(FakeStore({}), TENANT, "gone", "upload")  # type: ignore[arg-type]


class RecordingBlobs:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []

    def put(self, **kwargs: Any) -> str:
        self.puts.append(kwargs)
        folder = kwargs.get("folder")
        return f"{folder}/{kwargs['content_sha256']}/{kwargs['filename']}" if folder else "legacy"


class IndexingStore(FakeStore):
    embedder = object()

    def find_unchanged(self, filename: str, sha: str, splitting: Any = None, **kwargs: Any) -> None:
        return None

    def find_duplicate(self, sha: str, **kwargs: Any) -> None:
        return None

    def index_document(self, **kwargs: Any) -> Any:
        self.indexed = kwargs
        return SimpleNamespace(
            document_id="d1",
            change="created",
            chunk_count=0,
            chunks_reused=0,
            chunks_embedded=0,
            version=1,
            published_version=1,
            created_by=kwargs["created_by"],
        )


@pytest.fixture
def light_ingestion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ingestion without the document parser, MLflow or the authorization seam."""
    monkeypatch.setattr(ingestion, "extract_documents", lambda *a, **k: [])
    monkeypatch.setattr(ingestion, "chunk_document", lambda *a, **k: [])
    monkeypatch.setattr(ingestion, "page_count", lambda *_: None)
    monkeypatch.setattr(ingestion, "grant_sync", lambda *a, **k: None)
    monkeypatch.setattr(ingestion, "mlflow", MagicMock())
    monkeypatch.setattr(ingestion, "workspace_experiment_id", lambda *_: "1")

    @contextlib.contextmanager
    def tracked(*_a: Any, **_k: Any):
        yield "ws"

    monkeypatch.setattr(ingestion, "tenant_mlflow_workspace", tracked)


@pytest.mark.parametrize(
    "origin, folder",
    [("upload", "workspaces/org_a/p1/uploads"), ("watch", "workspaces/org_a/p1/watch/.originals")],
)
def test_ingestion_keeps_the_original_in_the_workspace_folder_for_its_origin(
    light_ingestion: None, origin: str, folder: str
) -> None:
    blobs = RecordingBlobs()
    store = IndexingStore({"c1": "p1"})
    ingestion.ingest_document(
        settings=SimpleNamespace(
            rag_max_extracted_chars=1000,
            rag_chunk_size=100,
            rag_chunk_overlap=0,
            rag_auto_publish=True,
        ),  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        tenant_id=TENANT,
        user_id="u",
        filename="fees.pdf",
        content=b"%PDF fees",
        blob_store=blobs,  # type: ignore[arg-type]
        collection_id="c1",
        origin=origin,
    )
    sha = hashlib.sha256(b"%PDF fees").hexdigest()
    assert blobs.puts[0]["folder"] == folder and blobs.puts[0]["filename"] == "fees.pdf"
    assert store.indexed["blob_key"] == f"{folder}/{sha}/fees.pdf"


def test_ingestion_outside_a_workspace_keeps_the_legacy_key(light_ingestion: None) -> None:
    blobs = RecordingBlobs()
    store = IndexingStore({})
    ingestion.ingest_document(
        settings=SimpleNamespace(
            rag_max_extracted_chars=1000,
            rag_chunk_size=100,
            rag_chunk_overlap=0,
            rag_auto_publish=True,
        ),  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        tenant_id=TENANT,
        user_id="u",
        filename="fees.pdf",
        content=b"%PDF fees",
        blob_store=blobs,  # type: ignore[arg-type]
    )
    assert blobs.puts[0]["folder"] is None and store.indexed["blob_key"] == "legacy"


# ── the job handler ──────────────────────────────────────────────────────────


def run_handler(monkeypatch: pytest.MonkeyPatch, store: FakeStore, payload: dict[str, Any]) -> dict:
    seen: dict[str, Any] = {}

    @contextlib.contextmanager
    def opened(*_a: Any, **_k: Any):
        yield store

    def fake_ingest(**kwargs: Any) -> tuple[Any, str]:
        seen.update(kwargs)
        return (
            SimpleNamespace(
                document_id="d1",
                filename="a.pdf",
                chunk_count=1,
                size_bytes=1,
                version=1,
                change="created",
                published_version=1,
                chunks_reused=0,
                chunks_embedded=1,
            ),
            "ws",
        )

    monkeypatch.setattr(ingest_handler, "postgres_tenant_vector_store", opened)
    monkeypatch.setattr(ingest_handler, "ingest_document", fake_ingest)
    monkeypatch.setattr(ingest_handler, "default_blob_store", lambda: None)
    monkeypatch.setattr(ingest_handler, "get_settings", lambda: SimpleNamespace())
    content = b"bytes"
    ctx = SimpleNamespace(
        blob=lambda: content,
        payload={
            "filename": "a.pdf",
            "content_sha256": hashlib.sha256(content).hexdigest(),
            "uploaded_by_role": "admin",
            **payload,
        },
        job=make_job(tenant_id=TENANT),
        progress=lambda *a: None,
        attempt=1,
    )
    ingest_handler.ingest(ctx)  # type: ignore[arg-type]
    return seen


def project(watch: str | None) -> Project:
    return Project("p1", "Finance", watch_collection_id=watch)


def test_a_watched_file_goes_into_its_workspaces_watch_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = run_handler(
        monkeypatch,
        FakeStore({}, {"p1": project("watchc")}),
        {"watch_project_id": "p1", "origin": "watch"},
    )
    assert seen["collection_id"] == "watchc" and seen["origin"] == "watch"


def test_a_file_dropped_for_a_workspace_that_does_not_exist_fails_the_job_with_a_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(PermanentError) as caught:
        run_handler(monkeypatch, FakeStore({}), {"watch_project_id": "nope", "origin": "watch"})
    assert caught.value.code == "workspace_not_found"
    assert "workspace" in caught.value.safe_message


def test_a_workspace_without_a_watch_collection_fails_the_job_and_says_how_to_fix_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(PermanentError) as caught:
        run_handler(
            monkeypatch,
            FakeStore({}, {"p1": project(None)}),
            {"watch_project_id": "p1", "origin": "watch"},
        )
    assert caught.value.code == "watch_collection_missing"
    assert "--ensure-watch-collections" in caught.value.safe_message


def test_an_upload_job_keeps_naming_its_own_collection_and_the_upload_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = run_handler(monkeypatch, FakeStore({"c1": "p1"}), {"collection_id": "c1"})
    assert seen["collection_id"] == "c1" and seen["origin"] == "upload"
