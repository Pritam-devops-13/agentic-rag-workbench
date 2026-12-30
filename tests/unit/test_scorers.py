from __future__ import annotations

from ai_engineer_lab.evaluation.scorers import (
    contains_hedging,
    has_code_block,
    response_length_words,
)


def test_response_length_words() -> None:
    assert response_length_words("MLflow tracks experiments") == 3


def test_has_code_block() -> None:
    assert has_code_block("```python\nprint('hello')\n```") is True
    assert has_code_block("plain text") is False


def test_contains_hedging() -> None:
    assert contains_hedging("This might work") is True
    assert contains_hedging("This will work") is False
