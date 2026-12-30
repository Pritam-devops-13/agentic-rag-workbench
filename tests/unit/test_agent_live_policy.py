"""The policy a request hands to its run (api/agent_access.py), and how the supervisor uses a tool permission.

What the person may do is asked again as the run goes. These tests change the answer between two boundaries of one run.
"""

from __future__ import annotations

import json

import pytest
from test_chat_agent_version import api, ask  # noqa: F401 - the /chat/agent harness and its fixture
from test_execution_manifest import Hooked, run
from test_supervisor import ANSWER, FakeCatalog, Script, agent, tool

from ai_engineer_lab.agents.policy import Grants, RefreshingPolicy
from ai_engineer_lab.api import agent_access
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.graphs.tools import TOOLS, Tool

pytestmark = pytest.mark.unit

USER = AuthenticatedUser(user_id="u1", tenant_id="org_test", role="member")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def weather(monkeypatch):
    """An external tool that needs the web-search permission, so the supervisor can be driven without a provider."""
    monkeypatch.setitem(
        TOOLS,
        "weather",
        Tool(
            name="weather",
            func=lambda _: "sunny",
            description="Get the weather.",
            example_input="Paris",
            effect="external",
            requires="tool:web_search",
        ),
    )


# ── the builder ───────────────────────────────────────────────────────────────


def test_the_tool_permissions_a_person_holds_are_read_from_the_seam(monkeypatch) -> None:
    monkeypatch.setattr(agent_access, "can_sync", lambda user, action, *a: True)
    assert agent_access.held_tool_permissions(USER) == {"tool:web_search"}

    monkeypatch.setattr(agent_access, "can_sync", lambda user, action, *a: False)
    assert agent_access.held_tool_permissions(USER) == frozenset()


def test_a_permission_check_that_fails_is_a_permission_not_held(monkeypatch) -> None:
    def broken(*args):
        raise RuntimeError("seam down")

    monkeypatch.setattr(agent_access, "can_sync", broken)

    assert agent_access.held_tool_permissions(USER) == frozenset()


def test_the_request_answer_is_used_first_and_the_source_is_not_asked_inside_the_ttl(monkeypatch) -> None:
    monkeypatch.setattr(agent_access, "can_sync", lambda *a: True)

    def not_asked():
        raise AssertionError("the catalog must not be read while the request's own answer is fresh")

    monkeypatch.setattr(agent_access, "get_catalog", not_asked)

    policy = agent_access.live_run_policy(USER, "org_test", ttl_seconds=3600, initial_agents=["billing"])

    assert policy.authorize_agent("billing").allowed and not policy.authorize_agent("payroll").allowed
    assert policy.authorize_tool("billing", "web_search").allowed


def test_a_workspace_role_removed_while_the_run_goes_is_felt_at_the_next_refresh(monkeypatch) -> None:
    monkeypatch.setattr(agent_access, "can_sync", lambda *a: True)
    monkeypatch.setattr(agent_access, "get_catalog", lambda: type("C", (), {"placements": lambda self, t=None: []})())
    visible = {"names": {"billing", "payroll"}}
    monkeypatch.setattr(agent_access, "visible_names", lambda user, placements: set(visible["names"]))

    policy = agent_access.live_run_policy(USER, "org_test", ttl_seconds=0, initial_agents=None)
    assert policy.authorize_agent("payroll").allowed

    visible["names"] = {"billing"}  # an administrator takes the person out of payroll's workspace

    assert policy.authorize_agent("payroll").allowed is False
    assert policy.authorize_agent("billing").allowed


def test_a_tool_permission_taken_away_while_the_run_goes_is_felt_at_the_next_refresh(monkeypatch) -> None:
    held = {"on": True}
    monkeypatch.setattr(agent_access, "can_sync", lambda *a: held["on"])
    monkeypatch.setattr(agent_access, "get_catalog", lambda: type("C", (), {"placements": lambda self, t=None: []})())
    monkeypatch.setattr(agent_access, "visible_names", lambda user, placements: None)

    policy = agent_access.live_run_policy(USER, "org_test", ttl_seconds=0, initial_agents=None)
    assert policy.authorize_tool("billing", "web_search").allowed

    held["on"] = False

    assert policy.authorize_tool("billing", "web_search").allowed is False


def test_a_catalog_that_cannot_be_read_at_a_refresh_stops_the_run_instead_of_guessing(monkeypatch) -> None:
    monkeypatch.setattr(agent_access, "can_sync", lambda *a: True)

    def broken():
        raise ConnectionError("registry down")

    monkeypatch.setattr(agent_access, "get_catalog", broken)
    policy = agent_access.live_run_policy(USER, "org_test", ttl_seconds=0, initial_agents=None)

    decision = policy.authorize_agent("billing")

    assert decision.allowed is False and decision.verified is False


def test_chat_agent_hands_the_run_a_policy_when_there_is_a_person_asking(api) -> None:  # noqa: F811
    response = ask(api.as_role("member"))

    assert response.status_code == 200
    policy = api.calls[0]["policy"]
    assert isinstance(policy, RefreshingPolicy)
    assert callable(policy.authorize_agent) and callable(policy.authorize_tool)


def test_the_default_built_in_agent_gets_the_same_policy_not_a_run_with_no_asker(api, monkeypatch) -> None:  # noqa: F811
    from ai_engineer_lab.api import routes as routes_module

    built_in_calls: list[dict] = []

    def fake_built_in(question, **kwargs):
        built_in_calls.append(kwargs)
        return {"final_answer": "ok", "trace": [], "total_tokens": 0}

    monkeypatch.setitem(routes_module.AGENT_RUNNERS, "agent", fake_built_in)

    response = ask(api.as_role("member"), agent="agent")

    assert response.status_code == 200 and api.calls == []
    policy = built_in_calls[0]["policy"]
    assert isinstance(policy, RefreshingPolicy)
    assert policy.authorize_tool("(built-in)", "calculator").allowed


# ── the supervisor and a tool permission ──────────────────────────────────────


def policy_with(permissions, clock=None, ttl=30):
    """A policy whose answer a test changes through the returned dict."""
    state = {"permissions": list(permissions)}
    live = RefreshingPolicy(lambda: Grants.of(permissions=state["permissions"]), ttl_seconds=ttl, clock=clock or Clock())
    return live, state


def test_a_tool_the_asker_may_not_use_is_not_offered_and_the_agent_answers_without_it(weather) -> None:
    policy, _ = policy_with([])
    catalog = FakeCatalog(agent("forecast", tools=["weather", "calculator"]))
    script = Script(ANSWER)

    final = run(catalog, script, policy, requested_agent="forecast")

    assert final["final_answer"] == "42"
    assert "- weather:" not in script.prompts[0] and "- calculator:" in script.prompts[0]
    assert any("not offered weather" in line for line in final["trace"])


def test_a_tool_the_asker_may_use_is_offered_and_runs(weather) -> None:
    policy, _ = policy_with(["tool:web_search"])
    catalog = FakeCatalog(agent("forecast", tools=["weather"]))
    script = Script(tool("weather", "Paris"), ANSWER)

    final = run(catalog, script, policy, requested_agent="forecast")

    assert "- weather:" in script.prompts[0]
    assert final["observations"] == ["weather('Paris') -> sunny"]


def test_a_model_that_picks_a_tool_it_was_not_offered_is_sent_back_not_obeyed(weather) -> None:
    policy, _ = policy_with([])
    catalog = FakeCatalog(agent("forecast", tools=["weather"]))
    script = Script(tool("weather", "Paris"), ANSWER)

    final = run(catalog, script, policy, requested_agent="forecast")

    assert final["final_answer"] == "42" and final["observations"] == []
    assert "'weather' is not one of: none; answer instead" in script.prompts[1]


def test_a_tool_permission_lost_after_the_offer_stops_the_run_at_the_call(weather) -> None:
    clock = Clock()
    policy, state = policy_with(["tool:web_search"], clock, ttl=30)
    catalog = FakeCatalog(agent("forecast", tools=["weather"]))

    def administrator_acts() -> None:
        state["permissions"] = []
        clock.now += 31  # the policy's answer is now older than its TTL

    script = Hooked(tool("weather", "Paris"), ANSWER, after={1: administrator_acts})

    final = run(catalog, script, policy, requested_agent="forecast")

    assert "'weather' is not permitted" in final["final_answer"]
    assert final["observations"] == [] and len(script.prompts) == 1


def test_a_loss_inside_the_ttl_is_not_yet_felt_which_is_what_the_ttl_means(weather) -> None:
    clock = Clock()
    policy, state = policy_with(["tool:web_search"], clock, ttl=30)
    catalog = FakeCatalog(agent("forecast", tools=["weather"]))
    script = Hooked(
        tool("weather", "Paris"), ANSWER, after={1: lambda: state.update(permissions=[])}
    )  # the clock does not move

    final = run(catalog, script, policy, requested_agent="forecast")

    assert final["observations"] == ["weather('Paris') -> sunny"]


def test_the_default_policy_enforces_no_tool_permission_as_before(weather) -> None:
    catalog = FakeCatalog(agent("forecast", tools=["weather"]))
    script = Script(tool("weather", "Paris"), ANSWER)

    final = run(catalog, script, None, requested_agent="forecast")

    assert final["observations"] == ["weather('Paris') -> sunny"]
    assert json.loads(ANSWER)["answer"] == final["final_answer"]


def test_a_policy_that_asks_the_authorization_seam_works_from_inside_the_graph_on_a_route_thread(monkeypatch) -> None:
    """The seam is async and the graph is sync, so the policy's source reaches it through ``run_sync``, which needs the route's
    AnyIO worker thread. Whatever thread LangGraph runs a node on, every boundary of a real run must get its answer."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ai_engineer_lab.graphs.supervisor import build_supervisor_graph

    monkeypatch.setattr(agent_access, "get_catalog", lambda: type("C", (), {"placements": lambda self, t=None: []})())
    monkeypatch.setattr(agent_access, "visible_names", lambda user, placements: None)
    asked: list[bool] = []
    real = agent_access.held_tool_permissions

    def counting(user):
        held = real(user)
        asked.append("tool:web_search" in held)
        return held

    monkeypatch.setattr(agent_access, "held_tool_permissions", counting)
    app = FastAPI()

    @app.get("/run")
    def run_it():
        policy = agent_access.live_run_policy(USER, "org_test", ttl_seconds=0, initial_agents=None)  # asks at every boundary
        catalog = FakeCatalog(agent("math", tools=["calculator"]))
        graph = build_supervisor_graph(catalog, Script(tool("calculator", "6 * 7"), ANSWER), policy=policy)
        final = graph.invoke({"user_input": "q", "requested_agent": "math", "trace": [], "total_tokens": 0})
        return {"answer": final["final_answer"], "observations": final["observations"]}

    response = TestClient(app, raise_server_exceptions=True).get("/run")

    assert response.json() == {"answer": "42", "observations": ["calculator('6 * 7') -> 42"]}
    assert len(asked) >= 5 and all(asked)  # at the start of the run, at each step, and at the tool call
