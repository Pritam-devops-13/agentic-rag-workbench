"""run_agent records into a given experiment id, redacted, without the process-wide experiment."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import ai_engineer_lab.graphs.agent as agent_module

pytestmark = pytest.mark.unit

AGENTS = [agent_module]


class _Run:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(params=AGENTS, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
def agent(request, monkeypatch):
    module = request.param
    recorded = SimpleNamespace(start=[], params={}, texts={}, experiments=[])

    fake_graph = SimpleNamespace(
        invoke=lambda initial: {
            "final_answer": "Reach bob@example.com",
            "trace": ["step for alice@example.com"],
            "tool_input": "carol@example.com",
            "selected_tool": "calculator",
            "total_tokens": 5,
        }
    )
    monkeypatch.setattr(module, "build_graph", lambda: fake_graph)
    monkeypatch.setattr(module, "setup_experiment", lambda name: recorded.experiments.append(name))
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(module, "get_llm_model", lambda settings=None: "model-a")
    monkeypatch.setattr(
        module.mlflow, "start_run", lambda **kw: recorded.start.append(kw) or _Run()
    )
    monkeypatch.setattr(module.mlflow, "log_params", recorded.params.update)
    monkeypatch.setattr(module.mlflow, "log_metrics", lambda metrics: None)
    monkeypatch.setattr(
        module.mlflow, "log_text", lambda text, name: recorded.texts.__setitem__(name, text)
    )
    return module, recorded


def test_by_name_the_experiment_is_selected_for_the_process(agent) -> None:
    module, recorded = agent

    module.run_agent("question", experiment_name="my-experiment")

    assert recorded.experiments == ["my-experiment"]
    assert recorded.start[0]["experiment_id"] is None


def test_by_id_the_run_goes_to_that_experiment_and_nothing_global_is_set(agent) -> None:
    module, recorded = agent

    module.run_agent("question", experiment_id="exp-org")

    assert recorded.experiments == []
    assert recorded.start[0]["experiment_id"] == "exp-org"


def test_text_is_stored_as_it_is_unless_a_redactor_is_given(agent) -> None:
    module, recorded = agent

    module.run_agent("question", experiment_id="exp-org")

    assert "bob@example.com" in recorded.texts["answer.txt"]
    assert recorded.params["question"] == "question"


def test_a_redactor_is_applied_to_everything_that_is_stored(agent) -> None:
    module, recorded = agent

    module.run_agent(
        "mail dave@example.com",
        experiment_id="exp-org",
        redact=lambda text: text.replace("@example.com", "@[redacted]"),
    )

    stored = " ".join([*recorded.texts.values(), *map(str, recorded.params.values())])
    assert "@example.com" not in stored
    assert recorded.params["question"] == "mail dave@[redacted]"
    assert recorded.params["tool_input"] == "carol@[redacted]"


def test_the_returned_state_is_not_redacted(agent) -> None:
    module, _ = agent

    state = module.run_agent("question", experiment_id="exp-org", redact=lambda text: "[x]")

    assert state["final_answer"] == "Reach bob@example.com"
