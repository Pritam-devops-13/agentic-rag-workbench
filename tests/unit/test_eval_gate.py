from __future__ import annotations

import pytest
from scripts.eval_gate import load_dataset, run_gate


class FakeResult:
    def __init__(self, metrics: dict) -> None:
        self.metrics = metrics


class TestRunGate:
    def test_passes_with_good_metrics(self, monkeypatch) -> None:
        import scripts.eval_gate as module

        monkeypatch.setattr(
            module,
            "evaluate_dataset",
            lambda data, experiment_name: FakeResult(
                {"factuality/mean": 0.5, "relevance/mean": 0.5, "no_hedging/mean": 0.9}
            ),
        )

        run_gate()  # must not raise

    def test_fails_when_factuality_drops(self, monkeypatch) -> None:
        import scripts.eval_gate as module

        monkeypatch.setattr(
            module,
            "evaluate_dataset",
            lambda data, experiment_name: FakeResult(
                {"factuality/mean": 0.1, "relevance/mean": 0.5, "no_hedging/mean": 0.9}
            ),
        )

        with pytest.raises(AssertionError, match="factuality/mean"):
            run_gate()

    def test_fails_when_hedging_increases(self, monkeypatch) -> None:
        import scripts.eval_gate as module

        monkeypatch.setattr(
            module,
            "evaluate_dataset",
            lambda data, experiment_name: FakeResult(
                {"factuality/mean": 0.5, "relevance/mean": 0.5, "no_hedging/mean": 0.2}
            ),
        )

        with pytest.raises(AssertionError, match="no_hedging/mean"):
            run_gate()

    def test_reports_all_failing_metrics_at_once(self, monkeypatch) -> None:
        import scripts.eval_gate as module

        monkeypatch.setattr(
            module,
            "evaluate_dataset",
            lambda data, experiment_name: FakeResult(
                {"factuality/mean": 0.0, "relevance/mean": 0.0, "no_hedging/mean": 0.0}
            ),
        )

        with pytest.raises(AssertionError) as exc_info:
            run_gate()

        message = str(exc_info.value)
        assert "factuality/mean" in message
        assert "relevance/mean" in message
        assert "no_hedging/mean" in message

    def test_missing_metric_key_counts_as_zero(self, monkeypatch) -> None:
        import scripts.eval_gate as module

        monkeypatch.setattr(
            module, "evaluate_dataset", lambda data, experiment_name: FakeResult({})
        )

        with pytest.raises(AssertionError):
            run_gate()


class TestLoadDataset:
    def test_loads_the_real_fixture(self) -> None:
        data = load_dataset()

        assert len(data) >= 5
        for row in data:
            assert "inputs" in row
            assert "outputs" in row
            assert "expectations" in row
            assert "question" in row["inputs"]
            assert "expected_response" in row["expectations"]
