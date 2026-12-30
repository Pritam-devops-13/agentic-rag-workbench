"""The built-in single-agent graph (graphs/agent.py, the default of /chat/agent) keeps the supervisor's two run guards.

It has no execution manifest (it reads the registry as it always did), but it must not be a way around what the supervisor
enforces: a tool the asker may not use is not offered and not run, and a model call the run's token budget cannot afford is
not sent. Model calls go through a real ``_guarded`` client, so the budget is checked by the code that checks it in production.
"""

from __future__ import annotations

import json

import pytest
from test_token_allowance import Model, breaker  # noqa: F401  (the fixture is used by name)

from ai_engineer_lab.agents.policy import (
    BUILTIN_AGENT,
    AllowListPolicy,
    Decision,
    Grants,
    RefreshingPolicy,
)
from ai_engineer_lab.agents.spec import NAME_PATTERN
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.graphs import agent as sc

pytestmark = pytest.mark.unit

CALCULATE = json.dumps({"tool": "calculator", "input": "6*7"})
NO_TOOL = json.dumps({"tool": "none", "input": ""})
ANSWER = json.dumps({"answer": "42", "confidence": "high"})
NOT_PERMITTED = "The tool 'calculator' is not permitted for this request, so the run was stopped."


class Switch:
    """A policy whose answers the test changes while the run is going."""

    def __init__(self) -> None:
        self.revoked: set[str] = set()
        self.unreachable = False
        self.asked: list[tuple[str, str]] = []

    def authorize_agent(self, name):
        return Decision.allow()

    def authorize_tool(self, agent, tool):
        self.asked.append((agent, tool))
        if self.unreachable:
            return Decision.unverified("the permission service is down")
        return Decision.deny("tool access was revoked") if tool in self.revoked else Decision.allow()


class Watched:
    """A chat that records every prompt, answers from a script, and lets the test act in the world after a call."""

    def __init__(self, *replies: str, after=None) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.after = after or {}

    def __call__(self, messages):
        self.prompts.append(messages[0]["content"])
        if action := self.after.get(len(self.prompts)):
            action()
        return self.replies.pop(0), 10


@pytest.fixture
def tool_calls(monkeypatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def run_tool(name, value):
        calls.append((name, value))
        return "42"

    monkeypatch.setattr(sc, "run_tool", run_tool)
    return calls


def run(chat, policy=None, **state):
    initial = {"user_input": "What is 6 * 7?", "retry_count": 0, "trace": [], "total_tokens": 0, **state}
    with sc.use_run_policy(policy):
        return sc.build_graph().invoke(initial)


@pytest.fixture
def chat_is(monkeypatch):
    def install(chat):
        monkeypatch.setattr(sc, "_chat", chat)
        return chat

    return install


def settings_with(monkeypatch, **fields) -> None:
    settings = get_settings().model_copy(update=fields)
    monkeypatch.setattr(sc, "get_settings", lambda: settings)


# ── the policy ────────────────────────────────────────────────────────────────


def test_a_run_with_no_policy_offers_every_tool_and_runs_the_one_chosen_as_before(chat_is, tool_calls) -> None:
    chat = chat_is(Watched(CALCULATE, ANSWER))

    final = run(chat)

    assert tool_calls == [("calculator", "6*7")] and final["final_answer"] == "42"
    assert all(name in chat.prompts[0] for name in ("calculator", "date", "lookup"))


def test_a_tool_the_asker_may_not_use_is_not_offered_to_the_model(chat_is, tool_calls) -> None:
    policy = Switch()
    policy.revoked = {"date"}
    chat = chat_is(Watched(CALCULATE, ANSWER))

    final = run(chat, policy)

    router_prompt = chat.prompts[0]
    assert "- calculator:" in router_prompt and "- date:" not in router_prompt
    assert any("not offered date" in line for line in final["trace"])


def test_the_policy_is_asked_as_the_built_in_agent_not_as_a_catalog_agent(chat_is, tool_calls) -> None:
    policy = Switch()

    run(chat_is(Watched(CALCULATE, ANSWER)), policy)

    assert {agent for agent, _ in policy.asked} == {BUILTIN_AGENT}


def test_when_the_asker_may_use_no_tool_the_router_is_not_asked_at_all(chat_is, tool_calls) -> None:
    policy = Switch()
    policy.revoked = {"calculator", "date", "lookup", "web_search"}
    chat = chat_is(Watched(ANSWER))

    final = run(chat, policy)

    assert len(chat.prompts) == 1 and final["final_answer"] == "42" and tool_calls == []
    assert any("no tool is offered" in line for line in final["trace"])


def test_a_tool_the_model_picks_though_it_was_not_offered_does_not_run(chat_is, tool_calls) -> None:
    policy = Switch()
    policy.revoked = {"calculator"}
    chat = chat_is(Watched(CALCULATE))

    final = run(chat, policy)

    assert tool_calls == [] and final["final_answer"] == NOT_PERMITTED
    assert len(chat.prompts) == 1, "the run ended at the call, with no answer step"


def test_a_permission_lost_after_the_tool_was_offered_stops_the_run_at_the_call(chat_is, tool_calls) -> None:
    policy = Switch()
    chat = chat_is(Watched(CALCULATE, ANSWER, after={1: lambda: policy.revoked.add("calculator")}))

    final = run(chat, policy)

    assert tool_calls == [] and final["final_answer"] == NOT_PERMITTED
    assert any("may not use calculator" in line for line in final["trace"])


def test_a_permission_that_cannot_be_checked_at_the_call_stops_the_run_and_says_so(chat_is, tool_calls) -> None:
    policy = Switch()
    chat = chat_is(Watched(CALCULATE, ANSWER, after={1: lambda: setattr(policy, "unreachable", True)}))

    final = run(chat, policy)

    assert tool_calls == [] and final["final_answer"] == sc.UNVERIFIED_ANSWER
    assert any("could not be verified" in line for line in final["trace"])


def test_a_permission_that_cannot_be_checked_when_offering_means_no_tool_is_offered(chat_is, tool_calls) -> None:
    policy = Switch()
    policy.unreachable = True
    chat = chat_is(Watched(ANSWER))

    final = run(chat, policy)

    assert len(chat.prompts) == 1 and tool_calls == [] and final["final_answer"] == "42"


def test_the_policy_does_not_outlive_the_run() -> None:
    with sc.use_run_policy(Switch()):
        assert sc._run_policy.get() is not None

    assert sc._run_policy.get() is None


def test_run_agent_hands_its_policy_to_the_graph(monkeypatch) -> None:
    seen = []

    class Graph:
        def invoke(self, initial):
            seen.append(sc._run_policy.get())
            return {"final_answer": "x", "trace": []}

    monkeypatch.setattr(sc, "build_graph", lambda: Graph())
    monkeypatch.setattr(sc.mlflow, "start_run", lambda **kw: __import__("contextlib").nullcontext())
    monkeypatch.setattr(sc, "setup_experiment", lambda name: None)
    for fn in ("log_params", "log_metrics", "log_text"):
        monkeypatch.setattr(sc.mlflow, fn, lambda *a, **k: None)
    policy = Switch()

    sc.run_agent("q", policy=policy)

    assert seen == [policy] and sc._run_policy.get() is None


# ── the built-in agent in the real policies ───────────────────────────────────


def test_the_built_in_agent_can_always_run_whatever_list_of_agents_the_asker_has() -> None:
    policy = AllowListPolicy(["billing"])

    assert policy.authorize_agent(BUILTIN_AGENT).allowed
    assert not policy.authorize_agent("support").allowed


def test_a_tool_that_needs_a_permission_the_asker_lacks_is_denied_to_the_built_in_agent_too() -> None:
    held = RefreshingPolicy(lambda: Grants.of(agents=["billing"], permissions=[]), ttl_seconds=60)
    web_search = held.authorize_tool(BUILTIN_AGENT, "web_search")

    assert not web_search.allowed and web_search.verified and "tool:web_search" in web_search.reason
    assert held.authorize_tool(BUILTIN_AGENT, "calculator").allowed


def test_the_built_in_name_cannot_be_the_name_of_a_catalog_agent() -> None:
    import re

    assert not re.fullmatch(NAME_PATTERN, BUILTIN_AGENT)


# ── the token budget ──────────────────────────────────────────────────────────


def test_a_router_call_the_budget_cannot_afford_is_not_sent_and_the_run_answers_with_what_there_is(
    breaker, chat_is, monkeypatch  # noqa: F811
) -> None:
    # The router's prompt is the larger one: with 1,500 left it cannot go (prompt about 190 plus an answer of up to 1,400),
    # while the answer step's smaller prompt just fits.
    settings_with(monkeypatch, agent_run_token_budget=1500, agent_output_estimate_tokens=1400)
    model = chat_is(Model(ANSWER))

    final = run(model)

    assert model.sent == 1 and final["final_answer"] == "42"
    assert any(line.startswith("[router] the next call could cost about") for line in final["trace"])


def test_when_not_even_the_answer_fits_nothing_is_sent_and_the_run_says_why(breaker, chat_is, monkeypatch) -> None:  # noqa: F811
    settings_with(monkeypatch, agent_run_token_budget=1000, agent_output_estimate_tokens=990)
    model = chat_is(Model(CALCULATE, ANSWER))

    final = run(model)

    assert model.sent == 0
    assert final["final_answer"] == sc.BUDGET_STOP_ANSWER
    assert any("could cost about" in line for line in final["trace"])


def test_a_call_that_fits_is_sent_as_before(breaker, chat_is, monkeypatch) -> None:  # noqa: F811
    settings_with(monkeypatch, agent_run_token_budget=100_000, agent_output_estimate_tokens=100)
    model = chat_is(Model(NO_TOOL, ANSWER))

    final = run(model)

    assert model.sent == 2 and final["final_answer"] == "42"


def test_the_budget_is_the_one_setting_the_supervisor_uses(breaker, chat_is, monkeypatch) -> None:  # noqa: F811
    settings_with(monkeypatch, agent_run_token_budget=2500, agent_output_estimate_tokens=100)
    model = chat_is(Model(NO_TOOL, ANSWER, tokens=2400))

    final = run(model)

    # The router spent 2,400 of 2,500: the answer step may not go on (the look-back check, now on the same number).
    assert model.sent == 1 and final["final_answer"].startswith("Token budget exceeded")


def test_a_call_that_does_not_fit_is_no_failure_of_the_model(breaker, chat_is, monkeypatch) -> None:  # noqa: F811
    settings_with(monkeypatch, agent_run_token_budget=1000, agent_output_estimate_tokens=990)
    run(chat_is(Model(CALCULATE, ANSWER)))
    settings_with(monkeypatch, agent_run_token_budget=100_000, agent_output_estimate_tokens=100)
    model = chat_is(Model(NO_TOOL, ANSWER))

    final = run(model)

    assert final["final_answer"] == "42", "the breaker (which opens at the first failure here) did not count the refusal"
