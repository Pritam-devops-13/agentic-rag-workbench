"""Asking for a whole answer in a reply style, and adapting to what the provider will take (clients/style_call.py).

The same rules the chat uses while streaming: a setting the model refuses is left out and the caller is told, so a slider never
needs an off switch and an answer is never lost to one.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_engineer_lab.clients.style_call import create_with_style, incomplete_reason, style_kwargs
from ai_engineer_lab.core.reply_style import PRESETS, ReplyStyle

pytestmark = pytest.mark.unit

MESSAGES = [{"role": "user", "content": "hello"}]
ANSWER = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Hi."))])


class Refusal(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class Client:
    """A model that refuses whatever ``refuse(kwargs)`` says it refuses, and records every request it was sent."""

    def __init__(self, refuse=lambda kwargs: None) -> None:
        self.requests: list[dict] = []
        outer = self

        class Completions:
            def create(self, **kwargs):
                outer.requests.append(kwargs)
                problem = refuse(kwargs)
                if problem:
                    raise problem
                return ANSWER

        self.chat = SimpleNamespace(completions=Completions())


def ask(client, style, **extra):
    return create_with_style(client, model="m", messages=MESSAGES, style=style, **extra)


def test_with_no_style_the_call_carries_only_the_callers_own_settings() -> None:
    client = Client()

    response, ignored, cap = ask(client, None, unstyled={"temperature": 0})

    assert response is ANSWER and ignored == [] and cap is None
    assert client.requests == [{"model": "m", "messages": MESSAGES, "temperature": 0}]


def test_with_no_style_and_no_settings_nothing_is_sent_but_the_question() -> None:
    client = Client()

    ask(client, None)

    assert client.requests == [{"model": "m", "messages": MESSAGES}]


def test_a_preset_sends_its_numbers_and_reports_its_cap() -> None:
    client = Client()

    _, ignored, cap = ask(client, PRESETS["precise"])

    assert client.requests[0]["temperature"] == 0.3 and client.requests[0]["max_tokens"] == 1024
    assert ignored == [] and cap == 1024


def test_a_models_least_output_length_raises_a_presets_cap_and_never_a_customs() -> None:
    preset, own = Client(), Client()

    _, _, raised = ask(preset, PRESETS["precise"], min_output_tokens=8192)
    _, _, kept = ask(own, ReplyStyle("custom", temperature=0.5, max_tokens=300), min_output_tokens=8192)

    assert raised == 8192 and kept == 300


def test_a_model_that_takes_only_one_of_temperature_and_top_p_keeps_creativity() -> None:
    both = ReplyStyle("custom", temperature=0.7, top_p=0.9, max_tokens=500)
    client = Client(
        lambda kwargs: Refusal("Cannot set both 'temperature' and 'top_p' parameters.")
        if "top_p" in kwargs and "temperature" in kwargs
        else None
    )

    _, ignored, _ = ask(client, both)

    assert ignored == ["top_p"]
    assert "top_p" not in client.requests[-1] and client.requests[-1]["temperature"] == 0.7
    assert len(client.requests) == 2


def test_a_gateway_status_that_refuses_both_is_read_the_same_way() -> None:
    both = ReplyStyle("custom", temperature=0.7, top_p=0.9)
    client = Client(
        lambda kwargs: Refusal("Cannot set both temperature and top_p", 422)
        if "top_p" in kwargs
        else None
    )

    _, ignored, _ = ask(client, both)

    assert ignored == ["top_p"]


def test_unrelated_422_does_not_drop_top_p() -> None:
    both = ReplyStyle("custom", temperature=0.7, top_p=0.9)
    client = Client(lambda kwargs: Refusal("invalid json schema", 422))

    with pytest.raises(Refusal, match="invalid json schema"):
        ask(client, both)

    assert len(client.requests) == 1


def test_a_refusal_that_names_no_setting_is_the_callers_to_see() -> None:
    client = Client(lambda kwargs: Refusal("bad request", 400))

    with pytest.raises(Refusal):
        ask(client, PRESETS["balanced"])

    assert len(client.requests) == 1


def test_a_model_that_wants_max_completion_tokens_is_asked_that_way() -> None:
    client = Client(
        lambda kwargs: Refusal("Use 'max_completion_tokens' instead of 'max_tokens'.")
        if "max_tokens" in kwargs
        else None
    )

    _, ignored, cap = ask(client, PRESETS["precise"])

    assert "max_tokens" not in client.requests[-1] and client.requests[-1]["max_completion_tokens"] == 1024
    assert ignored == [] and cap == 1024


def test_a_model_that_takes_no_length_cap_has_none_to_run_into() -> None:
    client = Client(
        lambda kwargs: Refusal("max_tokens is not supported by this model") if "max_tokens" in kwargs else None
    )

    _, ignored, cap = ask(client, PRESETS["precise"])

    assert ignored == ["max_tokens"] and cap is None


def test_a_model_that_deprecates_temperature_is_asked_without_it() -> None:
    client = Client(
        lambda kwargs: Refusal("temperature is deprecated for this model") if "temperature" in kwargs else None
    )

    _, ignored, _ = ask(client, None, unstyled={"temperature": 0})

    assert ignored == ["temperature"] and "temperature" not in client.requests[-1]


def test_any_other_failure_reaches_the_caller_untouched() -> None:
    client = Client(lambda kwargs: Refusal("the provider is down", 503))

    with pytest.raises(Refusal, match="down"):
        ask(client, PRESETS["precise"])

    assert len(client.requests) == 1


def test_style_kwargs_sends_only_what_is_set() -> None:
    assert style_kwargs(None) == {}
    assert style_kwargs(ReplyStyle("custom", temperature=0.5)) == {"temperature": 0.5}


@pytest.mark.parametrize(
    ("answer", "finish", "cap", "written", "expected"),
    [
        ("Whole.", "stop", 100, 50, None),
        ("   ", "stop", 100, 0, "empty"),
        ("Cut o", "length", 100, 100, "length"),
        ("Cut o", None, 100, 100, "length"),
        ("Short.", None, 100, 20, None),
        ("Cut o", None, None, 100, None),
    ],
)
def test_when_an_answer_is_not_whole(answer, finish, cap, written, expected) -> None:
    assert incomplete_reason(answer, finish, cap, written) == expected
