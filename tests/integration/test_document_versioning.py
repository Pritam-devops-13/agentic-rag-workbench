"""Versioned documents against a real PostgreSQL (the disposable stack; see tests/integration/conftest.py).

The story the design answers: the agent says "refund within 15 days"; someone uploads a revised fee structure
saying 30 days; later someone asks why the answers differ. Every answer must be traceable to the exact version and
page it used, the corpus as it was then must be searchable again, and the change must be visible as a diff.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from ai_engineer_lab.core.splitting import Splitting
from ai_engineer_lab.rag.chunking import Chunk, Document, chunk_document
from ai_engineer_lab.rag.tenant_store import TenantPgVectorStore, VersionStateError
from ai_engineer_lab.rag.vector_store import HashingEmbedder
from ai_engineer_lab.rag.versioning import Change, chunk_sha256, embedding_model_id

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def dsn(it_postgres) -> Iterator[str]:
    from psycopg.conninfo import make_conninfo

    name = f"docs_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(it_postgres, dbname=name)
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


class CountingEmbedder(HashingEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.embedded: list[str] = []

    def embed_documents(self, texts):
        self.embedded.extend(texts)
        return super().embed_documents(texts)


def open_store(dsn: str, tenant: str = "org_a", embedder=None) -> TenantPgVectorStore:
    from psycopg.rows import dict_row

    connection = psycopg.connect(dsn, row_factory=dict_row)
    store = TenantPgVectorStore(connection, embedder or HashingEmbedder(), tenant)
    store.setup()
    return store


def chunks_of(*paragraphs: str, page: int = 1, filename: str = "Fee Structure.pdf") -> list[Chunk]:
    text = "\n\n".join(paragraphs)
    document = Document(
        text=text,
        source=f"{filename}#page={page}",
        metadata={"filename": filename, "location": f"page={page}", "page": page},
    )
    return chunk_document(document, strategy="paragraph", chunk_size=60, chunk_overlap=0)


def upload(
    store,
    *paragraphs,
    user="alice",
    role="member",
    publish=True,
    filename="Fee Structure.pdf",
    collection_id=None,
):
    content = "\n\n".join(paragraphs).encode()
    import hashlib

    return store.index_document(
        filename=filename,
        content_sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        created_by=user,
        chunks=chunks_of(*paragraphs, filename=filename),
        uploaded_by_role=role,
        page_count=1,
        file_type="pdf",
        blob_key=f"blobs/{store.tenant_id}/{hashlib.sha256(content).hexdigest()}",
        publish=publish,
        collection_id=collection_id,
    )


INTRO = "Fee structure for the academic year."
OLD = "Students can apply for a refund within 15 days."
NEW = "Students can apply for a refund within 30 days."
HOSTEL = "Hostel fees are billed per semester."


def texts(results) -> list[str]:
    return [r.text for r in results]


def found(store, query="refund days") -> list[str]:
    return [t for t in texts(store.search_full_text(query, limit=10))]


# ── the refund story ────────────────────────────────────────────────────────


def test_the_refund_answer_changes_and_both_answers_stay_explainable(dsn) -> None:
    store = open_store(dsn)
    v1 = upload(store, INTRO, OLD, HOSTEL, user="alice", role="member")
    assert (v1.change, v1.version, v1.published_version) == (Change.CREATED, 1, 1)
    seq_when_15 = store.corpus_seq()
    (hit,) = store.search_full_text("refund", limit=5)
    assert hit.text == OLD
    assert (hit.metadata["version"], hit.metadata["page_number"]) == (1, 1)
    assert hit.metadata["document_id"] == v1.document_id
    assert hit.metadata["published_at"] is not None

    v2 = upload(store, INTRO, NEW, HOSTEL, user="bob", role="admin")
    assert (v2.change, v2.version, v2.document_id) == (Change.UPDATED, 2, v1.document_id)

    # Today's answer comes from version 2 only: the old sentence is no longer searchable now...
    (now,) = store.search_full_text("refund", limit=5)
    assert (now.text, now.metadata["version"]) == (NEW, 2)
    assert OLD not in texts(store.search("refund within days", limit=10))
    # ...but the corpus as it was when the agent said 15 days is still there, exactly.
    (then,) = store.as_of(seq_when_15).search_full_text("refund", limit=5)
    assert (then.text, then.metadata["version"]) == (OLD, 1)

    diff = store.diff_versions(v1.document_id, 1, 2)
    assert [c.text for c in diff.removed] == [OLD] and [c.text for c in diff.added] == [NEW]
    assert diff.unchanged == 2 and diff.removed[0].page_number == 1

    versions = {v.version: v for v in store.list_versions(v1.document_id)}
    assert versions[1].state == "superseded" and versions[2].state == "published"
    assert (versions[2].uploaded_by, versions[2].uploaded_by_role) == ("bob", "admin")
    assert versions[1].retired_seq == versions[2].published_seq
    events = store.list_events(v1.document_id)
    assert [(e.event, e.version) for e in events] == [
        ("uploaded", 1), ("published", 1), ("uploaded", 2), ("published", 2),
    ]  # fmt: skip
    assert [e.seq for e in events] == sorted(e.seq for e in events)
    # The owner stays the creator; bob made a version, he did not take the document.
    assert store.get_document(v1.document_id).created_by == "alice"


def test_an_identical_upload_changes_nothing(dsn) -> None:
    store = open_store(dsn)
    first = upload(store, INTRO, OLD)
    seq = store.corpus_seq()

    again = upload(store, INTRO, OLD, user="carol")

    assert (again.change, again.version) == (Change.UNCHANGED, 1)
    assert store.corpus_seq() == seq and len(store.list_versions(first.document_id)) == 1


# ── the same bytes under another name: found by their hash, before anything is processed ────────────────


def twin_of(store, *paragraphs, filename="Copy.pdf", collection_id=None):
    """What an upload of these paragraphs under ``filename`` would be told it duplicates (None: nothing)."""
    import hashlib

    content = "\n\n".join(paragraphs).encode()
    return store.find_duplicate(
        hashlib.sha256(content).hexdigest(), filename=filename, collection_id=collection_id
    )


def test_the_same_bytes_under_another_name_are_found_by_their_hash(dsn) -> None:
    store = open_store(dsn)
    first = upload(store, INTRO, OLD, filename="a.pdf")

    twin = twin_of(store, INTRO, OLD, filename="b.pdf")

    assert twin is not None and (twin.document_id, twin.filename) == (first.document_id, "a.pdf")


def test_the_same_name_is_not_its_own_duplicate(dsn) -> None:
    # Same name and bytes is "unchanged" (a different answer: it is the current version), never a second copy.
    store = open_store(dsn)
    upload(store, INTRO, OLD, filename="a.pdf")

    assert twin_of(store, INTRO, OLD, filename="a.pdf") is None
    assert twin_of(store, INTRO, OLD, filename=" A.PDF ") is None  # names compare as they do everywhere else


def test_different_bytes_are_no_duplicate(dsn) -> None:
    store = open_store(dsn)
    upload(store, INTRO, OLD, filename="a.pdf")

    assert twin_of(store, INTRO, NEW, filename="b.pdf") is None


def test_only_the_collection_the_upload_goes_into_is_compared(dsn) -> None:
    # The same file kept in two collections is allowed (each has its own readers), and a comparison across collections would
    # tell someone a file exists in one they may not read.
    store = open_store(dsn)
    hr = store.create_collection("HR", created_by="alice")
    legal = store.create_collection("Legal", created_by="alice")
    upload(store, INTRO, OLD, filename="a.pdf", collection_id=hr.collection_id)

    assert twin_of(store, INTRO, OLD, collection_id=hr.collection_id) is not None
    assert twin_of(store, INTRO, OLD, collection_id=legal.collection_id) is None
    assert twin_of(store, INTRO, OLD) is None  # the default collection has no copy


def test_a_new_version_goes_to_the_collection_its_document_is_in(dsn) -> None:
    store = open_store(dsn)
    hr = store.create_collection("HR", created_by="alice")
    upload(store, INTRO, OLD, filename="a.pdf", collection_id=hr.collection_id)
    upload(store, INTRO, NEW, filename="b.pdf", collection_id=hr.collection_id)
    import hashlib

    # a.pdf is in HR, so naming no collection compares against HR (the version would go there), not against General.
    again = store.find_duplicate(
        hashlib.sha256("\n\n".join((INTRO, NEW)).encode()).hexdigest(), filename="a.pdf"
    )
    assert again is not None and again.filename == "b.pdf"


def test_a_deleted_document_is_not_a_duplicate(dsn) -> None:
    store = open_store(dsn)
    first = upload(store, INTRO, OLD, filename="a.pdf")
    store.delete_document(first.document_id, actor_id="alice", actor_role="admin")

    assert twin_of(store, INTRO, OLD, filename="b.pdf") is None


def test_content_that_was_replaced_is_no_duplicate_but_the_current_content_is(dsn) -> None:
    store = open_store(dsn)
    upload(store, INTRO, OLD, filename="a.pdf")
    upload(store, INTRO, NEW, filename="a.pdf")  # version 2 replaces version 1

    assert twin_of(store, INTRO, OLD, filename="b.pdf") is None
    assert twin_of(store, INTRO, NEW, filename="b.pdf") is not None


def test_a_draft_waiting_to_be_published_counts_and_a_discarded_one_does_not(dsn) -> None:
    store = open_store(dsn)
    first = upload(store, INTRO, OLD, filename="a.pdf")
    upload(store, INTRO, NEW, filename="a.pdf", publish=False)  # version 2, a draft

    assert twin_of(store, INTRO, NEW, filename="b.pdf") is not None  # already uploaded, only not yet live
    store.discard_draft(first.document_id, 2, actor_id="alice", actor_role="member")
    assert twin_of(store, INTRO, NEW, filename="b.pdf") is None


def test_names_are_compared_without_case_or_surrounding_space(dsn) -> None:
    store = open_store(dsn)
    a = upload(store, OLD, filename="Fee Structure.pdf")
    b = upload(store, NEW, filename="  fee structure.PDF ")
    assert (b.document_id, b.version) == (a.document_id, 2)


def test_only_changed_paragraphs_are_embedded_again(dsn) -> None:
    embedder = CountingEmbedder()
    store = open_store(dsn, embedder=embedder)
    upload(store, INTRO, OLD, HOSTEL)
    embedder.embedded.clear()

    v2 = upload(store, INTRO, NEW, HOSTEL)

    assert embedder.embedded == [NEW]
    assert (v2.chunks_reused, v2.chunks_embedded) == (2, 1)
    stored = store.connection.execute(
        "SELECT chunk_sha256, embedding_model FROM tenant_rag_chunks WHERE document_id = %s AND version = 2",
        (v2.document_id,),
    ).fetchall()
    assert {r["chunk_sha256"] for r in stored} == {chunk_sha256(t) for t in (INTRO, NEW, HOSTEL)}
    assert {r["embedding_model"] for r in stored} == {embedding_model_id(embedder)}


def test_a_vector_from_another_embedding_model_is_never_reused(dsn) -> None:
    upload(open_store(dsn), INTRO, OLD)
    embedder = CountingEmbedder()  # a different model id than HashingEmbedder
    v2 = upload(open_store(dsn, embedder=embedder), INTRO, NEW)
    assert v2.chunks_reused == 0 and sorted(embedder.embedded) == sorted([INTRO, NEW])


# ── draft, publish, preview, rollback ───────────────────────────────────────


def test_a_draft_is_invisible_until_published_and_can_be_previewed(dsn) -> None:
    store = open_store(dsn)
    v1 = upload(store, INTRO, OLD)
    draft = upload(store, INTRO, NEW, user="bob", role="admin", publish=False)
    assert (draft.version, draft.published_version) == (2, 1)

    assert found(store) == [OLD]
    assert found(store.previewing(v1.document_id, 2)) == [NEW]

    store.publish_version(v1.document_id, 2, actor_id="admin-1", actor_role="admin")
    assert found(store) == [NEW]
    again = store.publish_version(v1.document_id, 2, actor_id="admin-1", actor_role="admin")
    assert again.published_version == 2
    publishes = [e for e in store.list_events(v1.document_id) if e.event == "published"]
    assert len(publishes) == 2, "publishing what is already published records nothing"
    assert store.get_version(v1.document_id, 2).published_by_role == "admin"


def test_a_discarded_draft_cannot_be_published(dsn) -> None:
    store = open_store(dsn)
    v1 = upload(store, INTRO, OLD)
    upload(store, INTRO, NEW, publish=False)

    store.discard_draft(v1.document_id, 2, actor_id="alice", actor_role="member")

    with pytest.raises(VersionStateError):
        store.publish_version(v1.document_id, 2, actor_id="a", actor_role="admin")
    assert found(store) == [OLD]
    leftovers = store.connection.execute(
        "SELECT count(*) AS n FROM tenant_rag_chunks WHERE document_id = %s AND version = 2",
        (v1.document_id,),
    ).fetchone()
    assert leftovers["n"] == 0
    # The same bytes uploaded again after a discard make a new draft, not "unchanged".
    assert upload(store, INTRO, NEW, publish=False).version == 3


def test_rollback_publishes_the_old_content_as_a_new_version(dsn) -> None:
    store = open_store(dsn)
    v1 = upload(store, INTRO, OLD)
    upload(store, INTRO, NEW)
    seq_with_30 = store.corpus_seq()

    rolled = store.rollback_to(v1.document_id, 1, actor_id="admin-1", actor_role="admin")

    assert (rolled.version, rolled.published_version) == (3, 3)
    assert found(store) == [OLD]
    v3 = store.get_version(v1.document_id, 3)
    assert (v3.rolled_back_from, v3.content_sha256) == (
        1,
        store.get_version(v1.document_id, 1).content_sha256,
    )
    assert v3.blob_key == store.get_version(v1.document_id, 1).blob_key
    # History was appended to, not rewritten: the 30-day state is still there.
    assert found(store.as_of(seq_with_30)) == [NEW]
    assert [v.state for v in store.list_versions(v1.document_id)] == [
        "published",
        "superseded",
        "superseded",
    ]
    # Rolling back to what is already published changes nothing; a never-published draft cannot be a target.
    assert (
        store.rollback_to(v1.document_id, 3, actor_id="a", actor_role="admin").change
        is Change.UNCHANGED
    )
    upload(store, HOSTEL, publish=False)
    with pytest.raises(VersionStateError):
        store.rollback_to(v1.document_id, 4, actor_id="a", actor_role="admin")


# ── delete, restore, purge ──────────────────────────────────────────────────


def test_delete_hides_the_document_but_keeps_its_history_and_a_reupload_restores_it(dsn) -> None:
    store = open_store(dsn)
    v1 = upload(store, INTRO, OLD, user="alice")
    seq_before = store.corpus_seq()

    assert store.delete_document(v1.document_id, actor_id="alice", actor_role="member")
    assert not store.delete_document(v1.document_id, actor_id="alice", actor_role="member")

    assert found(store) == [] and store.list_documents() == []
    with pytest.raises(KeyError):
        store.get_document(v1.document_id)
    assert store.get_document(v1.document_id, include_deleted=True).deleted_at is not None
    assert found(store.as_of(seq_before)) == [OLD], (
        "what the agent used before the deletion stays explainable"
    )
    assert store.get_version(v1.document_id, 1).state == "withdrawn"

    back = upload(store, INTRO, OLD, user="bob")
    assert (back.change, back.version, back.created_by) == (Change.RESTORED, 2, "alice")
    assert found(store) == [OLD]


def test_purge_erases_everything_and_reports_only_originals_nobody_else_uses(dsn) -> None:
    store = open_store(dsn)
    doomed = upload(store, INTRO, OLD, filename="a.pdf")
    upload(store, INTRO, NEW, filename="a.pdf")
    upload(
        store, INTRO, OLD, filename="copy-of-a.pdf"
    )  # same bytes as a.pdf v1, so the same original

    unused = store.purge_document(doomed.document_id)

    import hashlib

    new_key = f"blobs/org_a/{hashlib.sha256(chr(10).join([INTRO, '', NEW]).encode()).hexdigest()}"
    assert unused == [new_key], "the v1 original is still used by copy-of-a.pdf"
    for table, column in (
        ("tenant_documents", "id"), ("tenant_document_versions", "document_id"),
        ("tenant_document_events", "document_id"), ("tenant_rag_chunks", "document_id"),
    ):  # fmt: skip
        n = store.connection.execute(
            f"SELECT count(*) AS n FROM {table} WHERE {column} = %s", (doomed.document_id,)
        ).fetchone()["n"]
        assert n == 0, table


# ── isolation, concurrency ──────────────────────────────────────────────────


def test_another_organization_sees_nothing_of_it(dsn) -> None:
    a = open_store(dsn, "org_a")
    doc = upload(a, INTRO, OLD)
    b = open_store(dsn, "org_b")

    assert b.find_by_filename("Fee Structure.pdf") is None
    assert b.list_versions(doc.document_id) == [] and b.list_events(doc.document_id) == []
    assert found(b) == [] and found(b.as_of(a.corpus_seq())) == []
    with pytest.raises(KeyError):
        b.get_document(doc.document_id, include_deleted=True)
    assert upload(b, INTRO, NEW).version == 1, (
        "the same name in another organization is another document"
    )


def test_concurrent_new_versions_of_one_document_are_serialised(dsn) -> None:
    upload(open_store(dsn), INTRO, OLD)
    stores = [open_store(dsn) for _ in range(6)]
    barrier = threading.Barrier(len(stores))
    errors: list[BaseException] = []

    def go(i: int, store: TenantPgVectorStore) -> None:
        try:
            barrier.wait()
            upload(store, INTRO, f"Paragraph from writer {i}.")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(i, s)) for i, s in enumerate(stores)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []

    store = open_store(dsn)
    (doc,) = store.list_documents()
    versions = store.list_versions(doc.document_id)
    assert sorted(v.version for v in versions) == list(range(1, 8))
    assert [v.state for v in versions].count("published") == 1
    live = store.connection.execute(
        """
        SELECT DISTINCT version FROM tenant_rag_chunks
        WHERE document_id = %s AND valid_from_seq IS NOT NULL AND valid_to_seq IS NULL
        """,
        (doc.document_id,),
    ).fetchall()
    assert [r["version"] for r in live] == [doc.published_version] == [7]


# ── the migration of an existing database ───────────────────────────────────

LEGACY_DDL = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE tenant_documents (
    tenant_id TEXT NOT NULL, id TEXT NOT NULL, filename TEXT NOT NULL, content_sha256 TEXT NOT NULL,
    size_bytes BIGINT NOT NULL, chunk_count INTEGER NOT NULL, created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id), UNIQUE (tenant_id, content_sha256)
);
CREATE TABLE tenant_rag_chunks (
    tenant_id TEXT NOT NULL, document_id TEXT NOT NULL, id TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
    chunk_index INTEGER NOT NULL, start_char INTEGER NOT NULL, end_char INTEGER NOT NULL, strategy TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb, embedding vector(128) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, document_id) REFERENCES tenant_documents (tenant_id, id) ON DELETE CASCADE
);
"""


def test_an_existing_database_is_migrated_without_losing_or_merging_anything(dsn) -> None:
    from pgvector import Vector
    from pgvector.psycopg import register_vector

    vector = Vector(HashingEmbedder().embed_documents(["x"])[0])
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    with psycopg.connect(dsn, autocommit=True) as raw:
        raw.execute(LEGACY_DDL)
        register_vector(raw)
        legacy = [  # (tenant, id, filename, sha, created_at, chunk text, page)
            ("org_a", "old-1", "Policy.pdf", "s1", t0, OLD, 2),
            (
                "org_a",
                "old-2",
                "policy.pdf",
                "s2",
                t0 + timedelta(days=1),
                NEW,
                3,
            ),  # same name, newer
            ("org_b", "old-3", "Policy.pdf", "s3", t0, HOSTEL, None),
        ]
        for tenant, doc, name, sha, created, text, page in legacy:
            raw.execute(
                "INSERT INTO tenant_documents VALUES (%s, %s, %s, %s, 10, 1, 'legacy-user', %s, %s)",
                (tenant, doc, name, sha, created, created),
            )
            metadata = f'{{"page": {page}}}' if page else "{}"
            raw.execute(
                "INSERT INTO tenant_rag_chunks (tenant_id, document_id, id, text, source, chunk_index, start_char, "
                "end_char, strategy, metadata, embedding) VALUES (%s, %s, %s, %s, 'x', 0, 0, 1, 'paragraph', %s, %s)",
                (tenant, doc, f"c-{doc}", text, metadata, vector),
            )

    store = open_store(dsn, "org_a")  # runs the migration

    docs = {d.document_id: d for d in store.list_documents()}
    assert set(docs) == {"old-1", "old-2"}, "ids are kept and nothing was merged"
    keys = dict(
        (r["id"], r["filename_key"])
        for r in store.connection.execute(
            "SELECT id, filename_key FROM tenant_documents WHERE tenant_id='org_a'"
        )
    )
    assert keys == {"old-2": "policy.pdf", "old-1": "policy.pdf#old-1"}, "the newest keeps the name"
    assert all(d.published_version == 1 and d.latest_version == 1 for d in docs.values())
    assert sorted(found(store, "refund")) == sorted([OLD, NEW]), "legacy text is still searchable"
    (hit,) = [r for r in store.search_full_text("refund 15", limit=5) if r.text == OLD]
    assert (hit.metadata["version"], hit.metadata["page_number"]) == (1, 2)
    assert [e.event for e in store.list_events("old-1")] == ["migrated"]
    assert open_store(dsn, "org_b").find_by_filename("policy.pdf").document_id == "old-3"

    # The next upload of the name becomes version 2 of the document that kept it.
    v2 = upload(store, INTRO, OLD, filename="POLICY.pdf")
    assert (v2.document_id, v2.version, v2.change) == ("old-2", 2, Change.UPDATED)
    # And setup again (every request) changes nothing.
    open_store(dsn, "org_a")
    ledger = store.connection.execute("SELECT version FROM rag_schema_migrations").fetchall()
    assert [r["version"] for r in ledger] == [
        1,
        2,
        3,
        4,
    ]  # each migration (versioning, collections, projects, watch collection) exactly once


def test_two_processes_starting_on_an_empty_database_migrate_it_once(dsn) -> None:
    from ai_engineer_lab.rag import document_schema

    document_schema._applied.clear()  # as if each were a fresh process
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def start() -> None:
        try:
            barrier.wait()
            open_store(dsn)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert errors == []
    store = open_store(dsn)
    assert [
        r["version"] for r in store.connection.execute("SELECT version FROM rag_schema_migrations")
    ] == [1, 2, 3, 4, 5]  # every migration, once, however many processes started together


def test_a_write_after_a_read_is_committed_at_once_not_when_the_request_ends(dsn) -> None:
    """psycopg is not in autocommit mode: a read opens a transaction, and a write after it used to run in a savepoint
    of it, uncommitted until the request ended, holding locks that blocked every other request's setup (found when
    this suite hung)."""
    store = open_store(dsn)
    store.connection.execute("SELECT 1")  # a caller's read, left open
    store.find_by_filename("Fee Structure.pdf")
    doc = upload(store, INTRO, OLD)

    with psycopg.connect(dsn, autocommit=True) as other:
        other.execute("SET lock_timeout = '2s'")
        seen = other.execute(
            "SELECT count(*) FROM tenant_document_versions WHERE document_id = %s",
            (doc.document_id,),
        ).fetchone()
        assert seen[0] == 1, (
            "the new version must be visible to others as soon as index_document returns"
        )
        other.execute(
            "CREATE INDEX IF NOT EXISTS tenant_rag_chunks_tenant_idx ON tenant_rag_chunks (tenant_id, document_id)"
        )


# ── how each version was split (core/splitting.py) ──────────────────────────

DEFAULT_CUT = Splitting(1200, 150)


def upload_cut(
    store, *paragraphs, splitting=None, assumed=None, filename="Fee Structure.pdf", publish=True
):
    import hashlib

    content = "\n\n".join(paragraphs).encode()
    return store.index_document(
        filename=filename,
        content_sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        created_by="alice",
        chunks=chunks_of(*paragraphs, filename=filename),
        uploaded_by_role="member",
        page_count=1,
        file_type="pdf",
        publish=publish,
        splitting=splitting,
        assumed_splitting=assumed,
    )


def sha_of(*paragraphs) -> str:
    import hashlib

    return hashlib.sha256("\n\n".join(paragraphs).encode()).hexdigest()


def test_a_version_records_how_it_was_split_and_the_ledger_says_so(dsn) -> None:
    store = open_store(dsn)

    v1 = upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)

    version = store.get_version(v1.document_id, 1)
    assert (version.chunk_size, version.chunk_overlap) == (600, 60)
    (uploaded,) = [e for e in store.list_events(v1.document_id) if e.event == "uploaded"]
    assert (uploaded.detail["chunk_size"], uploaded.detail["chunk_overlap"]) == (600, 60)


def test_the_same_bytes_cut_the_same_way_are_unchanged(dsn) -> None:
    store = open_store(dsn)
    v1 = upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)

    again = upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)

    assert (again.change, again.version) == (Change.UNCHANGED, 1)
    assert [v.version for v in store.list_versions(v1.document_id)] == [1]


def test_the_same_bytes_cut_another_way_become_a_new_version_with_the_same_fingerprint(dsn) -> None:
    store = open_store(dsn)
    v1 = upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)

    resplit = upload_cut(store, INTRO, OLD, splitting=Splitting(300, 30), assumed=DEFAULT_CUT)

    assert (resplit.change, resplit.version) == (Change.UPDATED, 2)
    first, second = sorted(store.list_versions(v1.document_id), key=lambda v: v.version)
    assert first.content_sha256 == second.content_sha256  # the bytes did not change
    assert [(v.chunk_size, v.chunk_overlap) for v in (first, second)] == [(600, 60), (300, 30)]
    # The lookups a request makes, before anything is read: the current cut is "unchanged", the old one is a new version again.
    sha = sha_of(INTRO, OLD)
    assert store.find_unchanged("Fee Structure.pdf", sha, Splitting(300, 30), assumed=DEFAULT_CUT) is not None
    assert store.find_unchanged("Fee Structure.pdf", sha, Splitting(600, 60), assumed=DEFAULT_CUT) is None


def test_without_a_splitting_asked_only_the_bytes_decide(dsn) -> None:
    store = open_store(dsn)
    upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)

    assert store.find_unchanged("Fee Structure.pdf", sha_of(INTRO, OLD)) is not None


def test_a_version_from_before_the_splitting_was_recorded_was_cut_with_the_default(dsn) -> None:
    store = open_store(dsn)
    old = upload_cut(store, INTRO, OLD)  # no splitting: a NULL, as every version was before a person could choose
    assert store.get_version(old.document_id, 1).chunk_size is None
    sha = sha_of(INTRO, OLD)

    # The same file again, with the default: nothing to do. With another cut: it is re-split.
    assert store.find_unchanged("Fee Structure.pdf", sha, DEFAULT_CUT, assumed=DEFAULT_CUT) is not None
    assert store.find_unchanged("Fee Structure.pdf", sha, Splitting(600, 60), assumed=DEFAULT_CUT) is None
    resplit = upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)
    assert (resplit.change, resplit.version) == (Change.UPDATED, 2)
    assert store.get_version(old.document_id, 2).chunk_size == 600


def test_rolling_back_restores_the_cut_of_the_version_it_restores(dsn) -> None:
    store = open_store(dsn)
    v1 = upload_cut(store, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)
    upload_cut(store, INTRO, NEW, splitting=Splitting(300, 30), assumed=DEFAULT_CUT)

    rolled = store.rollback_to(v1.document_id, 1, actor_id="admin-1", actor_role="admin")

    restored = store.get_version(v1.document_id, rolled.version)
    assert (restored.chunk_size, restored.chunk_overlap) == (600, 60)
    assert restored.content_sha256 == store.get_version(v1.document_id, 1).content_sha256


def test_a_database_that_had_every_earlier_migration_gets_the_splitting_columns(dsn) -> None:
    store = open_store(dsn)
    store.connection.execute("ALTER TABLE tenant_document_versions DROP COLUMN chunk_size, DROP COLUMN chunk_overlap")
    store.connection.execute("DELETE FROM rag_schema_migrations WHERE version = 5")
    store.connection.commit()
    from ai_engineer_lab.rag import document_schema

    document_schema._applied.clear()  # a new process

    again = open_store(dsn)  # migrations 1 to 4 are recorded and not run again; 5 adds the columns
    v1 = upload_cut(again, INTRO, OLD, splitting=Splitting(600, 60), assumed=DEFAULT_CUT)

    assert again.get_version(v1.document_id, 1).chunk_size == 600
