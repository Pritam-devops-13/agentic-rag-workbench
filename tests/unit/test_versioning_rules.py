"""The rules that decide what is "the same document" and "the same chunk" (rag/versioning.py)."""

from __future__ import annotations

import pytest

from ai_engineer_lab.rag.versioning import (
    chunk_sha256,
    document_id_for,
    embedding_model_id,
    filename_key,
    page_count,
    page_number,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "a, b",
    [
        ("Fee Structure.pdf", "  fee structure.PDF "),
        ("Straße.pdf", "STRASSE.pdf"),  # case folding, not lower()
        ("Café.docx", "Café.docx"),  # combining accent = precomposed
    ],
)
def test_names_that_people_consider_the_same_are_one_document(a, b) -> None:
    assert filename_key(a) == filename_key(b)
    assert document_id_for("org", filename_key(a)) == document_id_for("org", filename_key(b))


def test_the_same_name_in_two_organizations_is_two_documents() -> None:
    key = filename_key("Policy.pdf")
    assert document_id_for("org_a", key) != document_id_for("org_b", key)


def test_an_empty_name_is_refused() -> None:
    with pytest.raises(ValueError):
        filename_key("   ")


def test_a_chunk_is_identified_by_its_exact_text() -> None:
    assert chunk_sha256("Refund within 15 days.") != chunk_sha256("Refund within 30 days.")
    assert chunk_sha256("x") == chunk_sha256("x")


def test_vectors_are_reusable_only_within_one_model_and_dimension() -> None:
    class A:
        dimension = 128

    class B:
        dimension = 256

    class Named:
        model_id = "text-embedding-3-small"
        dimension = 1536

    assert embedding_model_id(A()) == "A:128" and embedding_model_id(B()) == "B:256"
    assert embedding_model_id(Named()) == "text-embedding-3-small:1536"


@pytest.mark.parametrize(
    "metadata, expected",
    [({"page": 3}, 3), ({"slide": 2}, 2), ({"page": "7"}, 7), ({"sheet": "Q1"}, None), ({"page": 0}, None),
     ({"page": True}, None), ({}, None)],
)  # fmt: skip
def test_page_numbers_come_from_pages_and_slides_only(metadata, expected) -> None:
    assert page_number(metadata) == expected


def test_page_count_is_the_last_page_seen() -> None:
    assert page_count([{"page": 1}, {"page": 4}, {"page": 2}]) == 4
    assert page_count([{"sheet": "A"}]) is None
