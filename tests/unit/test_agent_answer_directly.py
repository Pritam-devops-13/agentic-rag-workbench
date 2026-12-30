"""A question the classifier says needs no tool skips the agent's tool-choosing model call."""

from __future__ import annotations

import pytest

import ai_engineer_lab.graphs.agent as agent_module

pytestmark = pytest.mark.unit

AGENTS = [agent_module]
ROUTER_REPLY = '{"tool": "calculator", "input": "6 * 7"}'
ANSWER_REPLY = '{"answer": "Paris", "confidence": "high"}'


@pytest.fixture(params=AGENTS, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
def agent(request, monkeypatch):
    module = request.param
    prompts: list[str] = []

    def fake_chat(messages):
        prompt = messages[0]["content"]
        prompts.append(prompt)
        is_router = prompt.startswith("You are a router")
        return (ROUTER_REPLY if is_router else ANSWER_REPLY), 10

    monkeypatch.setattr(module, "_chat", fake_chat)
    return module, prompts


def _run(module, **state):
    initial = {"user_input": "What is the capital of France?", "retry_count": 0, "trace": [], **state}
    initial.setdefault("total_tokens", 0)
    return module.build_graph().invoke(initial)


def test_with_the_flag_the_router_model_is_never_asked(agent) -> None:
    module, prompts = agent

    state = _run(module, answer_directly=True)

    assert not any(p.startswith("You are a router") for p in prompts)
    assert len(prompts) == 1  # only the answer call
    assert any("skipped: the question needs no tool" in line for line in state["trace"])
    assert state["total_tokens"] == 10
    assert state.get("tool_result") is None  # no tool ran
    assert state["final_answer"]


def test_without_the_flag_the_router_still_chooses_a_tool(agent) -> None:
    module, prompts = agent

    state = _run(module)

    assert prompts[0].startswith("You are a router")
    assert state["selected_tool"] == "calculator"
    assert state["total_tokens"] == 20  # router call + answer call


def test_the_answer_may_fall_back_to_its_own_knowledge_when_a_tool_finds_nothing(agent) -> None:
    module, prompts = agent

    _run(module)

    answer_prompt = prompts[-1]
    assert "Tool result:" in answer_prompt
    assert "answer from your own knowledge" in answer_prompt


@pytest.mark.parametrize("module", AGENTS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_run_agent_passes_the_flag_into_the_graph(module, monkeypatch) -> None:
    seen = {}

    class FakeGraph:
        def invoke(self, initial):
            seen.update(initial)
            return {"final_answer": "x", "trace": []}

    monkeypatch.setattr(module, "build_graph", lambda: FakeGraph())
    monkeypatch.setattr(module, "setup_experiment", lambda name: None)
    monkeypatch.setattr(module.mlflow, "start_run", lambda **kw: _Null())
    for name in ("log_params", "log_metrics", "log_text"):
        monkeypatch.setattr(module.mlflow, name, lambda *a, **k: None)

    module.run_agent("q", answer_directly=True)
    assert seen["answer_directly"] is True
    seen.clear()
    module.run_agent("q")
    assert "answer_directly" not in seen


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# ── a model that answers the JSON format with nothing ────────────────────────


@pytest.mark.parametrize("module", AGENTS, ids=["agent"])
def test_an_empty_structured_answer_gets_one_plain_retry(module, monkeypatch) -> None:
    calls: list[str] = []

    def fake_chat(messages):
        prompt = messages[0]["content"]
        calls.append(prompt)
        return ("def add(a, b): return a + b", 7) if "ONLY JSON" not in prompt else ("", 3)

    monkeypatch.setattr(module, "_chat", fake_chat)

    state = module.build_graph().invoke(
        {"user_input": "write add", "retry_count": 0, "trace": [], "total_tokens": 0, "answer_directly": True}
    )

    assert state["final_answer"] == "def add(a, b): return a + b"
    assert "ONLY JSON" not in calls[-1]  # the last call asked without the format
    assert any("returned nothing" in line for line in state["trace"])
    assert state["total_tokens"] == 3 * module.MAX_RETRIES + 7


def test_a_normal_structured_answer_makes_no_extra_call(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        agent_module, "_chat", lambda m: calls.append(m[0]["content"]) or (ANSWER_REPLY, 5)
    )

    agent_module.build_graph().invoke(
        {"user_input": "q", "retry_count": 0, "trace": [], "total_tokens": 0, "answer_directly": True}
    )

    assert len(calls) == 1
