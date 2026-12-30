"""Regression tests for rag hardening, derived-view preservation, hash cancellation, and blob safety."""

from __future__ import annotations

import hashlib
import threading
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ai_engineer_lab.persistence.locks import AdvisoryLock
from ai_engineer_lab.rag import (
    blob_store,
    chunking,
    document_schema,
    documents,
    hybrid_search,
    reranker,
    tenant_store,
    thread_focus,
    vector_store,
    versioning,
)

pytestmark = pytest.mark.unit


def test_tenant_store_within_preserves_as_of_and_preview_and_uses_advisory_lock() -> None:
    assert tenant_store.SETUP_LOCK_ID == AdvisoryLock.TENANT_STORE_SETUP
    store = tenant_store.TenantPgVectorStore(Mock(), vector_store.HashingEmbedder(), "org_1")

    historical = store.as_of(42).within(["c1"])
    assert historical._as_of_seq == 42
    assert historical._only == frozenset({"c1"})
    assert historical._preview is None

    preview = store.previewing("doc_1", 3).within(["c1"])
    assert preview._preview == ("doc_1", 3)
    assert preview._only == frozenset({"c1"})
    assert preview._as_of_seq is None

    narrowed = preview.visible_to(["r1"]).focused_on(["doc_1"])
    assert narrowed._preview == ("doc_1", 3)
    assert narrowed._readable == frozenset({"r1"})
    assert narrowed._only == frozenset({"c1"})
    assert narrowed._documents == frozenset({"doc_1"})

    # Mutually exclusive modes clear the other mode.
    switched = preview.as_of(7)
    assert switched._as_of_seq == 7 and switched._preview is None


def test_purge_document_short_circuits_when_no_blobs() -> None:
    executed: list[str] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            executed.append(sql)
            if "SELECT 1 FROM tenant_documents" in sql:
                return SimpleNamespace(fetchone=lambda: {"?column?": 1}, fetchall=lambda: [])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    class FakeConn:
        info = SimpleNamespace(transaction_status=None)

        @contextmanager
        def transaction(self):
            yield

        def cursor(self):
            return FakeCursor()

    store = tenant_store.TenantPgVectorStore(FakeConn(), vector_store.HashingEmbedder(), "org_1")  # type: ignore[arg-type]
    assert store.purge_document("doc_1") == []
    assert not any("blob_key = ANY" in sql for sql in executed)


def test_hashing_embedder_handles_zero_magnitude_hash_cancellation() -> None:
    embedder = vector_store.HashingEmbedder(dimension=2)
    # Find two tokens that map to the same bucket with opposite signs.
    buckets: dict[tuple[int, float], str] = {}
    pair: tuple[str, str] | None = None
    for i in range(100):
        tok = f"tok{i}"
        digest = hashlib.sha256(tok.encode()).digest()
        pos = int.from_bytes(digest[:8], "big") % 2
        sign = 1.0 if digest[8] & 1 else -1.0
        opp = buckets.get((pos, -sign))
        if opp is not None:
            pair = (tok, opp)
            break
        buckets[(pos, sign)] = tok
    assert pair is not None
    assert embedder.embed_query(f"{pair[0]} {pair[1]}") == [0.0, 0.0]


def test_blob_store_sanitizes_key_rejects_bad_hex_and_closes_body() -> None:
    assert (
        blob_store.blob_key("org_1", "ab" * 32, folder="workspaces/org_1/p1/uploads", filename="../evil.pdf")
        == f"workspaces/org_1/p1/uploads/{'ab' * 32}/evil.pdf"
    )
    with pytest.raises(ValueError, match="tenant_id"):
        blob_store.blob_key("org/1", "ab" * 32)
    with pytest.raises(blob_store.BlobIntegrityError, match="filename"):
        blob_store.blob_key("org_1", "ab" * 32, folder="f", filename="..")

    client = Mock()
    store = blob_store.S3BlobStore(client, "docs")
    with pytest.raises(blob_store.BlobIntegrityError, match="hexadecimal"):
        store.put(
            tenant_id="org_1",
            content_sha256="not-hex",
            content=b"abc",
            content_type="application/pdf",
        )

    closed = False

    class FakeBody:
        def read(self) -> bytes:
            return b"payload"

        def close(self) -> None:
            nonlocal closed
            closed = True

    client.get_object.return_value = {"Body": FakeBody()}
    assert store.get("k") == b"payload"
    assert closed is True


def test_chunking_bool_rejection_and_bounded_span_no_dummy_alloc() -> None:
    with pytest.raises(ValueError, match="chunk_size"):
        chunking._validate_chunk_parameters(True, 0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="chunk_overlap"):
        chunking._validate_chunk_parameters(10, True)  # type: ignore[arg-type]
    assert chunking._bounded_span(5, 30, 10, 2) == [(5, 15), (13, 23), (21, 30)]


def test_bool_rejection_across_search_reranker_vector_and_versioning() -> None:
    with pytest.raises(ValueError, match="dimension"):
        vector_store.HashingEmbedder(dimension=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="rrf_k"):
        hybrid_search.HybridSearch(Mock(), rrf_k=True)  # type: ignore[arg-type]
    hs = hybrid_search.HybridSearch(Mock())
    with pytest.raises(ValueError, match="limit"):
        hs.search("q", limit=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="limit"):
        reranker.TokenOverlapReranker().rerank("hello", [], limit=True)  # type: ignore[arg-type]
    assert versioning.page_number({"page": True}) is None
    assert versioning.page_number({"page": 4}) == 4


def test_xlsx_extraction_enforces_budget_incrementally() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    for i in range(20):
        ws.append([f"row-{i}-" + "x" * 20])
    buf = BytesIO()
    wb.save(buf)
    with pytest.raises(documents.DocumentExtractionError, match="character limit"):
        documents.extract_documents("big.xlsx", buf.getvalue(), max_chars=50)


def test_thread_focus_handles_empty_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        thread_focus,
        "create_with_style",
        lambda *a, **k: (SimpleNamespace(choices=[], usage=None), None, None),
    )
    thread = thread_focus.Thread(recent=(("q", "a"),), documents=())
    assert thread_focus.standalone_question(Mock(), model="m", thread=thread, question="more") == thread_focus.Standalone(None)


def test_document_schema_applied_cache_is_thread_safe() -> None:
    conn = SimpleNamespace(info=SimpleNamespace(dsn="postgresql://rag-lock-test/db"))
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        document_schema.mark_applied(conn)  # type: ignore[arg-type]

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert document_schema.apply_migrations(conn) == []  # type: ignore[arg-type]
    with document_schema._applied_lock:
        document_schema._applied.discard("postgresql://rag-lock-test/db")
