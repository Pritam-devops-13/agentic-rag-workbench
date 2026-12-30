"""traced_node: one child span per agent step, with that step's tokens, only inside an open trace."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import ai_engineer_lab.tracking.node_spans as node_spans
from ai_engineer_lab.tracking.node_spans import traced_node, use_redactor

pytestmark = pytest.mark.unit


class FakeSpan:
    def __init__(self, record: dict) -> None:
        self.record = record

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def set_attribute(self, key, value) -> None:
        self.record["attributes"][key] = value

    def set_outputs(self, outputs) -> None:
        self.record["outputs"] = outputs


@pytest.fixture
def mlflow_spans(monkeypatch):
    spans: list[dict] = []
    state = SimpleNamespace(active=True)

    def start_span(**kwargs):
        record = {"start": kwargs, "attributes": {}}
        spans.append(record)
        return FakeSpan(record)

    fake = SimpleNamespace(
        get_current_active_span=lambda: object() if state.active else None, start_span=start_span
    )
    monkeypatch.setattr(node_spans, "mlflow", fake)
    return spans, state


def test_a_node_inside_a_trace_becomes_a_span_with_its_tokens(mlflow_spans) -> None:
    spans, _ = mlflow_spans

    @traced_node("router")
    def node(state):
        return {
            "total_tokens": state["total_tokens"] + 40,
            "trace": [*state["trace"], "[router] chose x"],
        }

    result = node({"total_tokens": 10, "trace": ["[model_router] earlier"]})

    assert result["total_tokens"] == 50
    [span] = spans
    assert span["start"]["name"] == "router"
    assert span["attributes"]["mlflow.chat.tokenUsage"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 40,  # this step's share, not the running total
    }
    assert span["outputs"] == {"step": ["[router] chose x"]}  # only the new line


def test_a_command_result_is_read_through_its_update(mlflow_spans) -> None:
    spans, _ = mlflow_spans

    @traced_node("answer")
    def node(state):
        return SimpleNamespace(
            update={"total_tokens": 7, "trace": ["[answer] done"]}, goto="__end__"
        )

    node({"total_tokens": 0, "trace": []})

    assert spans[0]["attributes"]["mlflow.chat.tokenUsage"]["total_tokens"] == 7
    assert spans[0]["attributes"]["next_step"] == "__end__"


def test_a_step_that_spent_nothing_carries_no_usage(mlflow_spans) -> None:
    spans, _ = mlflow_spans

    @traced_node("execute_tool")
    def node(state):
        return {"tool_result": "84", "trace": ["[execute_tool] calculator -> 84"]}

    node({"total_tokens": 5, "trace": []})

    assert "mlflow.chat.tokenUsage" not in spans[0]["attributes"]


def test_without_an_open_trace_the_node_just_runs(mlflow_spans) -> None:
    spans, state = mlflow_spans
    state.active = False

    @traced_node("router")
    def node(state):
        return {"selected_tool": "none"}

    assert node({}) == {"selected_tool": "none"}
    assert spans == []  # no stray trace in whatever experiment is active


def test_the_text_of_a_step_is_redacted_before_it_is_stored(mlflow_spans) -> None:
    spans, _ = mlflow_spans

    @traced_node("answer")
    def node(state):
        return {"trace": ["[answer] reach bob@example.com"]}

    with use_redactor(lambda text: text.replace("bob@example.com", "[REDACTED_EMAIL]")):
        node({"trace": []})

    assert spans[0]["outputs"] == {"step": ["[answer] reach [REDACTED_EMAIL]"]}


def test_the_redactor_does_not_outlive_its_block(mlflow_spans) -> None:
    spans, _ = mlflow_spans

    @traced_node("answer")
    def node(state):
        return {"trace": ["[answer] bob@example.com"]}

    with use_redactor(lambda text: "X"):
        pass
    node({"trace": []})

    assert spans[0]["outputs"] == {"step": ["[answer] bob@example.com"]}  # back to the default


def test_the_wrapper_keeps_the_nodes_name_and_signature_for_langgraph() -> None:
    @traced_node("router")
    def my_node(state: dict) -> dict:
        """docstring"""
        return {}

    assert my_node.__name__ == "my_node" and my_node.__doc__ == "docstring"
    assert hasattr(my_node, "__wrapped__")
