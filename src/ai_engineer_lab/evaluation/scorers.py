from __future__ import annotations

HEDGING_TERMS = {
    "maybe",
    "might",
    "possibly",
    "probably",
    "I think",
    "it seems",
    "not sure",
}


def response_length_words(text: str) -> int:
    return len(text.split())


def has_code_block(text: str) -> bool:
    return "```" in text


def contains_hedging(text: str) -> bool:
    lowered_text = text.lower()
    return any(term.lower() in lowered_text for term in HEDGING_TERMS)
