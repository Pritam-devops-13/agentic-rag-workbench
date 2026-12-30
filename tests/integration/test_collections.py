"""Collections against a real PostgreSQL (the disposable stack; see tests/integration/conftest.py).

The promise under test: a person's searches and listings see the open collections and only the restricted collections
they were given, whatever the query, in vector and full-text search, in views of past corpus states, and after a
document moves. Everything is on a real database because the guarantee is a SQL condition.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator

import pytest

from ai_engineer_lab.rag.chunking import Chunk, Document, chunk_document
from ai_engineer_lab.rag.tenant_store import (
    DEFAULT_COLLECTION,
    OPEN,
    RESTRICTED,
    CollectionMismatch,
    CollectionNameTaken,
    CollectionNotEmpty,
    CollectionNotFound,
    TenantPgVectorStore,
)
from ai_engineer_lab.rag.vector_store import HashingEmbedder

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def dsn(it_postgres) -> Iterator[str]:
    from psycopg.conninfo import make_conninfo

    name = f"coll_it_{uuid.uuid4().hex[:10]}"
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


def open_store(dsn: str, tenant: str = "org_a") -> TenantPgVectorStore:
    from psycopg.rows import dict_row

    connection = psycopg.connect(dsn, row_factory=dict_row)
    store = TenantPgVectorStore(connection, HashingEmbedder(), tenant)
    store.setup()
    return store


def chunks_of(text: str, filename: str) -> list[Chunk]:
    document = Document(
        text=text,
        source=f"{filename}#page=1",
        metadata={"filename": filename, "location": "page=1", "page": 1},
    )
    return chunk_document(document, strategy="paragraph", chunk_size=200, chunk_overlap=0)


def upload(store, filename: str, text: str, *, collection: str | None = None, user: str = "alice"):
    content = text.encode()
    digest = hashlib.sha256(content).hexdigest()
    return store.index_document(
        filename=filename,
        content_sha256=digest,
        size_bytes=len(content),
        created_by=user,
        chunks=chunks_of(text, filename),
        uploaded_by_role="member",
        page_count=1,
        file_type="pdf",
        blob_key=f"blobs/{store.tenant_id}/{digest}",
        collection_id=collection,
    )


def names(results) -> set[str]:
    return {r.metadata.get("filename", r.source.split("#")[0]) for r in results}


WORDS = {
    "payroll.pdf": "payroll salary bands confidential",
    "handbook.pdf": "handbook leave policy holidays",
    "tips.pdf": "tips canteen parking holidays",
}


@pytest.fixture
def world(dsn):
    """payroll in a restricted collection, handbook in an open one, tips in the default one."""
    store = open_store(dsn)
    hr = store.create_collection("HR", created_by="alice", visibility=RESTRICTED)
    policies = store.create_collection("Policies", created_by="alice", visibility=OPEN)
    upload(store, "payroll.pdf", WORDS["payroll.pdf"], collection=hr.collection_id)
    upload(store, "handbook.pdf", WORDS["handbook.pdf"], collection=policies.collection_id)
    upload(store, "tips.pdf", WORDS["tips.pdf"])
    return store, hr, policies


# ── the guarantee ────────────────────────────────────────────────────────────


def test_an_unscoped_store_sees_everything_as_before(world) -> None:
    store, *_ = world
    assert names(store.search_full_text("salary", limit=10)) == {"payroll.pdf"}
    assert {d.filename for d in store.list_documents()} == set(WORDS)
    assert all(d.collection_id for d in store.list_documents())


def test_without_a_grant_the_restricted_collection_is_invisible_to_every_kind_of_search(
    world,
) -> None:
    store, *_ = world
    scoped = store.visible_to([])

    assert names(scoped.search_full_text("salary payroll confidential", limit=10)) == set()
    # Vector search has no keywords to miss on: it returns the nearest chunks, so the filter is what hides payroll.
    assert "payroll.pdf" not in names(scoped.search("salary payroll confidential", limit=10))
    assert {d.filename for d in scoped.list_documents()} == {"handbook.pdf", "tips.pdf"}


def test_open_and_default_collections_stay_visible_to_everyone(world) -> None:
    store, *_ = world
    scoped = store.visible_to([])
    assert names(scoped.search_full_text("holidays", limit=10)) == {"handbook.pdf", "tips.pdf"}


def test_with_the_grant_the_restricted_collection_is_searched_too(world) -> None:
    store, hr, _ = world
    scoped = store.visible_to([hr.collection_id])
    assert names(scoped.search_full_text("salary", limit=10)) == {"payroll.pdf"}
    assert "payroll.pdf" in names(scoped.search("salary payroll", limit=10))
    assert {d.filename for d in scoped.list_documents()} == set(WORDS)


def test_a_grant_to_one_restricted_collection_does_not_open_another(world) -> None:
    store, hr, _ = world
    legal = store.create_collection("Legal", created_by="alice", visibility=RESTRICTED)
    upload(
        store, "contracts.pdf", "contracts counterparties indemnity", collection=legal.collection_id
    )

    scoped = store.visible_to([hr.collection_id])

    assert names(scoped.search_full_text("indemnity", limit=10)) == set()
    assert names(scoped.search_full_text("salary", limit=10)) == {"payroll.pdf"}


def test_views_of_a_past_corpus_state_keep_the_restriction(world) -> None:
    store, *_ = world
    now = store.corpus_seq()
    assert names(store.visible_to([]).as_of(now).search_full_text("salary", limit=10)) == set()
    assert names(store.as_of(now).search_full_text("salary", limit=10)) == {"payroll.pdf"}
    # as_of() called on an already-restricted view must not drop the restriction either.
    assert (
        names(store.visible_to([]).as_of(now).search("salary payroll", limit=10)) & {"payroll.pdf"}
        == set()
    )


def test_a_restricted_view_can_only_be_narrowed_never_widened(world) -> None:
    store, hr, _ = world
    assert (
        names(
            store.visible_to([]).visible_to([hr.collection_id]).search_full_text("salary", limit=10)
        )
        == set()
    )
    assert (
        names(
            store.visible_to([hr.collection_id]).visible_to([]).search_full_text("salary", limit=10)
        )
        == set()
    )


def test_a_document_whose_collection_is_gone_is_hidden_not_exposed(world, dsn) -> None:
    store, hr, _ = world
    store.connection.execute(
        "DELETE FROM tenant_collections WHERE tenant_id = %s AND id = %s",
        ("org_a", hr.collection_id),
    )
    store.connection.commit()
    assert names(store.visible_to([]).search_full_text("salary", limit=10)) == set()


def test_another_organization_never_sees_the_documents_or_the_collections(dsn, world) -> None:
    _, hr, _ = world
    other = open_store(dsn, tenant="org_b")
    assert other.list_documents() == []
    assert names(other.search_full_text("salary", limit=10)) == set()
    with pytest.raises(CollectionNotFound):
        other.get_collection(hr.collection_id)


# ── collections ──────────────────────────────────────────────────────────────


def test_the_default_collection_is_always_there_and_open(dsn) -> None:
    store = open_store(dsn)
    listed = store.list_collections()
    assert [(c.collection_id, c.visibility) for c in listed] == [(DEFAULT_COLLECTION, OPEN)]
    with pytest.raises(ValueError):
        store.delete_collection(DEFAULT_COLLECTION)
    with pytest.raises(ValueError):
        store.set_collection_visibility(DEFAULT_COLLECTION, RESTRICTED)


def test_a_scoped_view_does_not_even_list_a_restricted_collection_it_may_not_read(world) -> None:
    store, hr, _ = world
    assert {c.name for c in store.list_collections()} == {"General", "HR", "Policies"}
    assert {c.name for c in store.visible_to([]).list_collections()} == {"General", "Policies"}
    assert {c.name for c in store.visible_to([hr.collection_id]).list_collections()} == {
        "General",
        "HR",
        "Policies",
    }
    with pytest.raises(CollectionNotFound):
        store.visible_to([]).get_collection(hr.collection_id)


def test_names_are_unique_per_organization_ignoring_case_and_spacing_and_general_is_reserved(
    dsn,
) -> None:
    store = open_store(dsn)
    store.create_collection("Finance Team", created_by="alice")
    with pytest.raises(CollectionNameTaken):
        store.create_collection("  finance   TEAM ", created_by="bob")
    with pytest.raises(CollectionNameTaken):
        store.create_collection("general", created_by="bob")
    other = open_store(dsn, tenant="org_b")
    other.create_collection("Finance Team", created_by="carol")  # another organization may reuse it


def test_a_collection_can_be_renamed_and_restricted_and_opened_again(world) -> None:
    store, hr, policies = world
    assert store.rename_collection(hr.collection_id, "People Ops").name == "People Ops"
    with pytest.raises(CollectionNameTaken):
        store.rename_collection(hr.collection_id, "policies")
    assert store.set_collection_visibility(policies.collection_id, RESTRICTED).restricted
    assert names(store.visible_to([]).search_full_text("leave", limit=10)) == set()
    assert not store.set_collection_visibility(policies.collection_id, OPEN).restricted
    assert names(store.visible_to([]).search_full_text("leave", limit=10)) == {"handbook.pdf"}


def test_only_an_empty_collection_can_be_deleted(world) -> None:
    store, hr, _ = world
    with pytest.raises(CollectionNotEmpty):
        store.delete_collection(hr.collection_id)
    doc = store.find_by_filename("payroll.pdf")
    store.move_document(doc.document_id, DEFAULT_COLLECTION, actor_id="alice")
    store.delete_collection(hr.collection_id)
    with pytest.raises(CollectionNotFound):
        store.get_collection(hr.collection_id)


# ── uploads and moves ────────────────────────────────────────────────────────


def test_a_new_version_stays_in_its_collection_and_naming_another_one_is_refused(world) -> None:
    store, hr, policies = world
    again = upload(
        store, "payroll.pdf", WORDS["payroll.pdf"] + " revised 2026", collection=hr.collection_id
    )
    assert again.collection_id == hr.collection_id and again.latest_version == 2
    with pytest.raises(CollectionMismatch):
        upload(store, "payroll.pdf", "something else entirely", collection=policies.collection_id)
    # With no collection named, the document keeps the one it has.
    kept = upload(store, "payroll.pdf", WORDS["payroll.pdf"] + " revised again")
    assert kept.collection_id == hr.collection_id


def test_uploading_into_a_collection_that_does_not_exist_is_refused(dsn) -> None:
    store = open_store(dsn)
    with pytest.raises(CollectionNotFound):
        upload(store, "a.pdf", "text of the document", collection="nope")
    assert store.list_documents() == []


def test_moving_a_document_changes_who_can_find_it_and_is_recorded(world) -> None:
    store, hr, policies = world
    doc = store.find_by_filename("payroll.pdf")
    assert names(store.visible_to([]).search_full_text("salary", limit=10)) == set()

    moved = store.move_document(
        doc.document_id, policies.collection_id, actor_id="root", actor_role="admin"
    )

    assert moved.collection_id == policies.collection_id
    assert names(store.visible_to([]).search_full_text("salary", limit=10)) == {"payroll.pdf"}
    event = store.list_events(doc.document_id)[-1]
    assert (event.event, event.actor_id, event.actor_role) == ("moved", "root", "admin")
    assert event.detail == {"from": hr.collection_id, "to": policies.collection_id}

    # Back into the restricted one: hidden again at once.
    store.move_document(doc.document_id, hr.collection_id, actor_id="root", actor_role="admin")
    assert names(store.visible_to([]).search_full_text("salary", limit=10)) == set()


def test_moving_to_where_it_already_is_changes_nothing_and_writes_no_event(world) -> None:
    store, hr, _ = world
    doc = store.find_by_filename("payroll.pdf")
    before = len(store.list_events(doc.document_id))
    store.move_document(doc.document_id, hr.collection_id, actor_id="root")
    assert len(store.list_events(doc.document_id)) == before


def test_moving_needs_a_real_document_and_a_real_collection(world) -> None:
    store, hr, _ = world
    doc = store.find_by_filename("payroll.pdf")
    with pytest.raises(CollectionNotFound):
        store.move_document(doc.document_id, "nope", actor_id="root")
    with pytest.raises(KeyError):
        store.move_document("no-such-document", hr.collection_id, actor_id="root")
    store.delete_document(doc.document_id, actor_id="root", actor_role="admin")
    with pytest.raises(KeyError):
        store.move_document(doc.document_id, DEFAULT_COLLECTION, actor_id="root")


# ── workspaces (projects) ────────────────────────────────────────────────────


def test_workspaces_are_listed_renamed_and_unique_per_organization(dsn) -> None:
    from ai_engineer_lab.rag.tenant_store import ProjectNameTaken, ProjectNotFound

    store = open_store(dsn)
    finance = store.create_project("Finance", created_by="alice", description="Money things")
    hr = store.create_project("HR", created_by="alice")
    assert [p.name for p in store.list_projects()] == ["Finance", "HR"]
    assert store.get_project(finance.project_id).description == "Money things"
    with pytest.raises(ProjectNameTaken):
        store.create_project("  finance ", created_by="bob")
    assert store.rename_project(hr.project_id, name="People Ops").name == "People Ops"
    with pytest.raises(ProjectNameTaken):
        store.rename_project(hr.project_id, name="Finance")
    open_store(dsn, tenant="org_b").create_project(
        "Finance", created_by="carol"
    )  # another organization may reuse it
    with pytest.raises(ProjectNotFound):
        open_store(dsn, tenant="org_b").get_project(finance.project_id)


def test_a_collection_can_be_created_inside_a_workspace_and_is_then_governed(dsn) -> None:
    from ai_engineer_lab.rag.tenant_store import ProjectNotFound

    store = open_store(dsn)
    finance = store.create_project("Finance", created_by="alice")
    inside = store.create_collection(
        "Payroll", created_by="alice", visibility=RESTRICTED, project_id=finance.project_id
    )
    org_wide = store.create_collection("Policies", created_by="alice", visibility=OPEN)

    assert (inside.project_id, inside.parent_type, inside.governed) == (
        finance.project_id,
        "project",
        True,
    )
    assert (org_wide.project_id, org_wide.governed) == (None, False)
    assert (
        next(
            p for p in store.list_projects() if p.project_id == finance.project_id
        ).collection_count
        == 1
    )
    with pytest.raises(ProjectNotFound):
        store.create_collection("Orphan", created_by="alice", project_id="nope")
    # An open collection inside a workspace is still governed for writes (the workspace decides who may change it).
    open_inside = store.create_collection(
        "Notices", created_by="alice", visibility=OPEN, project_id=finance.project_id
    )
    assert open_inside.governed and not open_inside.restricted


def test_a_collection_moves_into_and_out_of_a_workspace(dsn) -> None:
    from ai_engineer_lab.rag.tenant_store import ProjectNotFound

    store = open_store(dsn)
    finance = store.create_project("Finance", created_by="alice")
    coll = store.create_collection("Payroll", created_by="alice", visibility=RESTRICTED)
    moved = store.move_collection(coll.collection_id, finance.project_id)
    assert moved.project_id == finance.project_id
    assert store.get_collection(coll.collection_id).project_id == finance.project_id
    assert store.move_collection(coll.collection_id, None).project_id is None
    with pytest.raises(ProjectNotFound):
        store.move_collection(coll.collection_id, "nope")
    with pytest.raises(CollectionNotFound):
        store.move_collection("nope", None)
    with pytest.raises(ValueError):
        store.move_collection(DEFAULT_COLLECTION, finance.project_id)


def test_only_an_empty_workspace_can_be_deleted(dsn) -> None:
    from ai_engineer_lab.rag.tenant_store import ProjectNotEmpty, ProjectNotFound

    store = open_store(dsn)
    finance = store.create_project("Finance", created_by="alice")
    coll = store.create_collection("Payroll", created_by="alice", project_id=finance.project_id)
    with pytest.raises(ProjectNotEmpty):
        store.delete_project(finance.project_id)
    store.move_collection(coll.collection_id, None)
    store.delete_project(finance.project_id)
    with pytest.raises(ProjectNotFound):
        store.get_project(finance.project_id)
