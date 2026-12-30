"""A run's token budget is checked before a model call, not after it (core/token_allowance.py).

Three levels, each of which would let a regression through if the others were the only test: the estimate and the allowance
themselves, the one place a model is called (``clients/llm.py: _guarded``), and a whole supervisor run whose model calls go
through that place. The last is what shows the budget stopping a call that the old after-the-fact check would have sent.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_supervisor import ANSWER, FakeCatalog, agent, tool

import ai_engineer_lab.clients.llm as llm_module
from ai_engineer_lab.agents.manifest import Limits, manifest_from_state
from ai_engineer_lab.clients.llm import llm_sampling_kwargs
from ai_engineer_lab.clients.provider_health import EndpointBreaker
from ai_engineer_lab.core import token_allowance as allowance_module
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.token_allowance import (
    TokenBudgetExceeded,
    check_call,
    estimate_prompt_tokens,
    spend,
    token_allowance,
    tokens_used,
)
from ai_engineer_lab.graphs import guards, supervisor
from ai_engineer_lab.graphs.supervisor import build_supervisor_graph

pytestmark = pytest.mark.unit


def text(chars: int) -> list[dict]:
    return [{"role": "user", "content": "x" * chars}]


# ── the estimate and the allowance ───────────────────────────────────────────


def test_a_prompt_costs_a_third_of_a_token_a_character_and_a_few_tokens_a_message() -> None:
    assert estimate_prompt_tokens(text(300)) == 100 + 4
    assert estimate_prompt_tokens(text(301)) == 101 + 4  # a started token counts
    assert estimate_prompt_tokens([*text(30), *text(30)]) == 2 * (10 + 4)


def test_a_message_made_of_parts_counts_its_text_parts_and_nothing_else() -> None:
    parts = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "x" * 30},
                {"type": "image_url", "image_url": {"url": "data:..."}},
            ],
        }
    ]

    assert estimate_prompt_tokens(parts) == 10 + 4


def test_no_messages_cost_nothing() -> None:
    assert estimate_prompt_tokens(None) == 0
    assert estimate_prompt_tokens([]) == 0


def test_outside_an_allowance_nothing_is_checked_or_counted() -> None:
    check_call(text(10_000_000), 10_000_000)  # would never fit; no allowance, no check
    spend(5000)  # and there is nothing to take it from


def test_a_call_that_fits_exactly_is_allowed_and_one_token_more_is_not() -> None:
    with token_allowance(104 + 50, default_output_tokens=0):
        check_call(text(300), 50)  # 104 for the prompt, 50 for the answer: exactly what is left
        with pytest.raises(TokenBudgetExceeded):
            check_call(text(300), 51)


def test_the_answer_is_bounded_by_max_tokens_when_the_call_has_one_and_by_the_estimate_when_not() -> (
    None
):
    with token_allowance(1000, default_output_tokens=900):
        with pytest.raises(TokenBudgetExceeded) as without:
            check_call(text(900), None)  # 304 + the estimate of 900
        check_call(text(900), 100)  # 304 + its own bound of 100 fits
    assert "answer up to 900" in str(without.value)


def test_the_refusal_says_which_figure_did_not_fit() -> None:
    with (
        token_allowance(200, default_output_tokens=1024),
        pytest.raises(TokenBudgetExceeded) as refused,
    ):
        check_call(text(300), 500)

    message = str(refused.value)
    assert "prompt about 104" in message and "answer up to 500" in message and "200 left" in message


def test_what_a_call_used_comes_off_what_is_left_and_a_step_spends_from_one_allowance() -> None:
    with token_allowance(1000, default_output_tokens=100) as allowance:
        spend(400)
        spend(None)  # a call that reported no usage spends nothing
        spend(0)
        assert allowance.remaining == 600
        check_call(text(30), 100)  # 14 + 100 fits in 600
        spend(550)
        with pytest.raises(TokenBudgetExceeded):
            check_call(text(30), 100)  # 50 left


def test_an_allowance_ends_with_its_block_and_a_nested_one_restores_the_outer() -> None:
    with token_allowance(1000) as outer:
        with token_allowance(10), pytest.raises(TokenBudgetExceeded):
            check_call(text(300), 100)
        assert allowance_module.current() is outer
        check_call(text(300), 100)
    assert allowance_module.current() is None


def test_an_allowance_already_spent_refuses_every_call() -> None:
    # a run that went over on its last call
    with (
        token_allowance(-50, default_output_tokens=0),
        pytest.raises(TokenBudgetExceeded) as refused,
    ):
        check_call(text(0), None)
    assert "0 left" in str(refused.value)  # never a negative figure in the log


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (SimpleNamespace(usage=SimpleNamespace(total_tokens=123)), 123),
        (SimpleNamespace(usage=None), 0),
        (SimpleNamespace(), 0),  # a stream, or a fake that carries no usage
        (SimpleNamespace(usage=SimpleNamespace(total_tokens=None)), 0),
        (SimpleNamespace(usage=SimpleNamespace(total_tokens=True)), 0),  # a bool is not a count
    ],
)
def test_tokens_used_reads_the_total_and_falls_back_to_nothing(result, expected) -> None:
    assert tokens_used(result) == expected


def test_the_old_import_path_still_names_the_same_exception() -> None:
    assert guards.TokenBudgetExceeded is TokenBudgetExceeded


# ── the one place a model is called ──────────────────────────────────────────


def completion(reply: str = "answer", tokens: int = 10):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
        usage=SimpleNamespace(total_tokens=tokens),
    )


class Completions:
    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0) if self.replies else completion()
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def breaker(monkeypatch) -> EndpointBreaker:
    """A breaker that opens at the first failure, so a refusal that wrongly counted as one would show."""
    fresh = EndpointBreaker(1, 30.0, clock=lambda: 0.0, rng=lambda: 0.5)
    monkeypatch.setattr(llm_module, "breaker", fresh)
    return fresh


def guarded(*replies):
    completions = Completions(*replies)
    sdk = SimpleNamespace(chat=SimpleNamespace(completions=completions), timeout=None)
    return llm_module._guarded(sdk, None, None), completions


def test_a_call_the_run_cannot_afford_is_never_sent(breaker) -> None:
    client, completions = guarded()

    with token_allowance(100, default_output_tokens=1024), pytest.raises(TokenBudgetExceeded):
        client.chat.completions.create(model="m1", messages=text(30))

    assert completions.calls == []


def test_a_refused_call_is_not_a_failure_of_the_model(breaker) -> None:
    client, completions = guarded()

    with token_allowance(100, default_output_tokens=1024), pytest.raises(TokenBudgetExceeded):
        client.chat.completions.create(model="m1", messages=text(30))
    # The breaker here opens at the first failure: had the refusal been counted as one, this call would be refused too.
    client.chat.completions.create(model="m1", messages=text(30))

    assert len(completions.calls) == 1


def test_max_tokens_on_the_call_is_the_bound_of_its_answer(breaker) -> None:
    client, completions = guarded()

    with token_allowance(500, default_output_tokens=1024):  # the estimate alone would never fit
        client.chat.completions.create(model="m1", messages=text(30), max_tokens=200)
        with pytest.raises(TokenBudgetExceeded):
            client.chat.completions.create(model="m1", messages=text(30), max_tokens=490)

    assert len(completions.calls) == 1


def test_max_completion_tokens_is_the_bound_too(breaker) -> None:
    client, completions = guarded()

    with token_allowance(500, default_output_tokens=1024):
        client.chat.completions.create(model="m1", messages=text(30), max_completion_tokens=200)

    assert len(completions.calls) == 1


def test_the_tokens_a_call_used_are_taken_off_what_the_next_call_may_spend(breaker) -> None:
    client, completions = guarded(completion(tokens=400), completion(tokens=10))

    with token_allowance(1000, default_output_tokens=100) as allowance:
        client.chat.completions.create(model="m1", messages=text(30))
        assert allowance.remaining == 600
        client.chat.completions.create(model="m1", messages=text(30))
        assert allowance.remaining == 590

    assert len(completions.calls) == 2


def test_a_call_the_provider_made_the_client_send_again_is_checked_once_and_spends_once(
    breaker,
) -> None:
    class Rejected(Exception):
        status_code = 400

        def __str__(self) -> str:
            return "max_tokens is not supported by this model"

    client, completions = guarded(Rejected(), completion(tokens=70))

    with token_allowance(1000, default_output_tokens=100) as allowance:
        client.chat.completions.create(model="m1", messages=text(30), max_tokens=50)

    assert [("max_tokens" in call) for call in completions.calls] == [
        True,
        False,
    ]  # sent twice, once without the bound
    assert allowance.remaining == 930  # but the tokens of the one that answered are taken off once


class RejectsMaxTokens(Exception):
    status_code = 400

    def __str__(self) -> str:
        return "max_tokens is not supported by this model"


def test_a_call_sent_again_without_its_max_tokens_is_checked_again_with_the_estimate(
    breaker,
) -> None:
    # 14 for the prompt plus its own bound of 50 fits in 200; the estimate of 1024 does not.
    client, completions = guarded(RejectsMaxTokens(), completion())

    with token_allowance(200, default_output_tokens=1024), pytest.raises(TokenBudgetExceeded):
        client.chat.completions.create(model="m1", messages=text(30), max_tokens=50)

    assert len(completions.calls) == 1  # the unbounded second try was never sent


def test_a_call_sent_again_without_its_max_tokens_goes_through_when_the_estimate_fits(
    breaker,
) -> None:
    client, completions = guarded(RejectsMaxTokens(), completion(tokens=70))

    with token_allowance(2000, default_output_tokens=1024) as allowance:
        client.chat.completions.create(model="m1", messages=text(30), max_tokens=50)

    assert [("max_tokens" in call) for call in completions.calls] == [True, False]
    assert allowance.remaining == 1930


def test_a_refusal_on_the_second_try_is_still_no_failure_of_the_model(breaker) -> None:
    client, completions = guarded(RejectsMaxTokens(), completion())

    with token_allowance(200, default_output_tokens=1024), pytest.raises(TokenBudgetExceeded):
        client.chat.completions.create(model="m1", messages=text(30), max_tokens=50)
    # The breaker here opens at the first failure: the next call must not be refused by it.
    client.chat.completions.create(model="m1", messages=text(30))

    assert len(completions.calls) == 2


def test_a_call_outside_any_allowance_is_sent_exactly_as_before(breaker) -> None:
    client, completions = guarded()

    client.chat.completions.create(model="m1", messages=text(30_000_000), temperature=0)

    assert len(completions.calls) == 1 and completions.calls[0]["temperature"] == 0


def test_a_result_with_no_usage_takes_nothing_off(breaker) -> None:
    client, _ = guarded(SimpleNamespace(choices=[]))

    with token_allowance(1000, default_output_tokens=100) as allowance:
        client.chat.completions.create(model="m1", messages=text(30))

    assert allowance.remaining == 1000


# ── a whole run ──────────────────────────────────────────────────────────────


class Model:
    """The supervisor's ``chat`` over a real ``_guarded`` client: every call a graph node makes is checked by the code that
    checks it in production, and what the fake provider reports as used is what is spent."""

    def __init__(self, *replies: str, tokens: int = 10) -> None:
        self.client, self.completions = guarded(*(completion(r, tokens) for r in replies))

    def __call__(self, messages):
        response = self.client.chat.completions.create(
            model="m1", messages=messages, **llm_sampling_kwargs()
        )
        return response.choices[0].message.content, response.usage.total_tokens

    @property
    def sent(self) -> int:
        return len(self.completions.calls)


def settings_with(monkeypatch, **fields) -> None:
    settings = get_settings().model_copy(update=fields)
    monkeypatch.setattr(supervisor, "get_settings", lambda: settings)


def run(catalog, model, **state):
    graph = build_supervisor_graph(catalog, model)
    return graph.invoke({"user_input": "What is 6 * 7?", "trace": [], "total_tokens": 0, **state})


def test_the_run_stops_before_a_call_it_cannot_afford_though_it_has_not_yet_spent_its_budget(
    breaker, monkeypatch
) -> None:
    # The first step fits (its prompt plus the agent's max_tokens of 3,300 is under 6,000) and uses 2,900. Then 2,900 of the 6,000
    # are spent, so the old check (spent >= budget) lets the next call go; but that call could cost 3,300 on top of its prompt
    # and only 3,100 are left.
    model = Model(tool("calculator", "1+1"), ANSWER, tokens=2900)
    catalog = FakeCatalog(agent("math", tools=["calculator"], max_steps=10, max_tokens=3300))
    settings_with(monkeypatch, agent_run_token_budget=6000)

    final = run(catalog, model, requested_agent="math")

    assert model.sent == 1
    assert final["final_answer"].startswith("Token budget exceeded")
    assert final["total_tokens"] == 2900
    assert any("could cost about" in line for line in final["trace"])


def test_the_same_run_goes_on_when_the_agent_bounds_its_answers_lower(breaker, monkeypatch) -> None:
    model = Model(tool("calculator", "1+1"), ANSWER, tokens=2900)
    catalog = FakeCatalog(agent("math", tools=["calculator"], max_steps=10, max_tokens=1000))
    settings_with(monkeypatch, agent_run_token_budget=6000)

    final = run(catalog, model, requested_agent="math")

    assert model.sent == 2 and final["final_answer"] == "42"


def test_an_agent_with_no_max_tokens_is_checked_against_the_estimate_of_an_answer(
    breaker, monkeypatch
) -> None:
    catalog = FakeCatalog(agent("plain"))
    settings_with(monkeypatch, agent_run_token_budget=1000, agent_output_estimate_tokens=990)
    refused = Model(ANSWER)

    final = run(catalog, refused, requested_agent="plain")

    assert refused.sent == 0 and final["final_answer"].startswith("Token budget exceeded")

    settings_with(monkeypatch, agent_run_token_budget=1000, agent_output_estimate_tokens=100)
    allowed = Model(ANSWER)

    final = run(catalog, allowed, requested_agent="plain")

    assert allowed.sent == 1 and final["final_answer"] == "42"


def test_a_supervisor_that_cannot_afford_to_choose_uses_the_default_agent(
    breaker, monkeypatch
) -> None:
    catalog = FakeCatalog(agent("general-assistant"), agent("billing"))
    settings_with(monkeypatch, agent_run_token_budget=60, agent_output_estimate_tokens=10)
    model = Model(json.dumps({"agent": "billing"}))

    final = run(catalog, model)

    assert model.sent == 0  # the choice was not sent
    assert final["chain"] == ["general-assistant"]
    assert any("using 'general-assistant'" in line for line in final["trace"])


def test_the_budget_and_the_answer_estimate_are_part_of_what_the_run_froze(
    breaker, monkeypatch
) -> None:
    catalog = FakeCatalog(agent("plain"))
    settings_with(monkeypatch, agent_run_token_budget=4321, agent_output_estimate_tokens=77)

    final = run(catalog, Model(ANSWER), requested_agent="plain")

    limits = manifest_from_state(final).limits
    assert (limits.token_budget, limits.output_estimate) == (4321, 77)


def test_a_manifest_made_before_the_estimate_existed_still_loads() -> None:
    assert Limits(max_handoffs=3, max_attempts=3, token_budget=6000).output_estimate == 1024


def test_a_step_inside_the_run_does_not_leave_its_allowance_behind(breaker, monkeypatch) -> None:
    settings_with(monkeypatch, agent_run_token_budget=6000)

    run(FakeCatalog(agent("plain")), Model(ANSWER), requested_agent="plain")

    assert allowance_module.current() is None
