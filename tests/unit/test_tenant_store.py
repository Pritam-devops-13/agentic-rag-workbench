from __future__ import annotations

from typing import Any

from ai_engineer_lab.rag.tenant_store import TenantPgVectorStore


class StaticEmbedder:
    dimension = 3

    def embed_documents(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


class FakeResult:
    rowcount = 0

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.query = ""
        self.parameters: tuple[Any, ...] = ()

    def execute(self, query: str, parameters: tuple[Any, ...]):
        self.query = query
        self.parameters = parameters
        return FakeResult(self.rows)


def test_vector_search_always_filters_by_bound_tenant() -> None:
    connection = FakeConnection([])
    store = TenantPgVectorStore(connection, StaticEmbedder(), "org_tenant_a")  # type: ignore[arg-type]

    store.search("revenue", limit=3)

    assert "WHERE c.tenant_id = %s" in connection.query
    assert connection.parameters[1] == "org_tenant_a"


def test_full_text_search_always_filters_by_bound_tenant() -> None:
    connection = FakeConnection([])
    store = TenantPgVectorStore(connection, StaticEmbedder(), "org_tenant_b")  # type: ignore[arg-type]

    store.search_full_text("roadmap", limit=4)

    assert "WHERE c.tenant_id = %s" in connection.query
    assert connection.parameters[1] == "org_tenant_b"


LIVE = "c.valid_from_seq IS NOT NULL AND c.valid_to_seq IS NULL"


def test_searches_see_only_published_live_chunks_by_default() -> None:
    """Drafts (no valid_from_seq) and replaced or deleted text (a valid_to_seq) never reach an answer."""
    for search in ("search", "search_full_text"):
        connection = FakeConnection([])
        store = TenantPgVectorStore(connection, StaticEmbedder(), "org_a")  # type: ignore[arg-type]
        getattr(store, search)("refund", limit=2)
        assert LIVE in connection.query, search


def test_as_of_searches_the_corpus_as_it_was_at_that_change_number() -> None:
    connection = FakeConnection([])
    store = TenantPgVectorStore(connection, StaticEmbedder(), "org_a")  # type: ignore[arg-type]

    store.as_of(417).search("refund", limit=2)

    assert (
        "c.valid_from_seq <= %s AND (c.valid_to_seq IS NULL OR c.valid_to_seq > %s)"
        in connection.query
    )
    assert LIVE not in connection.query
    assert connection.parameters[1:4] == ("org_a", 417, 417)


def test_a_preview_swaps_one_document_s_published_version_for_the_draft() -> None:
    connection = FakeConnection([])
    store = TenantPgVectorStore(connection, StaticEmbedder(), "org_a")  # type: ignore[arg-type]

    store.previewing("doc-1", 3).search_full_text("refund", limit=2)

    assert (
        f"(({LIVE} AND c.document_id <> %s) OR (c.document_id = %s AND c.version = %s))"
        in connection.query
    )
    assert connection.parameters[1:5] == ("org_a", "doc-1", "doc-1", 3)


def test_results_carry_the_version_and_page_they_came_from() -> None:
    row = {
        "id": "c1", "text": "Refunds within 30 days.", "source": "fees.pdf#page=3", "chunk_index": 0,
        "metadata": {"filename": "fees.pdf", "location": "page=3"}, "document_id": "d1", "version": 2,
        "page_number": 3, "chunk_sha256": "ab", "content_sha256": "cd", "published_at": None, "similarity": 0.9,
    }  # fmt: skip
    store = TenantPgVectorStore(FakeConnection([row]), StaticEmbedder(), "org_a")  # type: ignore[arg-type]

    (result,) = store.search("refund", limit=1)

    assert result.metadata["filename"] == "fees.pdf"
    assert (result.metadata["document_id"], result.metadata["version"], result.metadata["page_number"]) == (
        "d1", 2, 3,
    )  # fmt: skip
    assert result.metadata["chunk_sha256"] == "ab"
