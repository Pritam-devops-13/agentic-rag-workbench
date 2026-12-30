from __future__ import annotations

from pathlib import Path

import pytest

from ai_engineer_lab.rag.chunking import (
    ChunkingStrategy,
    Document,
    chunk_document,
    ingest_documents,
    load_documents,
)


def test_loader_reads_supported_files_recursively_and_skips_empty(tmp_path: Path) -> None:
    (tmp_path / "nested").mkdir()
    (tmp_path / "b.txt").write_text("Second document", encoding="utf-8")
    (tmp_path / "nested" / "a.md").write_text("# First\n\nDocument", encoding="utf-8")
    (tmp_path / "empty.md").write_text("  ", encoding="utf-8")
    (tmp_path / "ignored.json").write_text("{}", encoding="utf-8")

    documents = load_documents(tmp_path)

    assert [document.source for document in documents] == ["b.txt", "nested/a.md"]
    assert documents[1].metadata == {"file_type": "md"}


def test_fixed_chunking_applies_overlap_and_stable_ids() -> None:
    document = Document(text="abcdefghij", source="letters.txt")

    chunks = chunk_document(
        document,
        strategy=ChunkingStrategy.FIXED,
        chunk_size=6,
        chunk_overlap=2,
    )
    repeated = chunk_document(document, strategy="fixed", chunk_size=6, chunk_overlap=2)

    assert [chunk.text for chunk in chunks] == ["abcdef", "efghij"]
    assert [(chunk.start_char, chunk.end_char) for chunk in chunks] == [
        (0, 6),
        (4, 10),
    ]
    assert [chunk.id for chunk in chunks] == [chunk.id for chunk in repeated]


def test_paragraph_chunking_prefers_natural_boundaries() -> None:
    text = "First short paragraph.\n\nSecond short paragraph.\n\nThird paragraph."
    document = Document(text=text, source="paragraphs.md")

    chunks = chunk_document(
        document,
        strategy="paragraph",
        chunk_size=48,
        chunk_overlap=0,
    )

    assert [chunk.text for chunk in chunks] == [
        "First short paragraph.\n\nSecond short paragraph.",
        "Third paragraph.",
    ]
    assert all(len(chunk.text) <= 48 for chunk in chunks)


def test_ingestion_preserves_source_metadata(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text("A retrieval guide with useful content.", encoding="utf-8")

    chunks = ingest_documents(tmp_path, strategy="fixed", chunk_size=20, chunk_overlap=5)

    assert chunks
    assert {chunk.source for chunk in chunks} == {"guide.md"}
    assert all(chunk.metadata["source"] == "guide.md" for chunk in chunks)


@pytest.mark.parametrize(
    ("chunk_size", "overlap", "message"),
    [(0, 0, "greater than zero"), (10, -1, "cannot be negative"), (10, 10, "smaller")],
)
def test_invalid_chunk_parameters_are_rejected(
    chunk_size: int,
    overlap: int,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        chunk_document(
            Document(text="content", source="source.txt"),
            chunk_size=chunk_size,
            chunk_overlap=overlap,
        )
