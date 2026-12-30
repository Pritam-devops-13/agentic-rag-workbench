from __future__ import annotations

import pytest

from ai_engineer_lab.graphs import agent
from ai_engineer_lab.graphs.tools import tool_catalog
from ai_engineer_lab.prompts import registry

SCHEMA = 'Respond with ONLY JSON: {"answer": "<answer>", "confidence": "low"|"medium"|"high"}'
QUESTION = 'What is "2+2"?'
FEEDBACKS = ["", agent._feedback_block('{"tool": "x"}', "tool: Input should be 'calculator'")]


def state(**extra) -> dict:
    return {"user_input": QUESTION, **extra}


@pytest.mark.parametrize("feedback", FEEDBACKS)
def test_the_router_prompt_is_the_text_the_agent_used_to_build(feedback: str) -> None:
    expected = (
        "You are a router. Choose exactly ONE tool to answer the user's question.\n"
        f"Available tools:\n{tool_catalog()}\n\n"
        'Respond with ONLY a JSON object, no prose: {"tool": "<name>", "input": "<argument>"}\n'
        'If no tool fits, use {"tool": "none", "input": ""}.\n'
        f"{feedback}\n"
        f'User question: "{QUESTION}"'
    )

    prompt, versions = agent._render_prompt(
        state(), "agent_router", tool_catalog=tool_catalog(), feedback=feedback
    )

    assert prompt == expected
    assert versions == {"agent_router": "v1"}


@pytest.mark.parametrize("feedback", FEEDBACKS)
def test_the_answer_prompt_without_a_tool_is_unchanged(feedback: str) -> None:
    expected = f"Answer the user's question concisely.\n{SCHEMA}{feedback}\n\nQuestion: \"{QUESTION}\""

    prompt, _ = agent._render_prompt(state(), "agent_answer", feedback=feedback)

    assert prompt == expected


@pytest.mark.parametrize("feedback", FEEDBACKS)
def test_the_answer_prompt_with_a_tool_is_unchanged(feedback: str) -> None:
    expected = (
        "Use the tool result to answer the user's question in one concise sentence. If the tool result does not "
        "contain the answer, ignore it, answer from your own knowledge and say the tool had no result.\n"
        f"{SCHEMA}{feedback}\n\n"
        f'Question: "{QUESTION}"\n'
        "Tool result: 4"
    )

    prompt, _ = agent._render_prompt(state(), "agent_answer_tool", feedback=feedback, tool_result="4")

    assert prompt == expected


def test_the_plain_answer_prompt_is_unchanged_with_and_without_a_tool_result() -> None:
    base = f'Answer the user\'s question concisely.\n\nQuestion: "{QUESTION}"'

    without, _ = agent._render_prompt(state(), "agent_answer_plain", tool_result=None)
    with_result, _ = agent._render_prompt(state(), "agent_answer_plain", tool_result="4")
    empty_result, _ = agent._render_prompt(state(), "agent_answer_plain", tool_result="")

    assert without == base
    assert with_result == base + "\nTool result (ignore it if it does not help): 4"
    assert empty_result == base + "\nTool result (ignore it if it does not help): "


def test_the_conversation_context_still_goes_in_front_of_the_prompt() -> None:
    prompt, _ = agent._render_prompt(state(context="CTX"), "agent_answer", feedback="")

    assert prompt.startswith("CTX")
    assert prompt.endswith(f'Question: "{QUESTION}"')


def test_versions_accumulate_across_stages() -> None:
    _, versions = agent._render_prompt(
        state(prompt_versions={"agent_router": "v7"}), "agent_answer", feedback=""
    )

    assert versions == {"agent_router": "v7", "agent_answer": "v1"}


def test_a_question_that_looks_like_a_template_is_not_evaluated() -> None:
    prompt, _ = agent._render_prompt(
        {"user_input": "{{ 7 * 7 }} {% if x %}hi{% endif %}"}, "agent_answer", feedback=""
    )

    assert "{{ 7 * 7 }}" in prompt and "49" not in prompt


def test_agent_prompts_are_not_listed_as_prompt_lab_templates() -> None:
    assert not any(name.startswith("agent_") for name in registry.list_all())
    assert registry.get("agent_router").name == "agent_router"
