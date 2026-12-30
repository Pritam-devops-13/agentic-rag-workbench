from __future__ import annotations

import pytest
from ai_engineer_lab.rag.citations import cited_numbers


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Revenue was 42 million [1].", {1}),
        ("Both agree [2][3].", {2, 3}),
        ("Both agree [1, 3] and [2,4].", {1, 2, 3, 4}),
        ("A range [2-4] counts every passage in it.", {2, 3, 4}),
        ("An en dash range [2–3].", {2, 3}),
        ("Spaces inside the bracket [ 2 ] are fine.", {2}),
        ("A number the model was never shown [9] cites nothing.", set()),
        ("Zero is not a passage [0].", set()),
        ("A huge number [12345] is not a passage either.", set()),
        ("A huge range [1-999] stops at the passages that exist.", {1, 2, 3, 4, 5}),
        ("A backwards range [4-2] cites nothing.", set()),
        ("The documents do not contain enough information.", set()),
        ("Brackets that are not numbers [see above] and [a1] are ignored.", set()),
        ("", set()),
    ],
)
def test_it_reads_the_passage_numbers_an_answer_cites(answer: str, expected: set[int]) -> None:
    assert cited_numbers(answer, 5) == expected


def test_it_ignores_numbers_beyond_the_passages_that_were_shown() -> None:
    assert cited_numbers("Uses [1], [2] and [3].", 2) == {1, 2}
