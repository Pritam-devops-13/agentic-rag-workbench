"""The supervisor's rules hold for any StepProtocol, not just the JSON-text one."""

from __future__ import annotations

import json

import pytest

from ai_engineer_lab.agents.catalog import AgentDefinition
from ai_engineer_lab.agents.spec import parse_spec
from ai_engineer_lab.clients.llm import get_llm_model
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.graphs import supervisor
from ai_engineer_lab.graphs.step_protocol import (
    PROTOCOLS,
    AnswerAction,
    HandoffAction,
    JsonTextProtocol,
    StepReply,
    ToolAction,
    get_protocol,
)
from ai_engineer_lab.graphs.supervisor import build_supervisor_graph


def agent(name, **spec) -> AgentDefinition:
    fields = {"description": f"Handles {name} questions", **spec}
    return AgentDefinition(name, 1, f"You are {name}.", parse_spec(name, json.dumps(fields)))


class FakeCatalog:
    def __init__(self, *agents: AgentDefinition) -> None:
        self.agents = {a.name: a for a in agents}

    def list(self, tenant_id=None):
        return sorted(self.agents.values(), key=lambda a: a.name)

    def get(self, name, tenant_id=None):
        if name not in self.agents:
            raise KeyError(name)
        return self.agents[name]


class Native:
    """A protocol that has already decided what the model did: it returns actions, never text."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.requests = []
        self.models = []

    def step(self, request):
        self.requests.append(request)
        self.models.append(get_llm_model())
        reply = self.replies.pop(0)
        if isinstance(reply, str):  # a refusal: the reason there is no usable action
            return StepReply(action=None, reason=reply, raw="<refused>", tokens=5)
        return StepReply(action=reply, reason=None, raw="<ok>", tokens=5, prompt_versions={"native": "n1"})


def answer(text="42") -> AnswerAction:
    return AnswerAction(action="answer", answer=text, confidence="high")


def run(catalog, protocol, **state):
    graph = build_supervisor_graph(catalog, chat=lambda messages: ("", 0), protocol=protocol)
    return graph.invoke({"user_input": "q", "trace": [], "total_tokens": 0, **state})


def test_the_default_protocol_is_the_json_text_one() -> None:
    assert isinstance(get_protocol("json", lambda messages: ("", 0)), JsonTextProtocol)
    assert get_settings().agent_step_protocol in PROTOCOLS


def test_an_unknown_protocol_name_fails_with_the_known_ones() -> None:
    with pytest.raises(ValueError, match="unknown agent step protocol 'native'; known: json"):
        get_protocol("native", lambda messages: ("", 0))


def test_the_graph_builds_the_protocol_the_setting_names(monkeypatch) -> None:
    settings = get_settings().model_copy(update={"agent_step_protocol": "bogus"})
    monkeypatch.setattr(supervisor, "get_settings", lambda: settings)

    with pytest.raises(ValueError, match="unknown agent step protocol 'bogus'"):
        build_supervisor_graph(FakeCatalog(agent("math")))


def test_a_registered_protocol_is_used_without_any_other_change(monkeypatch) -> None:
    protocol = Native(answer())
    monkeypatch.setitem(PROTOCOLS, "native", lambda ask: protocol)
    settings = get_settings().model_copy(update={"agent_step_protocol": "native"})
    monkeypatch.setattr(supervisor, "get_settings", lambda: settings)

    graph = build_supervisor_graph(FakeCatalog(agent("math")), chat=lambda messages: ("", 0))
    final = graph.invoke({"user_input": "q", "requested_agent": "math", "trace": [], "total_tokens": 0})

    assert final["final_answer"] == "42" and len(protocol.requests) == 1


def test_a_step_request_carries_what_is_offered_and_the_protocol_decides_nothing_else() -> None:
    catalog = FakeCatalog(
        agent("front", tools=["calculator"], handoffs=["billing"], handoff_mode="model"),
        agent("billing", description="Billing specialist"),
    )
    protocol = Native(answer())

    run(catalog, protocol, requested_agent="front")

    request = protocol.requests[0]
    assert request.instructions == "You are front."
    assert request.tools == ["calculator"] and request.targets == {"billing": "Billing specialist"}
    assert request.must_answer is False and request.observations == [] and request.handoff_note == ""


def test_a_tool_action_runs_the_tool_and_the_result_reaches_the_next_request() -> None:
    protocol = Native(ToolAction(action="tool", tool="calculator", input="6 * 7"), answer())

    final = run(FakeCatalog(agent("math", tools=["calculator"])), protocol, requested_agent="math")

    assert protocol.requests[1].observations == ["calculator('6 * 7') -> 42"]
    assert final["final_answer"] == "42" and final["total_tokens"] == 10
    assert final["prompt_versions"] == {"native": "n1"}


def test_a_tool_the_agent_was_not_offered_is_refused_whatever_the_protocol_returned() -> None:
    protocol = Native(ToolAction(action="tool", tool="date", input=""), answer())

    final = run(FakeCatalog(agent("math", tools=["calculator"])), protocol, requested_agent="math")

    assert "'date' is not one of: calculator" in protocol.requests[1].last_error
    assert not any("used date" in line for line in final["trace"])


def test_a_hand_off_outside_the_offered_targets_is_refused() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing"), agent("secret")
    )
    protocol = Native(HandoffAction(action="handoff", agent="secret"), answer())

    final = run(catalog, protocol, requested_agent="front")

    assert final["chain"] == ["front"]
    assert "'secret' is not one of: billing" in protocol.requests[1].last_error


def test_a_hand_off_passes_its_note_and_resets_the_next_agents_steps() -> None:
    catalog = FakeCatalog(agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing"))
    protocol = Native(HandoffAction(action="handoff", agent="billing", note="invoice 12"), answer())

    final = run(catalog, protocol, requested_agent="front")

    assert final["chain"] == ["front", "billing"]
    assert protocol.requests[1].instructions == "You are billing."
    assert protocol.requests[1].handoff_note == "invoice 12" and protocol.requests[1].observations == []


def test_a_repeated_tool_call_is_not_run_again_and_the_next_request_is_the_last_step() -> None:
    call = ToolAction(action="tool", tool="calculator", input="6 * 7")
    protocol = Native(call, call, answer())

    final = run(FakeCatalog(agent("math", tools=["calculator"], max_steps=6)), protocol, requested_agent="math")

    assert sum("used calculator" in line for line in final["trace"]) == 1
    assert protocol.requests[2].must_answer is True and protocol.requests[2].tools == []


def test_a_refusal_is_retried_with_its_reason_and_ends_after_three() -> None:
    protocol = Native("no usable action", "still none", "none again")

    final = run(FakeCatalog(agent("plain")), protocol, requested_agent="plain")

    assert protocol.requests[1].last_error == "no usable action" and protocol.requests[2].last_error == "still none"
    assert final["final_answer"] == "<refused>"


def test_the_agents_own_model_is_active_while_the_protocol_asks(monkeypatch) -> None:
    settings = get_settings().model_copy(update={"llm_endpoints": ["big-model"]})
    monkeypatch.setattr(supervisor, "get_settings", lambda: settings)
    protocol = Native(answer())

    run(FakeCatalog(agent("deep", model="big-model")), protocol, requested_agent="deep")

    assert protocol.models == ["big-model"]
