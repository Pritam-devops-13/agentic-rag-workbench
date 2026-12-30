"""The supervisor's graph is made of nodes that each do one kind of thing, and the ones that reach outside own their rules.

``plan`` decides, ``act`` runs a tool, ``handoff`` passes the run on. The first two tests look at the shape; the rest call
``act`` and ``handoff`` directly with a state they were not handed by ``plan``, to show that their own checks hold.
"""

from __future__ import annotations

import pytest
from langgraph.graph import END
from test_execution_manifest import Switch, run
from test_supervisor import ANSWER, FakeCatalog, Script, agent, handoff, tool

from ai_engineer_lab.graphs.supervisor import UNVERIFIED_ANSWER, build_supervisor_graph

pytestmark = pytest.mark.unit


def finished_state(catalog, **request):
    """The state of a real run that has finished, so it carries a real manifest for a node to read."""
    return dict(run(catalog, Script(ANSWER), **request))


def call(graph, node, state):
    """What a node returns for a state, without the rest of the graph."""
    return graph.nodes[node].bound.invoke(state)


def test_the_graph_is_made_of_a_node_for_each_kind_of_work() -> None:
    graph = build_supervisor_graph(FakeCatalog(agent("math")), Script())

    assert sorted(graph.get_graph().nodes) == ["__end__", "__start__", "act", "handoff", "manifest", "plan", "supervisor"]


def test_a_tool_step_goes_plan_then_act_then_plan_and_a_handoff_goes_through_the_handoff_node(monkeypatch) -> None:
    from ai_engineer_lab.graphs import supervisor

    visited: list[str] = []
    real = supervisor.traced_node

    def recording(name, *args, **kwargs):
        decorate = real(name, *args, **kwargs)

        def wrap(node):
            def inner(state):
                visited.append(name)
                return node(state)

            inner.__name__ = node.__name__
            return decorate(inner)

        return wrap

    monkeypatch.setattr(supervisor, "traced_node", recording)
    catalog = FakeCatalog(
        agent("front", tools=["calculator"], handoffs=["billing"], handoff_mode="model"), agent("billing")
    )

    run(catalog, Script(tool("calculator", "6 * 7"), handoff("billing"), ANSWER), requested_agent="front")

    assert visited == ["manifest", "supervisor", "agent", "tool", "agent", "handoff", "agent"]


# ── act ───────────────────────────────────────────────────────────────────────


def test_act_refuses_a_tool_the_pinned_agent_does_not_have_even_if_the_state_says_so() -> None:
    catalog = FakeCatalog(agent("math", tools=["calculator"]))
    graph = build_supervisor_graph(catalog, Script())
    state = {**finished_state(catalog, requested_agent="math"), "action": {"kind": "tool", "tool": "date", "input": ""}}

    result = call(graph, "act", state)

    assert result.goto == END
    assert "'date' is not available to this agent" in result.update["final_answer"]
    assert "observations" not in result.update  # nothing was run


def test_act_asks_the_policy_before_running_and_runs_the_tool_when_it_is_allowed() -> None:
    catalog = FakeCatalog(agent("math", tools=["calculator"]))
    policy = Switch()
    graph = build_supervisor_graph(catalog, Script(), policy=policy)
    state = {
        **finished_state(catalog, requested_agent="math"),
        "action": {"kind": "tool", "tool": "calculator", "input": "6 * 7"},
        "observations": [],
        "step": 0,
    }

    allowed = call(graph, "act", state)
    assert allowed.goto == "plan"
    assert allowed.update["observations"] == ["calculator('6 * 7') -> 42"]
    assert allowed.update["step"] == 1 and allowed.update["action"] == {}

    policy.revoked_tools.add("calculator")
    refused = call(graph, "act", state)
    assert refused.goto == END and "not permitted" in refused.update["final_answer"]

    policy.unreachable = True
    unverified = call(graph, "act", state)
    assert unverified.goto == END and unverified.update["final_answer"] == UNVERIFIED_ANSWER


# ── handoff ───────────────────────────────────────────────────────────────────


def handoff_state(catalog, target, **over):
    state = finished_state(catalog, requested_agent="front")
    return {
        **state,
        "current_agent": "front",
        "chain": ["front"],
        "action": {"kind": "handoff", "agent": target, "note": "over to you"},
        **over,
    }


def test_handoff_passes_the_run_on_with_a_clean_slate_and_the_note() -> None:
    catalog = FakeCatalog(agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing"))
    graph = build_supervisor_graph(catalog, Script())

    result = call(graph, "handoff", handoff_state(catalog, "billing"))

    assert result.goto == "plan"
    assert result.update["current_agent"] == "billing" and result.update["chain"] == ["front", "billing"]
    assert result.update["handoff_note"] == "over to you" and result.update["observations"] == []
    assert result.update["step"] == 0 and result.update["action"] == {}


@pytest.mark.parametrize(
    ("target", "chain"),
    [
        ("payroll", ["front"]),  # not in the manifest at all
        ("front", ["front"]),  # already in the chain
        ("billing", ["a", "b", "c", "front"]),  # the chain is at its cap
    ],
)
def test_handoff_refuses_what_the_chain_rules_forbid_even_if_the_state_says_so(target, chain) -> None:
    catalog = FakeCatalog(agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing"))
    graph = build_supervisor_graph(catalog, Script())

    result = call(graph, "handoff", handoff_state(catalog, target, chain=chain))

    assert result.goto == END and "could not be made" in result.update["final_answer"]
