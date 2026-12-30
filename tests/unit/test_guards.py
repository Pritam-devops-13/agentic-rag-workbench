"""Unit tests for graph circuit breakers."""
from __future__ import annotations

import time

import pytest

from ai_engineer_lab.graphs.guards import (
    StepLimitExceeded,
    TokenBudgetExceeded,
    guard_step_count,
    guard_token_budget,
    safe_run_tool,
)

pytestmark = pytest.mark.unit


class TestGuardStepCount:
    def test_increments_counter_under_limit(self) -> None:
        update = guard_step_count({"step_count": 2}, max_steps=5)
        assert update == {"step_count": 3}

    def test_starts_at_zero_when_absent(self) -> None:
        update = guard_step_count({}, max_steps=5)
        assert update == {"step_count": 1}

    def test_raises_past_limit(self) -> None:
        with pytest.raises(StepLimitExceeded, match="max_steps=3"):
            guard_step_count({"step_count": 3}, max_steps=3)

    def test_uses_custom_counter_key(self) -> None:
        update = guard_step_count({"answer_step_count": 1}, max_steps=5, counter_key="answer_step_count")
        assert update == {"answer_step_count": 2}


class TestGuardTokenBudget:
    def test_allows_under_budget(self) -> None:
        guard_token_budget({"total_tokens": 500}, max_tokens=1000)  # should not raise

    def test_raises_at_budget(self) -> None:
        with pytest.raises(TokenBudgetExceeded, match="max_tokens=1000"):
            guard_token_budget({"total_tokens": 1000}, max_tokens=1000)

    def test_raises_over_budget(self) -> None:
        with pytest.raises(TokenBudgetExceeded):
            guard_token_budget({"total_tokens": 1500}, max_tokens=1000)


class TestSafeRunTool:
    def test_returns_normal_result_on_success(self) -> None:
        result = safe_run_tool(lambda x: f"ok:{x}", "input")
        assert result == "ok:input"

    def test_catches_exception_without_crashing(self) -> None:
        def broken_tool(x: str) -> str:
            raise ValueError("boom")

        result = safe_run_tool(broken_tool, "input")
        assert "tool error" in result
        assert "ValueError" in result
        assert "boom" in result

    def test_enforces_timeout(self) -> None:
        def slow_tool(x: str) -> str:
            time.sleep(2)
            return "too late"

        started = time.perf_counter()
        result = safe_run_tool(slow_tool, "input", timeout_s=0.2)
        assert "timed out" in result
        # The caller is answered when the timeout fires, not when the tool ends (leaving a ``with ThreadPoolExecutor`` block waited
        # for the whole 2 s, and this test passed all the same: it only read the message).
        assert time.perf_counter() - started < 1.0


class TestGraphRecursionLimitIntegration:
    """Confirms LangGraph's own built-in recursion_limit still works as the
    outermost safety net, and that guard_step_count fires FIRST (with a more
    descriptive error) when its max_steps is the tighter of the two ceilings.
    """

    def _build_looping_graph(self):
        from langgraph.graph import START, StateGraph

        def loop_node(state: dict) -> dict:
            return guard_step_count(state, max_steps=5)

        def route(state: dict) -> str:
            return "loop"  # always loops -- deliberately never stops on its own

        builder = StateGraph(dict)
        builder.add_node("loop", loop_node)
        builder.add_edge(START, "loop")
        builder.add_conditional_edges("loop", route, {"loop": "loop"})
        return builder.compile()

    def test_our_guard_fires_before_a_looser_recursion_limit(self) -> None:
        graph = self._build_looping_graph()  # our guard trips at max_steps=5
        with pytest.raises(StepLimitExceeded):
            graph.invoke({}, config={"recursion_limit": 50})

    def test_recursion_limit_fires_if_it_is_the_tighter_ceiling(self) -> None:
        from langgraph.errors import GraphRecursionError

        graph = self._build_looping_graph()  # our guard trips at max_steps=5
        with pytest.raises(GraphRecursionError):
            graph.invoke({}, config={"recursion_limit": 3})
