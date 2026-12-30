"""Document ingestion and deterministic chunking strategies.

This module stops at retrieval-ready chunks. Embeddings and pgvector storage
are handled by the storage layer so ingestion can be tested independently.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ai_engineer_lab.core._types import is_real_int

SUPPORTED_SUFFIXES = frozenset({".md", ".txt"})


class ChunkingStrategy(StrEnum):
    """Supported chunk-boundary strategies."""

    FIXED = "fixed"
    PARAGRAPH = "paragraph"


@dataclass(frozen=True)
class Document:
    """One UTF-8 source document and its provenance."""

    text: str
    source: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Chunk:
    """A retrieval-ready text chunk with stable identity and provenance."""

    id: str
    text: str
    source: str
    index: int
    start_char: int
    end_char: int
    strategy: ChunkingStrategy
    metadata: dict[str, Any] = field(default_factory=dict)


def load_documents(directory: str | Path) -> list[Document]:
    """Load non-empty Markdown and text files recursively in stable order."""
    root = Path(directory)
    if not root.exists():
        raise FileNotFoundError(f"document directory does not exist: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"document path is not a directory: {root}")

    documents: list[Document] = []
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        relative_source = path.relative_to(root).as_posix()
        documents.append(
            Document(
                text=text,
                source=relative_source,
                metadata={"file_type": path.suffix.lower().lstrip(".")},
            )
        )
    return documents


def chunk_document(
    document: Document,
    *,
    strategy: ChunkingStrategy | str = ChunkingStrategy.PARAGRAPH,
    chunk_size: int = 800,
    chunk_overlap: int = 100,
) -> list[Chunk]:
    """Split one document and preserve source and character-offset metadata."""
    selected_strategy = ChunkingStrategy(strategy)
    _validate_chunk_parameters(chunk_size, chunk_overlap)

    if selected_strategy is ChunkingStrategy.FIXED:
        spans = _fixed_spans(document.text, chunk_size, chunk_overlap)
    else:
        spans = _paragraph_spans(document.text, chunk_size, chunk_overlap)

    return [
        _make_chunk(document, selected_strategy, index, start, end)
        for index, (start, end) in enumerate(spans)
    ]


def ingest_documents(
    directory: str | Path,
    *,
    strategy: ChunkingStrategy | str = ChunkingStrategy.PARAGRAPH,
    chunk_size: int = 800,
    chunk_overlap: int = 100,
) -> list[Chunk]:
    """Load a directory and chunk every supported document."""
    return [
        chunk
        for document in load_documents(directory)
        for chunk in chunk_document(
            document,
            strategy=strategy,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
    ]


def _validate_chunk_parameters(chunk_size: int, chunk_overlap: int) -> None:
    if not is_real_int(chunk_size) or chunk_size <= 0:
        raise ValueError("chunk_size must be greater than zero")
    if not is_real_int(chunk_overlap) or chunk_overlap < 0:
        raise ValueError("chunk_overlap cannot be negative")
    if chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be smaller than chunk_size")


def _fixed_span_bounds(length: int, chunk_size: int, chunk_overlap: int) -> list[tuple[int, int]]:
    step = chunk_size - chunk_overlap
    spans: list[tuple[int, int]] = []
    for start in range(0, length, step):
        end = min(start + chunk_size, length)
        spans.append((start, end))
        if end == length:
            break
    return spans


def _fixed_spans(text: str, chunk_size: int, chunk_overlap: int) -> list[tuple[int, int]]:
    return [
        (start, end)
        for start, end in _fixed_span_bounds(len(text), chunk_size, chunk_overlap)
        if text[start:end].strip()
    ]


def _trimmed_span(text: str, start: int, end: int) -> tuple[int, int] | None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if start < end else None


def _paragraph_spans(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
) -> list[tuple[int, int]]:
    """Prefer paragraph boundaries and fall back to fixed spans for long blocks."""
    paragraphs: list[tuple[int, int]] = []
    pos = 0
    for sep in re.finditer(r"\n\s*\n", text):
        if (span := _trimmed_span(text, pos, sep.start())) is not None:
            paragraphs.append(span)
        pos = sep.end()
    if (tail := _trimmed_span(text, pos, len(text))) is not None:
        paragraphs.append(tail)
    if not paragraphs:
        return []

    spans: list[tuple[int, int]] = []
    current_start, current_end = paragraphs[0]
    for paragraph_start, paragraph_end in paragraphs[1:]:
        if paragraph_end - current_start <= chunk_size:
            current_end = paragraph_end
            continue
        spans.extend(_bounded_span(current_start, current_end, chunk_size, chunk_overlap))
        overlap_start = _word_aligned_overlap_start(text, current_end, current_start, chunk_overlap)
        current_start = min(overlap_start, paragraph_start)
        current_end = paragraph_end
    spans.extend(_bounded_span(current_start, current_end, chunk_size, chunk_overlap))
    return _deduplicate_spans(spans)


def _bounded_span(
    start: int,
    end: int,
    chunk_size: int,
    chunk_overlap: int,
) -> list[tuple[int, int]]:
    if end - start <= chunk_size:
        return [(start, end)]
    return [
        (start + relative_start, start + relative_end)
        for relative_start, relative_end in _fixed_span_bounds(
            end - start,
            chunk_size,
            chunk_overlap,
        )
    ]


def _word_aligned_overlap_start(
    text: str,
    previous_end: int,
    lower_bound: int,
    chunk_overlap: int,
) -> int:
    if chunk_overlap == 0:
        return previous_end
    target = max(lower_bound, previous_end - chunk_overlap)
    next_space = text.find(" ", target, previous_end)
    return next_space + 1 if next_space != -1 else target


def _deduplicate_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return list(dict.fromkeys(spans))


def _make_chunk(
    document: Document,
    strategy: ChunkingStrategy,
    index: int,
    start: int,
    end: int,
) -> Chunk:
    text = document.text[start:end].strip()
    identity = f"{document.source}\0{strategy}\0{index}\0{text}".encode()
    chunk_id = hashlib.sha256(identity).hexdigest()[:24]
    return Chunk(
        id=chunk_id,
        text=text,
        source=document.source,
        index=index,
        start_char=start,
        end_char=end,
        strategy=strategy,
        metadata={**document.metadata, "source": document.source},
    )
