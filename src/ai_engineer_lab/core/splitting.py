"""How a document is split into passages, and the rules a choice of splitting must follow.

One place says what is allowed, so the server's own default (``Settings``), a person's choice on the Documents screen, and a
background job that carries that choice all enforce the same rules and say the same thing when they refuse. The screen reads the
limits from the server (``GET /rag/retrieval-options``) instead of keeping its own copy.

Sizes are in characters, because that is what ``rag/chunking.py`` cuts by. A rule of thumb for English is four characters to a
token, which the screen uses to show an estimate; it is not a tokenizer.

Why these limits (web research, 2026-12-07; none of the sources benchmarks them on this corpus, so they are starting points):

* Overlap: 10 to 20 percent of the passage is the usual advice (LangChain's chunking guide, Weaviate, Unstructured). Azure AI
  Search starts at 25 percent (512 tokens with 128 overlap), Vertex AI RAG Engine defaults to 25 percent (1,024 with 256), and
  Cloudflare AI Search allows up to 30. Above that, passages are mostly copies of each other: more passages to embed and search, and
  near-identical ones competing for the same few slots in an answer. So the limit here is 25 percent, the highest any of them
  recommends, and the screen points people to 10 to 20.
* Length: Azure recommends 512 tokens (about 2,000 characters); Vertex defaults to 1,024 tokens (about 4,000); common advice is 256 to
  512 tokens for question answering. 200 characters is a sentence or two, and 4,000 is Vertex's default, so that is the range.
  The server default stays 1,200 characters (about 300 tokens, with 12.5 percent overlap).
"""

from __future__ import annotations

from dataclasses import dataclass

from ai_engineer_lab.core._types import is_real_int

MIN_CHUNK_SIZE = 200
MAX_CHUNK_SIZE = 4000
MAX_OVERLAP_SHARE = 0.25  # of the passage length
RECOMMENDED_OVERLAP_SHARE = (
    0.10,
    0.20,
)  # what the screen suggests; only MAX_OVERLAP_SHARE is enforced
CHARS_PER_TOKEN = 4


class SplittingError(ValueError):
    """A choice of passage length and overlap that the rules refuse. The message is for the person who chose it."""


@dataclass(frozen=True)
class Splitting:
    """Passage length and overlap, in characters, as a document was (or is to be) split."""

    chunk_size: int
    chunk_overlap: int


def max_overlap(chunk_size: int) -> int:
    """The most overlap a passage of ``chunk_size`` characters may have, in characters."""
    return int(chunk_size * MAX_OVERLAP_SHARE)


def problem_with(chunk_size: int, chunk_overlap: int) -> str | None:
    """Why this length and overlap are refused, or None when they are allowed."""
    if not MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE:
        return (
            f"Passage length must be between {MIN_CHUNK_SIZE:,} and {MAX_CHUNK_SIZE:,} characters "
            f"(you chose {chunk_size:,})."
        )
    if chunk_overlap < 0:
        return "Overlap cannot be negative."
    if chunk_overlap > max_overlap(chunk_size):
        return (
            f"Overlap can be at most {round(MAX_OVERLAP_SHARE * 100)}% of the passage length: "
            f"{max_overlap(chunk_size):,} characters for passages of {chunk_size:,} (you chose {chunk_overlap:,})."
        )
    return None


def validated(chunk_size: int, chunk_overlap: int) -> Splitting:
    """The splitting, or ``SplittingError`` saying why not."""
    message = problem_with(chunk_size, chunk_overlap)
    if message is not None:
        raise SplittingError(message)
    return Splitting(chunk_size, chunk_overlap)


def requested(chunk_size: int | None, chunk_overlap: int | None) -> Splitting | None:
    """A person's choice, from the two fields of a request: None when they made none, an error when it is half of one.

    Both or neither: a length given alone would leave the overlap to be guessed, and a guess that broke the rule (200 characters
    with the server's 150 overlap) would be refused for something the person never chose.
    """
    if chunk_size is None and chunk_overlap is None:
        return None
    if chunk_size is None or chunk_overlap is None:
        raise SplittingError("Give both the passage length and the overlap, or neither.")
    return validated(chunk_size, chunk_overlap)


def from_payload(raw: object) -> Splitting | None:
    """The splitting a queued job carries (``{"chunk_size": n, "chunk_overlap": m}``), checked again by the worker."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SplittingError("The saved splitting is not readable.")
    size, overlap = raw.get("chunk_size"), raw.get("chunk_overlap")
    if not is_real_int(size) or not is_real_int(overlap):
        raise SplittingError("The saved splitting is not readable.")
    return validated(size, overlap)


def to_payload(splitting: Splitting) -> dict[str, int]:
    return {"chunk_size": splitting.chunk_size, "chunk_overlap": splitting.chunk_overlap}


def server_default(settings: object) -> Splitting:
    """The splitting the server applies when a person chooses none (``RAG_CHUNK_SIZE`` and ``RAG_CHUNK_OVERLAP``)."""
    return Splitting(int(settings.rag_chunk_size), int(settings.rag_chunk_overlap))  # type: ignore[attr-defined]


def approximate_tokens(characters: int) -> int:
    return -(-characters // CHARS_PER_TOKEN)
