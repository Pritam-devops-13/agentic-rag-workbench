"""Following a conversation about documents: what a follow-up question means, and where to look for its answer first.

"Give me only the key facts", asked after a question about the Apple profile, has no subject of its own. Searched on its own, across
every document the person may read, it matched an unrelated paper as well and the answer mixed the two. Two things fix that, and
neither widens what the person may read:

* **The question is made to stand on its own** (``standalone_question``): one short model call fills in what a follow-up leaves
  out ("key facts" becomes "key facts about Apple Inc."). The result is only used to search and to tell the model what was meant;
  the person's own words are still the question.
* **The thread's documents are searched first** (``Thread.documents``): the documents the conversation's recent answers cited.
  They are not the only place looked in. Everything the person may read is searched too, and a passage from outside the thread
  joins the answer when it is itself relevant (``merge_focus``), so a question that spans the thread's documents and others
  ("compare Apple with Microsoft") can see both, and a thread never traps a question that moved on. If nothing relevant is in the
  thread's documents at all, the answer is drawn from everything, as for a first question.

Who may read what is not decided here. The documents named by a thread are narrowed *inside* the view the route already limited to
the caller's collections (``TenantPgVectorStore.focused_on`` can only narrow), and they come from the conversation the server saved,
never from the request.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from ai_engineer_lab.clients.style_call import create_with_style

logger = logging.getLogger(__name__)

# The documents of the latest answers are searched first: this many answers back, and at most this many documents. The screen reads
# the same rule from the answers it shows (frontend/src/lib/document-chat.ts, ``focusDocuments``), so keep the two together.
FOCUS_TURNS = 3
FOCUS_DOCUMENTS = 5
# What the rewrite is shown of the conversation: the latest questions, and the start of each answer (enough to name the subject).
REWRITE_TURNS = 2
REWRITE_ANSWER_CHARS = 600
MAX_STANDALONE_CHARS = 500
REWRITE_MAX_TOKENS = 160  # a question is a sentence; raised to a model's own least output length when it has one

REWRITE_PROMPT = (
    "You rewrite a person's latest question so that it can be understood on its own, to search their documents. Use the "
    "conversation only to fill in what the question leaves out: what 'it', 'they' or 'that' refers to, or a subject it does not "
    "name. Keep the person's meaning and language. Do not answer it, add facts, or widen it. If the question already stands on "
    "its own (for example it starts a new topic), return it exactly as written. Reply with the question only."
)


@dataclass(frozen=True)
class FocusDocument:
    document_id: str
    filename: str


@dataclass(frozen=True)
class Thread:
    """What a conversation already holds that a follow-up can lean on."""

    # (question, answer) of the latest turns, oldest first.
    recent: tuple[tuple[str, str], ...]
    # The documents the latest answers cited, most recent first.
    documents: tuple[FocusDocument, ...]


def _collect_focus_documents(turns: Sequence[tuple[str, str, Any]]) -> tuple[FocusDocument, ...]:
    documents: dict[str, FocusDocument] = {}
    for _, _, metadata in reversed(turns[-FOCUS_TURNS:]):
        citations = metadata.get("citations") if isinstance(metadata, dict) else None
        if not isinstance(citations, list):
            continue
        for item in citations:
            if not isinstance(item, dict) or item.get("cited") is False:
                continue
            document_id, filename = item.get("document_id"), item.get("filename")
            if isinstance(document_id, str) and document_id and isinstance(filename, str):
                documents.setdefault(document_id, FocusDocument(document_id, filename))
    return tuple(list(documents.values())[:FOCUS_DOCUMENTS])


def thread_from(messages: Sequence[Any]) -> Thread | None:
    """The thread in a conversation's saved messages (oldest first), or None when it has no answered question yet.

    A question counts with the answer that follows it. The documents are those the answers cited (a passage the answer did not
    refer to is not what it stood on), as saved: ``document_id`` and ``cited`` in the answer's ``citations``. An answer saved before
    the server said which passages it cited counts all of its passages.
    """
    turns: list[tuple[str, str, Any]] = []
    index = 0
    while index < len(messages) - 1:
        question, answer = messages[index], messages[index + 1]
        if question.role == "user" and answer.role == "assistant":
            turns.append((question.content, answer.content, answer.metadata))
            index += 2
        else:
            index += 1
    if not turns:
        return None
    return Thread(
        recent=tuple((q, a) for q, a, _ in turns[-REWRITE_TURNS:]),
        documents=_collect_focus_documents(turns),
    )


@dataclass(frozen=True)
class Standalone:
    """The result of asking for a question to be made self-contained."""

    # The question as it stands on its own; None when it already did, or when the model could not be asked (the person's own words
    # are then used, exactly as before).
    question: str | None
    # What that call used, to be counted with the answer's: None for a provider that reports nothing.
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


def standalone_question(
    llm_client: Any,
    *,
    model: str,
    thread: Thread,
    question: str,
    min_output_tokens: int | None = None,
) -> Standalone:
    """Ask the model to write ``question`` so it can be understood without ``thread``. Never raises: this is a help to the search,
    and a model that cannot be asked, or says nothing usable, leaves the question as the person wrote it.

    It costs one short call (a couple of hundred tokens in, a sentence out) and is made only for a follow-up. That is far less than
    what it saves: an answer that drew on the wrong documents is paid for in full (every passage sent, every token written) and
    then asked again.
    """
    shown = "\n\n".join(
        f"Q: {q}\nA: {a[:REWRITE_ANSWER_CHARS]}{'…' if len(a) > REWRITE_ANSWER_CHARS else ''}"
        for q, a in thread.recent
    )
    messages = [
        {"role": "system", "content": REWRITE_PROMPT},
        {
            "role": "user",
            "content": f"Conversation so far:\n{shown}\n\nLatest question: {question}\n\nStandalone question:",
        },
    ]
    try:
        response, _, _ = create_with_style(
            llm_client,
            model=model,
            messages=messages,
            style=None,
            unstyled={
                "temperature": 0,
                "max_tokens": max(REWRITE_MAX_TOKENS, min_output_tokens or 0),
            },
        )
        if not response.choices:
            return Standalone(None)
        text = response.choices[0].message.content or ""
    except Exception:
        logger.warning("could not rewrite a follow-up question; using it as written", exc_info=True)
        return Standalone(None)
    usage = getattr(response, "usage", None)
    return Standalone(
        _clean(text, question),
        input_tokens=getattr(usage, "prompt_tokens", None),
        output_tokens=getattr(usage, "completion_tokens", None),
        total_tokens=getattr(usage, "total_tokens", None),
    )


def merge_focus(
    focused: Sequence[Any],
    broad: Sequence[Any],
    *,
    thread_documents: Collection[str],
    min_score: float,
    limit: int,
) -> tuple[list[Any], bool]:
    """The passages an answer is drawn from when the thread's documents hold something relevant: ``(passages, widened)``.

    ``focused`` is the search inside the thread's documents, ``broad`` the same search across everything the person may read
    (both hybrid results with ``chunk_id``, ``rerank_score`` and ``metadata``; the scores are the same measure, so they compare).
    The thread's passages all take part. A passage from outside it takes part only if it scores at least ``min_score`` itself, so
    an unrelated document never dilutes an answer just because the search was widened. They are then ranked by relevance, the
    thread's passage first when two are equal: the thread earns a place, not priority, so a question that has moved on is not
    held in it by a weaker match. ``widened`` says whether any passage from outside the thread was kept.
    """
    ranked: list[tuple[Any, bool]] = [(item, True) for item in focused]
    taken = {item.chunk_id for item in focused}
    for item in broad:
        # The thread's own passages are already in ``focused``, found by a search that was only about them.
        if item.chunk_id in taken or item.metadata.get("document_id") in thread_documents:
            continue
        if item.rerank_score >= min_score:
            ranked.append((item, False))
            taken.add(item.chunk_id)
    ranked.sort(key=lambda pair: (-pair[0].rerank_score, not pair[1]))  # stable: ties keep the search's own order
    kept = ranked[:limit]
    return [item for item, _ in kept], any(not own for _, own in kept)


def _clean(text: str, original: str) -> str | None:
    """The model's reply as one question, or None when it says nothing new."""
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    for label in ("standalone question:", "question:"):
        if line.lower().startswith(label):
            line = line[len(label) :].strip()
    line = line.strip("\"'“”").strip()[:MAX_STANDALONE_CHARS]
    if not line or " ".join(line.split()).casefold() == " ".join(original.split()).casefold():
        return None
    return line
