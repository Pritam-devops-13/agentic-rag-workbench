from __future__ import annotations

import json

import pytest

from ai_engineer_lab.agents.spec import InvalidAgentSpec, parse_spec
from ai_engineer_lab.prompts.seed_backend import seed_agent_definitions

DESCRIPTION = "Answers questions about billing and invoices"


def spec(**fields) -> str:
    return json.dumps({"description": DESCRIPTION, **fields})


def test_a_minimal_spec_gets_safe_defaults() -> None:
    parsed = parse_spec("billing", spec())

    assert (parsed.tools, parsed.handoffs, parsed.handoff_mode, parsed.model) == ([], [], "none", None)
    assert parsed.max_steps == 4


def test_a_full_spec_is_accepted() -> None:
    parsed = parse_spec(
        "billing",
        spec(tools=["calculator"], handoffs=["hr", "support"], handoff_mode="model", model="local-llama32", max_steps=6),
    )

    assert parsed.handoffs == ["hr", "support"] and parsed.max_steps == 6


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (None, "no agent.spec tag"),
        ("", "no agent.spec tag"),
        ("{not json", "is not JSON"),
        (json.dumps({"description": "short"}), "description"),
        (spec(tools=["rm-rf"]), "unknown tools: rm-rf"),
        (spec(tools=["date", "date"]), "must not repeat"),
        (spec(unexpected=True), "unexpected"),
        (spec(handoff_mode="model"), "needs at least one handoff"),
        (spec(handoffs=["hr"]), "takes no handoffs"),
        (spec(handoffs=["hr", "support"], handoff_mode="fixed"), "exactly one handoff"),
        (spec(handoffs=["Bad Name"], handoff_mode="fixed"), "invalid handoff names"),
        (spec(handoffs=["billing"], handoff_mode="fixed"), "cannot hand off to itself"),
        (spec(max_steps=0), "max_steps"),
        (spec(max_steps=11), "max_steps"),
    ],
)
def test_a_broken_spec_is_refused_with_the_reason(raw, message) -> None:
    with pytest.raises(InvalidAgentSpec, match=message):
        parse_spec("billing", raw)


def test_every_seed_agent_definition_is_a_valid_spec() -> None:
    definitions = seed_agent_definitions()
    assert "general-assistant" in definitions

    for name, versions in definitions.items():
        for _, (_, fields) in versions.items():
            parse_spec(name, json.dumps(fields))


def test_the_generation_settings_default_to_none_so_nothing_changes() -> None:
    parsed = parse_spec("billing", spec())

    assert (parsed.max_tokens, parsed.top_p, parsed.temperature) == (None, None, None)


def test_the_generation_settings_are_accepted_inside_their_bounds() -> None:
    parsed = parse_spec("billing", spec(max_tokens=512, top_p=0.9, temperature=0.2))

    assert (parsed.max_tokens, parsed.top_p, parsed.temperature) == (512, 0.9, 0.2)
    edge = parse_spec("billing", spec(max_tokens=32768, top_p=1, temperature=2))
    assert (edge.max_tokens, edge.top_p, edge.temperature) == (32768, 1, 2)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"max_tokens": 0}, "max_tokens"),
        ({"max_tokens": 32769}, "max_tokens"),
        ({"top_p": 0}, "top_p"),
        ({"top_p": 1.1}, "top_p"),
        ({"temperature": -0.1}, "temperature"),
        ({"temperature": 2.1}, "temperature"),
        ({"top_k": 40}, "top_k"),
    ],
)
def test_the_generation_settings_outside_their_bounds_are_refused(fields, message) -> None:
    with pytest.raises(InvalidAgentSpec, match=message):
        parse_spec("billing", spec(**fields))

