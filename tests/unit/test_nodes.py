"""Unit tests for graph nodes with a mocked LLM.

Targets the canonical agent graph's nodes.
built so far (Pydantic validation + Command routing + retry-with-feedback),
and it's the one that had a real bug (see TestFullGraphRegression below).

_chat() is monkeypatched directly rather than mocking the OpenAI client —
it's the single choke point every node calls through, so patching it there
keeps these tests fast (no network) and decoupled from Ollama's SDK shape.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from langgraph.types import Command

from ai_engineer_lab.graphs import agent as sc

pytestmark = pytest.mark.unit


def _base_state(**overrides) -> dict:
    state = {"user_input": "What is 2+2?", "retry_count": 0, "trace": [], "total_tokens": 0}
    state.update(overrides)
    return state


class TestRouterNode:
    @patch.object(sc, "_chat")
    def test_valid_tool_choice_on_first_attempt(self, mock_chat) -> None:
        mock_chat.return_value = ('{"tool": "calculator", "input": "2+2"}', 10)

        result = sc.router_node(_base_state())

        assert isinstance(result, Command)
        assert result.update["selected_tool"] == "calculator"
        assert result.update["tool_input"] == "2+2"
        assert result.update["retry_count"] == 1
        assert result.goto == "execute_tool"

    @patch.object(sc, "_chat")
    def test_none_tool_routes_directly_to_answer(self, mock_chat) -> None:
        mock_chat.return_value = ('{"tool": "none", "input": ""}', 6)

        result = sc.router_node(_base_state())

        assert result.update["selected_tool"] == "none"
        assert result.goto == "answer"

    @patch.object(sc, "_chat")
    def test_invalid_tool_name_loops_back_with_retries_left(self, mock_chat) -> None:
        mock_chat.return_value = ('{"tool": "Kalkulator", "input": "2+2"}', 8)

        result = sc.router_node(_base_state(retry_count=0))

        assert result.goto == "router"
        assert result.update["retry_count"] == 1
        assert "last_error" in result.update
        assert "calculator" in result.update["last_error"]  # names the valid options
        assert result.update["last_raw"] == '{"tool": "Kalkulator", "input": "2+2"}'

    @patch.object(sc, "_chat")
    def test_gives_up_after_max_retries(self, mock_chat) -> None:
        mock_chat.return_value = ("garbage, no json here", 5)

        result = sc.router_node(_base_state(retry_count=sc.MAX_RETRIES - 1))

        assert result.goto == "answer"
        assert result.update["retry_count"] == sc.MAX_RETRIES

    @patch.object(sc, "_chat")
    def test_feedback_from_previous_failure_reaches_the_prompt(self, mock_chat) -> None:
        mock_chat.return_value = ('{"tool": "calculator", "input": "2+2"}', 10)

        sc.router_node(
            _base_state(
                retry_count=1,
                last_error="tool: Input should be 'calculator', 'date', 'lookup' or 'none'",
                last_raw='{"tool": "Kalkulator", "input": "2+2"}',
            )
        )

        sent_prompt = mock_chat.call_args[0][0][0]["content"]
        assert "Kalkulator" in sent_prompt
        assert "Input should be 'calculator'" in sent_prompt


class TestExecuteToolNode:
    def test_runs_the_selected_tool(self) -> None:
        state = _base_state(selected_tool="calculator", tool_input="2+2")

        result = sc.execute_tool_node(state)

        assert isinstance(result, Command)
        assert result.update["tool_result"] == "4"
        assert result.goto == "answer"


class TestAnswerNode:
    @patch.object(sc, "_chat")
    def test_valid_structured_answer(self, mock_chat) -> None:
        mock_chat.return_value = ('{"answer": "4", "confidence": "high"}', 12)

        result = sc.answer_node(_base_state(tool_result="4"))

        assert result.update["final_answer"] == "4"
        assert result.update["answer_retry_count"] == 1
        assert result.goto == "__end__" or result.goto is sc.END

    @patch.object(sc, "_chat")
    def test_invalid_json_loops_back_with_retries_left(self, mock_chat) -> None:
        mock_chat.return_value = ("not json at all", 5)

        result = sc.answer_node(_base_state(answer_retry_count=0))

        assert result.goto == "answer"
        assert result.update["answer_retry_count"] == 1
        assert result.update["answer_last_error"] == "no valid JSON found"
        assert result.update["answer_last_raw"] == "not json at all"

    @patch.object(sc, "_chat")
    def test_falls_back_to_raw_text_after_max_retries(self, mock_chat) -> None:
        mock_chat.return_value = ("still not json", 5)

        result = sc.answer_node(_base_state(answer_retry_count=sc.MAX_RETRIES - 1))

        assert result.update["final_answer"] == "still not json"
        assert result.goto == "__end__" or result.goto is sc.END


class TestFullGraphRegression:
    """Regression coverage for the schema-channel bug in retry state:
    a state key a node returns that isn't declared in AgentState is silently
    dropped by LangGraph, so a retry counter never advances and the self-loop
    never terminates. These tests exercise the REAL compiled graph (not just
    individual node functions) so they'd catch that class of bug immediately.
    """

    @patch.object(sc, "_chat")
    def test_router_retries_then_succeeds_end_to_end(self, mock_chat) -> None:
        mock_chat.side_effect = [
            ('{"tool": "Kalkulator", "input": "2+2"}', 8),
            ('{"tool": "calculator", "input": "2+2"}', 9),
            ('{"answer": "4", "confidence": "high"}', 6),
        ]

        graph = sc.build_graph()
        state = graph.invoke(_base_state())

        assert state["retry_count"] == 2  # attempt 1 failed, attempt 2 succeeded
        assert state["final_answer"] == "4"

    @patch.object(sc, "_chat")
    def test_answer_retries_increment_across_iterations(self, mock_chat) -> None:
        mock_chat.side_effect = [
            ('{"tool": "none", "input": ""}', 5),
            ("not json at all", 5),
            ("still not json", 5),
            ('{"answer": "hi there", "confidence": "medium"}', 6),
        ]

        graph = sc.build_graph()
        state = graph.invoke(_base_state())

        assert state["answer_retry_count"] == 3  # attempts 1-2 failed, attempt 3 succeeded
        assert state["final_answer"] == "hi there"

    @patch.object(sc, "_chat")
    def test_terminates_when_both_stages_exhaust_retries(self, mock_chat) -> None:
        mock_chat.return_value = ("garbage, no json here", 5)

        graph = sc.build_graph()
        state = graph.invoke(_base_state())

        assert state["retry_count"] == sc.MAX_RETRIES
        assert state["answer_retry_count"] == sc.MAX_RETRIES
        assert state["final_answer"] == "garbage, no json here"
        assert mock_chat.call_count == sc.MAX_RETRIES * 2
