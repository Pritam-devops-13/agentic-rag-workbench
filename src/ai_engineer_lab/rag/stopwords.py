"""Words that say nothing about what a question is about, left out of the lexical parts of retrieval.

"What about CampusMind?" asks about one thing; "what" and "about" are in every passage ever written, so counting them as
query terms makes a passage that merely contains them look as relevant as one that names the thing asked about. The
local reranker and the hashing embedder both work on words alone, so both drop these.

The list is deliberately short and holds only function words (articles, pronouns, auxiliaries, common prepositions,
question words). It keeps the words a contract or policy turns on: negations (``not``, ``no``), obligations (``must``,
``shall``, ``may``, ``can``, ``will``), quantities (``all``, ``any``, ``only``, ``each``) and order (``before``, ``after``).
A semantic embedding model does not need any of this; it is for the lexical stand-ins.
"""

from __future__ import annotations

from collections.abc import Iterable

STOP_WORDS: frozenset[str] = frozenset(
    {
        "a", "about", "am", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "did", "do", "does", "doing", "for", "from", "had", "has", "have", "having", "he", "her",
        "here", "hers", "him", "his", "how", "i", "if", "in", "into", "is", "it", "its", "me", "my",
        "of", "on", "or", "our", "she", "so", "than", "that", "the", "their", "them", "then",
        "there", "these", "they", "this", "those", "to", "was", "we", "were", "what", "when",
        "where", "which", "while", "who", "whom", "whose", "why", "with", "you", "your",
    }
)  # fmt: skip


def without_stop_words(tokens: Iterable[str]) -> list[str]:
    """The tokens that are not stop words, in their order."""
    return [token for token in tokens if token not in STOP_WORDS]


def content_tokens(tokens: Iterable[str]) -> list[str]:
    """``tokens`` without the stop words, or all of them when nothing else is left.

    Text made only of stop words ("to be or not to be" keeps ``not``, but "what is it" does not) must still be
    searchable and embeddable, so it is kept whole rather than reduced to nothing.
    """
    kept = list(tokens)
    content = without_stop_words(kept)
    return content or kept
