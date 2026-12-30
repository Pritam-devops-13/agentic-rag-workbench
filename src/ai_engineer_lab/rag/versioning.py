"""The rules that make a document versioned: what counts as "the same document", what counts as "the same chunk".

* **Identity.** The same file name in the same organization is the same document; uploading it again with other
  content makes the next version. Names are compared after Unicode normalisation, trimming and case folding, so
  ``Fee Structure.pdf`` and ``fee structure.PDF`` are one document.
* **Change detection.** A file whose SHA-256 equals the current version's changes nothing. Inside a new version a
  chunk whose text hash and embedding model match a chunk the document already had keeps that chunk's vector, so
  only changed text is embedded again.
* **History.** Every version, and every deletion, takes the next number of one global sequence (``corpus_seq``). A
  chunk is live from the number of the version that wrote it until the number that replaced or deleted it, so the
  corpus as it was at any moment is ``valid_from_seq <= n < valid_to_seq`` and an answer can be traced to exactly
  the text it was given.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from ai_engineer_lab.core._types import is_real_int


class Change(StrEnum):
    CREATED = "created"  # the first version of a name in the organization
    UPDATED = "updated"  # new content under an existing name
    RESTORED = "restored"  # content uploaded again under a name whose document had been deleted
    # Identical to the current version: nothing written (never stored in history).
    UNCHANGED = "unchanged"
    DELETED = "deleted"  # a tombstone: out of search, history kept


def filename_key(filename: str) -> str:
    """The identity of a document within its organization."""
    key = unicodedata.normalize("NFC", filename).strip().casefold()
    if not key:
        raise ValueError("a file name is required")
    return key


def document_id_for(tenant_id: str, key: str) -> str:
    """Stable for every version of a name. (Documents indexed before versioning keep the ids they had.)"""
    return hashlib.sha256(f"{tenant_id}\0name\0{key}".encode()).hexdigest()[:32]


def chunk_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def embedding_model_id(embedder: object) -> str:
    """Vectors are reusable only between chunks embedded by the same model with the same dimension."""
    explicit = getattr(embedder, "model_id", None)
    name = explicit if isinstance(explicit, str) and explicit else type(embedder).__name__
    return f"{name}:{getattr(embedder, 'dimension', '?')}"


def page_number(metadata: Mapping[str, Any]) -> int | None:
    """The page (PDF) or slide (presentation) a chunk came from; None for formats without pages."""
    for key in ("page", "slide"):
        value = metadata.get(key)
        if is_real_int(value) and value > 0:
            return value
        if isinstance(value, str) and value.isdigit() and int(value) > 0:
            return int(value)
    return None


def page_count(sections: list[Mapping[str, Any]]) -> int | None:
    """Pages (or slides) in the extracted file, or None when the format has none."""
    pages = {number for metadata in sections if (number := page_number(metadata)) is not None}
    return max(pages) if pages else None

