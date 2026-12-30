from __future__ import annotations

import pytest

from ai_engineer_lab.evaluation.basic_scorers import ResponseMetrics, score_response


class TestResponseMetrics:
    def test_from_response_basic(self) -> None:
        metrics = ResponseMetrics.from_response(
            response="This is a test response",
            latency_seconds=1.5,
            tokens=10,
        )
        assert metrics.response == "This is a test response"
        assert metrics.latency_seconds == 1.5
        assert metrics.tokens == 10

    def test_length_words_calculated(self) -> None:
        metrics = ResponseMetrics.from_response(
            response="One two three",
            latency_seconds=1.0,
            tokens=5,
        )
        assert metrics.length_words == 3

    def test_has_code_detected(self) -> None:
        response_with_code = "Here is code:\n```python\nprint('hi')\n```"
        metrics = ResponseMetrics.from_response(
            response=response_with_code,
            latency_seconds=1.0,
            tokens=20,
        )
        assert metrics.has_code is True

    def test_has_code_not_detected(self) -> None:
        response_no_code = "This is just plain text"
        metrics = ResponseMetrics.from_response(
            response=response_no_code,
            latency_seconds=1.0,
            tokens=10,
        )
        assert metrics.has_code is False

    def test_hedging_detected(self) -> None:
        response_with_hedging = "I think the answer might be maybe yes"
        metrics = ResponseMetrics.from_response(
            response=response_with_hedging,
            latency_seconds=1.0,
            tokens=15,
        )
        assert metrics.has_hedging is True

    def test_hedging_not_detected(self) -> None:
        response_confident = "The answer is yes"
        metrics = ResponseMetrics.from_response(
            response=response_confident,
            latency_seconds=1.0,
            tokens=10,
        )
        assert metrics.has_hedging is False

    def test_cost_calculated(self) -> None:
        metrics = ResponseMetrics.from_response(
            response="test",
            latency_seconds=1.0,
            tokens=100,
            model="llama3.2:1b",
        )
        # Llama is local/free, so cost should be 0
        assert metrics.cost_usd == 0.0

    def test_to_dict_includes_all_metrics(self) -> None:
        metrics = ResponseMetrics.from_response(
            response="test response",
            latency_seconds=2.5,
            tokens=50,
        )
        d = metrics.to_dict()
        assert "length_words" in d
        assert "has_code" in d
        assert "has_hedging" in d
        assert "latency_seconds" in d
        assert "tokens" in d
        assert "cost_usd" in d

    def test_to_dict_values(self) -> None:
        metrics = ResponseMetrics.from_response(
            response="Code:\n```\nx = 1\n```",
            latency_seconds=1.5,
            tokens=20,
        )
        d = metrics.to_dict()
        assert d["latency_seconds"] == 1.5
        assert d["tokens"] == 20
        assert d["has_code"] == 1  # True → 1
        assert d["length_words"] == 6  # Code: ``` x = 1 ```


class TestScoreResponse:
    def test_score_response_convenience_function(self) -> None:
        metrics = score_response(
            response="This is a response",
            latency_seconds=1.0,
            tokens=10,
        )
        assert isinstance(metrics, ResponseMetrics)
        assert metrics.length_words == 4

    def test_score_response_with_custom_model(self) -> None:
        metrics = score_response(
            response="test",
            latency_seconds=1.0,
            tokens=100,
            model="gpt-4",
        )
        # Cost should be calculated differently for gpt-4
        assert metrics.cost_usd >= 0


class TestMetricsIntegration:
    def test_all_metrics_together(self) -> None:
        """Test a realistic response with multiple metrics."""
        response = """
        I think the answer might be:
        ```python
        def hello():
            print("world")
        ```
        This could work.
        """
        metrics = ResponseMetrics.from_response(
            response=response,
            latency_seconds=2.3,
            tokens=50,
        )

        # Verify all metrics are present and reasonable
        assert metrics.length_words > 0
        assert metrics.has_code is True
        assert metrics.has_hedging is True  # "I think", "might", "could"
        assert metrics.latency_seconds == 2.3
        assert metrics.tokens == 50
        assert metrics.cost_usd >= 0

    def test_metrics_frozen(self) -> None:
        """Verify ResponseMetrics is immutable."""
        metrics = ResponseMetrics.from_response(
            response="test",
            latency_seconds=1.0,
            tokens=10,
        )
        with pytest.raises(AttributeError):
            metrics.length_words = 999
