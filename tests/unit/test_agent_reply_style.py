"""A person's reply style in agent chat: it reaches the step that writes the answer, never routing or tool steps."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from tests.unit.test_supervisor import ANSWER, FakeCatalog, Script, agent, run, tool

from ai_engineer_lab.clients.llm import llm_sampling_kwargs
from ai_engineer_lab.core.reply_style import (
    PRESETS,
    ReplyStyle,
    answer_instruction,
    answer_temperature,
    current_reply_style,
    resolve_style,
    use_reply_style,
)
from ai_engineer_lab.graphs import agent as builtin

pytestmark = pytest.mark.unit


# ── what the style says, for an agent ────────────────────────────────────────


def test_a_preset_says_its_own_words_and_balanced_says_none() -> None:
    assert "concisely" in (answer_instruction(PRESETS["precise"]) or "")
    assert "exploratory" in (answer_instruction(PRESETS["creative"]) or "")
    assert answer_instruction(PRESETS["balanced"]) is None
    assert answer_instruction(None) is None


def test_custom_asks_for_a_length_in_words_never_in_tokens() -> None:
    style = (
        resolve_style("custom", {"max_tokens": 512}, max_output_tokens=4096)
        if False
        else ReplyStyle("custom", max_tokens=512)
    )

    assert answer_instruction(style) == "Keep the answer to about 380 words at most."
    assert (
        answer_instruction(ReplyStyle("custom", max_tokens=16))
        == "Keep the answer to about 10 words at most."
    )
    assert (
        answer_instruction(ReplyStyle("custom", temperature=0.5)) is None
    )  # no length chosen: nothing to say


def test_the_temperature_is_the_styles_or_none_to_leave_the_agents_own() -> None:
    assert answer_temperature(PRESETS["precise"]) == 0.3
    assert answer_temperature(ReplyStyle("custom", max_tokens=300)) is None
    assert answer_temperature(None) is None


def test_the_style_lives_only_inside_the_block_it_was_set_for() -> None:
    assert current_reply_style() is None
    with use_reply_style(PRESETS["precise"]):
        assert current_reply_style() is PRESETS["precise"]
    assert current_reply_style() is None


# ── the built-in agent ───────────────────────────────────────────────────────

ANSWER_JSON = json.dumps({"answer": "4", "confidence": "high"})


def seen_by_chat() -> tuple[list[str], list[dict]]:
    prompts: list[str] = []
    sampling: list[dict] = []

    def fake_chat(messages):
        prompts.append(messages[-1]["content"])
        sampling.append(llm_sampling_kwargs())
        return ANSWER_JSON, 5

    return prompts, sampling, fake_chat  # type: ignore[return-value]


def base_state(**over):
    return {"user_input": "What is 2+2?", "retry_count": 0, "trace": [], "total_tokens": 0, **over}


def test_the_answer_step_is_told_how_to_write_and_given_the_styles_temperature() -> None:
    prompts, sampling, fake = seen_by_chat()
    with patch.object(builtin, "_chat", fake), use_reply_style(PRESETS["precise"]):
        builtin.answer_node(base_state())

    assert "How to write the answer text: Answer concisely and precisely" in prompts[0]
    assert sampling[0]["temperature"] == 0.3
    assert (
        "max_tokens" not in sampling[0] and "top_p" not in sampling[0]
    )  # JSON must not be cut off


def test_without_a_style_the_answer_step_is_exactly_as_it_was() -> None:
    prompts, sampling, fake = seen_by_chat()
    with patch.object(builtin, "_chat", fake):
        builtin.answer_node(base_state())

    assert "How to write the answer text" not in prompts[0]
    assert sampling[0] == {"temperature": 0}


def test_balanced_changes_only_the_temperature_and_custom_only_the_length() -> None:
    prompts, sampling, fake = seen_by_chat()
    with patch.object(builtin, "_chat", fake):
        with use_reply_style(PRESETS["balanced"]):
            builtin.answer_node(base_state())
        with use_reply_style(ReplyStyle("custom", max_tokens=512, top_p=0.5)):
            builtin.answer_node(base_state())

    assert "How to write" not in prompts[0] and sampling[0]["temperature"] == 0.8
    assert "about 380 words" in prompts[1] and sampling[1] == {
        "temperature": 0
    }  # no temperature chosen; top p never applied


def test_the_router_keeps_its_own_settings_whatever_style_is_chosen() -> None:
    prompts: list[str] = []
    sampling: list[dict] = []

    def fake_chat(messages):
        prompts.append(messages[-1]["content"])
        sampling.append(llm_sampling_kwargs())
        return '{"tool": "none", "input": ""}', 5

    with patch.object(builtin, "_chat", fake_chat), use_reply_style(PRESETS["creative"]):
        builtin.router_node(base_state())

    assert sampling[0] == {
        "temperature": 0
    }  # deterministic: a high temperature would break the JSON choice
    assert "exploratory" not in prompts[0]


def test_the_style_does_not_leak_out_of_the_answer_step() -> None:
    _, _, fake = seen_by_chat()
    with patch.object(builtin, "_chat", fake), use_reply_style(PRESETS["creative"]):
        builtin.answer_node(base_state())
        assert llm_sampling_kwargs() == {
            "temperature": 0
        }  # back to the default once the step is done


# ── registry agents ──────────────────────────────────────────────────────────


def test_an_agent_that_only_answers_is_told_the_wording_and_given_the_temperature() -> None:
    script = Script(ANSWER)
    with use_reply_style(PRESETS["precise"]):
        run(FakeCatalog(agent("billing")), script, requested_agent="billing")

    assert "When you write your final answer: Answer concisely and precisely" in script.prompts[0]
    assert script.sampling[0]["temperature"] == 0.3


def test_the_users_temperature_replaces_the_agents_own_on_the_answering_step() -> None:
    script = Script(ANSWER)
    with use_reply_style(PRESETS["balanced"]):
        run(FakeCatalog(agent("billing", temperature=0.1)), script, requested_agent="billing")

    assert script.sampling[0]["temperature"] == 0.8


def test_without_a_style_an_agent_is_exactly_as_its_author_made_it() -> None:
    script = Script(ANSWER)
    run(
        FakeCatalog(agent("billing", temperature=0.1, top_p=0.9, max_tokens=300)),
        script,
        requested_agent="billing",
    )

    assert script.sampling[0] == {"temperature": 0.1, "max_tokens": 300, "top_p": 0.9}
    assert "final answer:" not in script.prompts[0]


def test_a_step_that_may_choose_a_tool_is_told_the_wording_but_keeps_the_agents_temperature() -> (
    None
):
    script = Script(tool("calculator", "6*7"), ANSWER)
    with use_reply_style(PRESETS["creative"]):
        run(
            FakeCatalog(agent("math", tools=["calculator"], temperature=0.1, max_steps=2)),
            script,
            requested_agent="math",
        )

    assert "exploratory" in script.prompts[0]  # wording only: it cannot disturb a tool call
    assert (
        script.sampling[0]["temperature"] == 0.1
    )  # the choosing step keeps the agent's own temperature
    assert (
        script.sampling[1]["temperature"] == 1.4
    )  # the last step has to answer: the person's temperature


def test_top_p_and_a_token_cap_never_reach_an_agent_from_the_users_style() -> None:
    script = Script(ANSWER)
    with use_reply_style(ReplyStyle("custom", temperature=0.5, top_p=0.4, max_tokens=64)):
        run(FakeCatalog(agent("billing")), script, requested_agent="billing")

    assert script.sampling[0] == {"temperature": 0.5}
    assert "about 50 words" in script.prompts[0]
