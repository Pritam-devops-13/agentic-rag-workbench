"""Regression tests for graphs hardening, safety bounds, and shared helpers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import get_args

import pytest

from ai_engineer_lab.graphs import (
    _helpers,
    _hitl,
    agent,
    hitl_agent,
    hitl_retention,
    map_reduce_agent,
    model_routing,
    rag_agent,
    tools,
)

pytestmark = pytest.mark.unit


def test_calculator_bounds_pow_rejects_bool_and_handles_deep_nesting() -> None:
    assert tools.calculator("2 ** 10000000").startswith("calculator error:")
    assert tools.calculator("2000000 ** 2").startswith("calculator error:")
    assert tools.calculator("True + True").startswith("calculator error:")
    nested = "(1+" * 40 + "1" + ")" * 40
    assert tools.calculator(nested).startswith("calculator error:")
    assert tools.calculator("2 ** 10") == "1024"


def test_tool_choice_literal_matches_tools_registry() -> None:
    literal_tools = set(get_args(agent.ToolChoice.model_fields["tool"].annotation))
    assert literal_tools == {*tools.TOOLS, "none"}


def test_validate_decision_rejects_non_string_edit_and_strips_extra_keys() -> None:
    with pytest.raises(ValueError, match="edited_action"):
        hitl_agent.validate_decision({"decision": "edit", "edited_action": None})
    with pytest.raises(ValueError, match="edited_action must be a string"):
        hitl_agent.validate_decision({"decision": "edit", "edited_action": 123})
    with pytest.raises(ValueError, match="reason must be a string"):
        hitl_agent.validate_decision({"decision": "approve", "reason": 99})

    cleaned = hitl_agent.validate_decision(
        {"decision": "approve", "reason": "ok", "extra": "drop-me"}
    )
    assert cleaned == {"decision": "approve", "reason": "ok"}
    assert (
        hitl_agent.validate_decision(
            {"decision": "edit", "edited_action": None}, allow_empty_edit=True
        )
        == {"decision": "edit", "edited_action": ""}
    )


def test_extract_json_handles_nested_objects_and_trailing_braces() -> None:
    assert _helpers.extract_json('prefix {"a": {"b": 1}} trailing {not json}') == {"a": {"b": 1}}
    assert _helpers.extract_json("[1, 2, 3]") is None
    assert _helpers.extract_json("no braces") is None


def test_model_routing_does_not_retry_unrelated_temperature_error_and_handles_empty_choices() -> None:
    calls = 0

    class FakeCompletions:
        def __init__(self, mode: str) -> None:
            self.mode = mode

        def create(self, **kwargs):
            nonlocal calls
            calls += 1
            if self.mode == "unrelated":
                raise RuntimeError("ambient temperature sensor offline")
            return SimpleNamespace(choices=[], usage=None)

    fake_settings = SimpleNamespace(
        llm_model="m-default",
        llm_endpoints=["m-default"],
        llm_router_model=None,
        llm_code_model=None,
        llm_tool_model=None,
        llm_general_model=None,
    )
    with pytest.raises(RuntimeError, match="sensor offline"):
        model_routing.route_agent_model(
            "ambiguous prompt xyzzy",
            settings=fake_settings,  # type: ignore[arg-type]
            client=SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions("unrelated"))),  # type: ignore[arg-type]
        )
    assert calls == 1

    calls = 0
    routed = model_routing.route_agent_model(
        "ambiguous prompt xyzzy",
        settings=fake_settings,  # type: ignore[arg-type]
        client=SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions("empty"))),  # type: ignore[arg-type]
    )
    assert routed["selected_model"] == "m-default"
    assert calls == 1


def test_rag_agent_generator_handles_empty_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kw: SimpleNamespace(choices=[]))
        )
    )
    monkeypatch.setattr(rag_agent, "get_llm_client", lambda: fake_client)
    monkeypatch.setattr(rag_agent, "get_llm_model", lambda _s: "m")
    monkeypatch.setattr(rag_agent, "get_settings", lambda: SimpleNamespace())
    assert rag_agent.OllamaAnswerGenerator().generate("q", "ctx") == ""


def test_map_reduce_handles_empty_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    class EmptyGraph:
        def stream(self, initial, stream_mode):
            return iter(())

    monkeypatch.setattr(map_reduce_agent, "build_graph", lambda: EmptyGraph())
    monkeypatch.setattr(map_reduce_agent, "setup_experiment", lambda _name: None)
    monkeypatch.setattr(map_reduce_agent, "get_settings", lambda: SimpleNamespace(llm_model="m"))
    monkeypatch.setattr(map_reduce_agent.mlflow, "start_run", lambda **kw: _null_run())
    monkeypatch.setattr(map_reduce_agent.mlflow, "log_params", lambda p: None)
    monkeypatch.setattr(map_reduce_agent.mlflow, "log_metrics", lambda m: None)
    monkeypatch.setattr(map_reduce_agent.mlflow, "log_text", lambda t, n: None)

    result = map_reduce_agent.run_map_reduce([])
    assert result["questions"] == []
    assert result["total_tokens"] == 0


class _null_run:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_forget_idempotency_loops_past_single_page() -> None:
    stored = {f"k{i}": i for i in range(1200)}

    class PagedStore:
        def search(self, namespace, limit: int = 1000):
            return [SimpleNamespace(key=k) for k in list(stored)[:limit]]

        def delete(self, namespace, key: str) -> None:
            stored.pop(key, None)

    removed = hitl_retention.forget_idempotency(PagedStore(), "t-1", page_size=500)
    assert removed == 1200
    assert stored == {}


def test_shared_hitl_edit_helper_reassesses_risk() -> None:
    decision, update, edited = _hitl.apply_tool_approval_response(
        {"decision": "edit", "edited_action": "delete production database"},
        tool_name="lookup",
        allow_empty_edit=False,
    )
    assert decision["decision"] == "edit"
    assert edited == "delete production database"
    assert update["risk_level"] == "high"
    assert update["status"] == "approved"
    with pytest.raises(ValueError, match="edited_action"):
        _hitl.apply_tool_approval_response(
            {"decision": "edit", "edited_action": None},
            tool_name="lookup",
            allow_empty_edit=False,
        )
