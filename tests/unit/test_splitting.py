"""The rules for how a document may be split into passages, and that every place that takes a choice enforces the same ones."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.splitting import (
    MAX_CHUNK_SIZE,
    MAX_OVERLAP_SHARE,
    MIN_CHUNK_SIZE,
    Splitting,
    SplittingError,
    approximate_tokens,
    from_payload,
    max_overlap,
    problem_with,
    requested,
    server_default,
    to_payload,
    validated,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("size", "overlap"),
    [
        (1200, 150),  # the server default: 12.5 percent
        (MIN_CHUNK_SIZE, 0),
        (MIN_CHUNK_SIZE, 50),  # exactly 25 percent of the shortest passage
        (MAX_CHUNK_SIZE, 1000),  # exactly 25 percent of the longest
        (1000, 250),
        (1000, 0),  # no overlap at all is allowed: some corpora do best without
    ],
)
def test_these_are_allowed(size: int, overlap: int) -> None:
    assert problem_with(size, overlap) is None
    assert validated(size, overlap) == Splitting(size, overlap)


@pytest.mark.parametrize(
    ("size", "overlap", "says"),
    [
        (MIN_CHUNK_SIZE - 1, 0, "between 200 and 4,000"),
        (MAX_CHUNK_SIZE + 1, 0, "between 200 and 4,000"),
        (0, 0, "between 200 and 4,000"),
        (-5, 0, "between 200 and 4,000"),
        (1000, -1, "negative"),
        (1000, 251, "at most 25%"),  # one character over the limit
        (1000, 1000, "at most 25%"),  # as long as the passage itself
        (1000, 5000, "at most 25%"),  # longer than the passage
        (200, 51, "at most 25%"),
    ],
)
def test_these_are_refused_with_a_reason_a_person_can_act_on(
    size: int, overlap: int, says: str
) -> None:
    message = problem_with(size, overlap)

    assert message is not None and says in message
    with pytest.raises(SplittingError, match=says):
        validated(size, overlap)


def test_the_refusal_says_how_much_overlap_would_be_allowed() -> None:
    message = problem_with(1200, 400)

    assert (
        message is not None
        and "300 characters" in message
        and "1,200" in message
        and "400" in message
    )


def test_the_most_overlap_is_a_quarter_of_the_length_rounded_down() -> None:
    assert MAX_OVERLAP_SHARE == 0.25
    assert [max_overlap(size) for size in (200, 1200, 1001, 4000)] == [50, 300, 250, 1000]


def test_a_length_is_checked_before_the_overlap_so_the_first_reason_is_the_length() -> None:
    message = problem_with(50, 9999)

    assert message is not None and "between 200 and 4,000" in message


class TestARequest:
    def test_neither_field_is_no_choice(self) -> None:
        assert requested(None, None) is None

    def test_both_fields_are_a_choice(self) -> None:
        assert requested(600, 60) == Splitting(600, 60)

    @pytest.mark.parametrize("given", [(600, None), (None, 60)])
    def test_one_field_alone_is_refused_not_guessed(
        self, given: tuple[int | None, int | None]
    ) -> None:
        with pytest.raises(SplittingError, match="both"):
            requested(*given)

    def test_a_choice_that_breaks_the_rules_is_refused(self) -> None:
        with pytest.raises(SplittingError, match="at most 25%"):
            requested(600, 300)

    def test_a_zero_overlap_is_a_choice_not_an_absent_field(self) -> None:
        assert requested(600, 0) == Splitting(600, 0)


class TestWhatAQueuedJobCarries:
    def test_it_round_trips(self) -> None:
        assert from_payload(to_payload(Splitting(600, 60))) == Splitting(600, 60)

    def test_nothing_carried_is_no_choice(self) -> None:
        assert from_payload(None) is None

    @pytest.mark.parametrize(
        "raw",
        [
            "600/60",
            [600, 60],
            {},
            {"chunk_size": 600},
            {"chunk_overlap": 60},
            {"chunk_size": "600", "chunk_overlap": 60},
            {"chunk_size": 600.0, "chunk_overlap": 60},
            {
                "chunk_size": True,
                "chunk_overlap": 0,
            },  # a bool is an int in Python, and is not a length
            {"chunk_size": 600, "chunk_overlap": None},
        ],
    )
    def test_what_is_not_two_whole_numbers_is_refused(self, raw: object) -> None:
        with pytest.raises(SplittingError, match="not readable"):
            from_payload(raw)

    def test_the_rules_apply_again_because_a_payload_is_not_trusted(self) -> None:
        with pytest.raises(SplittingError, match="at most 25%"):
            from_payload({"chunk_size": 600, "chunk_overlap": 599})


def test_the_servers_own_default_follows_the_same_rules() -> None:
    settings = Settings(_env_file=None)

    assert server_default(settings) == Splitting(1200, 150)
    assert problem_with(settings.rag_chunk_size, settings.rag_chunk_overlap) is None


@pytest.mark.parametrize(
    "values",
    [
        {"rag_chunk_size": 1200, "rag_chunk_overlap": 301},  # over a quarter
        {
            "rag_chunk_size": 1200,
            "rag_chunk_overlap": 1200,
        },  # the old rule (smaller than the length) let 1199 through
        {"rag_chunk_size": 1200, "rag_chunk_overlap": 1199},
        {"rag_chunk_size": MIN_CHUNK_SIZE - 1, "rag_chunk_overlap": 0},
        {"rag_chunk_size": MAX_CHUNK_SIZE + 1, "rag_chunk_overlap": 0},
    ],
)
def test_the_server_refuses_to_start_with_a_default_that_breaks_the_rules(
    values: dict[str, int],
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)


def test_the_startup_message_names_the_settings_and_the_reason() -> None:
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, rag_chunk_size=1200, rag_chunk_overlap=400)

    text = str(refused.value)
    assert "RAG_CHUNK_SIZE / RAG_CHUNK_OVERLAP" in text and "at most 25%" in text


def test_the_edge_of_the_rules_is_a_valid_server_default() -> None:
    settings = Settings(_env_file=None, rag_chunk_size=1200, rag_chunk_overlap=300)

    assert server_default(settings) == Splitting(1200, 300)


@pytest.mark.parametrize(
    ("characters", "tokens"), [(0, 0), (1, 1), (4, 1), (5, 2), (1200, 300), (1201, 301)]
)
def test_a_token_is_about_four_characters_rounded_up(characters: int, tokens: int) -> None:
    assert approximate_tokens(characters) == tokens
