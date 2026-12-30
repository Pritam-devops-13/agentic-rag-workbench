"""Every model call an agent makes is attributed to the node that made it, with its own model's price.

The agent graphs and the model router run for real here; only the model client is faked.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import ai_engineer_lab.core.config as config
import ai_engineer_lab.graphs.agent as agent_module
import ai_engineer_lab.graphs.model_routing as model_routing
from ai_engineer_lab.clients.usage import measure
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit

AGENTS = [agent_module]
ROUTER_REPLY = '{"tool": "calculator", "input": "6 * 7"}'
ANSWER_REPLY = '{"answer": "42", "confidence": "high"}'
SETTINGS = Settings(
    _env_file=None,
    llm_model="paid-model",
    llm_router_model="cheap-model",
    llm_endpoints=["paid-model", "cheap-model"],
    # Pinned: the per-task models otherwise come from a developer's real .env.
    llm_tool_model="paid-model",
    llm_code_model="paid-model",
    llm_general_model="paid-model",
    llm_pricing={
        "paid-model": {"input_per_1k": 0.01, "output_per_1k": 0.03},
        "cheap-model": {"input_per_1k": 0, "output_per_1k": 0},
    },
)


class Client:
    """Answers the way a model would, reporting usage: 100 tokens in, 20 out, on every call."""

    def __init__(self) -> None:
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        prompt = kwargs["messages"][-1]["content"]
        system = (
            kwargs["messages"][0]["content"] if kwargs["messages"][0]["role"] == "system" else ""
        )
        if "Classify the user's request" in system:
            text = '{"task_type": "general", "reason": "test"}'
        elif "You are a router" in prompt:
            text = ROUTER_REPLY
        else:
            text = ANSWER_REPLY
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))], usage=usage
        )


@pytest.fixture(autouse=True)
def fake_models(monkeypatch):
    client = Client()
    monkeypatch.setattr(config, "get_settings", lambda: SETTINGS)
    for module in (*AGENTS, model_routing):
        monkeypatch.setattr(module, "get_llm_client", lambda *a, **k: client)
    for module in AGENTS:
        monkeypatch.setattr(module, "get_settings", lambda: SETTINGS)
    return client


def run(module, **state):
    initial = {
        "user_input": "What is 6 * 7?",
        "retry_count": 0,
        "trace": [],
        "total_tokens": 0,
        **state,
    }
    return module.build_graph().invoke(initial)


@pytest.mark.parametrize("module", AGENTS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_router_and_the_answer_nodes_each_report_their_own_call(module) -> None:
    with measure() as meter:
        run(module)

    assert [c["stage"] for c in meter.detail] == ["router", "answer"]
    assert all(
        (c["model"], c["input_tokens"], c["output_tokens"]) == ("paid-model", 100, 20)
        for c in meter.detail
    )
    assert all(c["cost_usd"] == pytest.approx(0.01 * 0.1 + 0.03 * 0.02) for c in meter.detail)
    assert meter.total_cost_usd == pytest.approx(2 * (0.001 + 0.0006))


@pytest.mark.parametrize("module", AGENTS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_a_question_that_needs_no_tool_skips_the_router_call_and_the_breakdown_shows_it(
    module,
) -> None:
    with measure() as meter:
        run(module, answer_directly=True)

    assert [c["stage"] for c in meter.detail] == ["answer"]


def test_the_model_classifier_is_its_own_stage_priced_by_its_own_model() -> None:
    with measure() as meter:
        route = model_routing.route_agent_model("And after the revision?", settings=SETTINGS)
        run(agent_module, answer_directly=True)

    assert route["routing_source"] == "llm"
    assert [(c["stage"], c["model"]) for c in meter.detail] == [
        ("model-routing", "cheap-model"),
        ("answer", "paid-model"),
    ]
    assert meter.detail[0]["cost_usd"] == 0.0 and meter.detail[1]["cost_usd"] > 0


def test_a_retry_shows_up_as_another_call_of_the_same_stage(monkeypatch, fake_models) -> None:
    replies = iter(["not json at all", ROUTER_REPLY])
    original = fake_models.create

    def flaky(**kwargs):
        if "You are a router" in kwargs["messages"][-1]["content"]:
            response = original(**kwargs)
            response.choices[0].message.content = next(replies)
            return response
        return original(**kwargs)

    monkeypatch.setattr(fake_models, "create", flaky)

    with measure() as meter:
        run(agent_module)

    assert [c["stage"] for c in meter.detail] == ["router", "router", "answer"]
