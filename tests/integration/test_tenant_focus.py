"""Narrowing a search to a few documents, against a real PostgreSQL (the disposable stack; see tests/integration/conftest.py).

A follow-up question in a Documents conversation is searched first in the documents that conversation's answers cited
(rag/thread_focus.py), through ``TenantPgVectorStore.focused_on``. Its promise is the same as every other limit on a view: it can
only narrow. Naming a document never reaches one the person may not read, one in another organization, or one that did not exist
yet at the point in time being asked about. That is a SQL condition, so it is tested on a real database.
"""

from __future__ import annotations

import pytest
from test_collections import dsn, names, open_store, upload, world  # noqa: F401

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")


def ids_of(store) -> dict[str, str]:
    return {document.filename: document.document_id for document in store.list_documents()}


def both_kinds(view, query: str) -> tuple[set[str], set[str]]:
    """The files found by keyword search and by vector search: a limit has to hold for each."""
    return names(view.search_full_text(query, limit=10)), names(view.search(query, limit=10))


def test_a_focused_view_searches_only_the_documents_it_was_given(world) -> None:  # noqa: F811
    store, *_ = world
    ids = ids_of(store)
    # "holidays" is in two files: the unfocused store finds both, the focused view only the one it was given.
    assert names(store.search_full_text("holidays", limit=10)) == {"handbook.pdf", "tips.pdf"}
    assert both_kinds(store.focused_on([ids["handbook.pdf"]]), "holidays") == (
        {"handbook.pdf"},
        {"handbook.pdf"},
    )


def test_a_focused_view_may_name_several_documents(world) -> None:  # noqa: F811
    store, *_ = world
    ids = ids_of(store)
    focused = store.focused_on([ids["handbook.pdf"], ids["tips.pdf"]])
    assert names(focused.search_full_text("holidays", limit=10)) == {"handbook.pdf", "tips.pdf"}


def test_naming_no_document_finds_nothing(world) -> None:  # noqa: F811
    store, *_ = world
    assert both_kinds(store.focused_on([]), "holidays") == (set(), set())


def test_naming_a_document_that_is_not_there_finds_nothing(world) -> None:  # noqa: F811
    store, *_ = world
    assert both_kinds(store.focused_on(["no-such-document"]), "holidays") == (set(), set())


def test_naming_a_document_of_another_organization_reaches_nothing(dsn) -> None:  # noqa: F811
    theirs = open_store(dsn, "org_b")
    secret = upload(theirs, "theirs.pdf", "holidays secret plan")
    ours = open_store(dsn, "org_a")
    upload(ours, "ours.pdf", "holidays plan")

    assert both_kinds(ours.focused_on([secret.document_id]), "holidays plan") == (set(), set())
    assert names(theirs.focused_on([secret.document_id]).search_full_text("secret", limit=10)) == {
        "theirs.pdf"
    }


def test_naming_a_document_the_person_may_not_read_reaches_nothing_in_either_order(world) -> None:  # noqa: F811
    store, hr, _ = world
    payroll = ids_of(store)["payroll.pdf"]  # in the restricted HR collection

    assert both_kinds(store.visible_to([]).focused_on([payroll]), "salary payroll") == (
        set(),
        set(),
    )
    assert both_kinds(store.focused_on([payroll]).visible_to([]), "salary payroll") == (
        set(),
        set(),
    )
    # With the grant the person has, the same naming finds it: focusing narrows what they may read, it does not replace it.
    allowed = store.visible_to([hr.collection_id]).focused_on([payroll])
    assert both_kinds(allowed, "salary payroll") == ({"payroll.pdf"}, {"payroll.pdf"})


def test_focusing_again_keeps_only_what_both_name(world) -> None:  # noqa: F811
    store, *_ = world
    ids = ids_of(store)
    twice = store.focused_on([ids["handbook.pdf"], ids["tips.pdf"]]).focused_on(
        [ids["tips.pdf"], ids["payroll.pdf"]]
    )
    assert names(twice.search_full_text("holidays salary", limit=10)) == {"tips.pdf"}


def test_a_focused_view_keeps_the_point_in_time_whichever_is_asked_first(world) -> None:  # noqa: F811
    store, *_ = world
    before = store.corpus_seq()
    late = upload(store, "late.pdf", "addendum holidays")

    assert names(store.focused_on([late.document_id]).search_full_text("addendum", limit=10)) == {
        "late.pdf"
    }
    # The document did not exist yet at ``before``: naming it does not make it appear in that past.
    assert (
        names(
            store.as_of(before)
            .focused_on([late.document_id])
            .search_full_text("addendum", limit=10)
        )
        == set()
    )
    assert (
        names(
            store.focused_on([late.document_id])
            .as_of(before)
            .search_full_text("addendum", limit=10)
        )
        == set()
    )
