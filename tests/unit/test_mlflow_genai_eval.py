from __future__ import annotations

import pytest

from ai_engineer_lab.evaluation.mlflow_genai_eval import (
    DEFAULT_SCORERS,
    _as_text,
    _expected_text,
    _question_text,
    build_rows_from_combo,
    score_factuality,
    score_no_hedging,
    score_relevance,
    score_response_words,
)


class TestAsText:
    def test_string_passthrough(self) -> None:
        assert _as_text("hello") == "hello"

    def test_none_becomes_empty(self) -> None:
        assert _as_text(None) == ""

    def test_dict_prefers_key(self) -> None:
        assert _as_text({"question": "What is MLflow?", "extra": "x"}, prefer_key="question") == "What is MLflow?"

    def test_dict_joins_values_without_key(self) -> None:
        result = _as_text({"a": "hello", "b": "world"})
        assert "hello" in result and "world" in result

    def test_non_string_coerced(self) -> None:
        assert _as_text(42) == "42"


class TestExtractors:
    def test_question_text_from_dict(self) -> None:
        assert _question_text({"question": "What is RAG?"}) == "What is RAG?"

    def test_question_text_from_string(self) -> None:
        assert _question_text("What is RAG?") == "What is RAG?"

    def test_expected_text_expected_response(self) -> None:
        assert _expected_text({"expected_response": "Answer A"}) == "Answer A"

    def test_expected_text_expected_answer(self) -> None:
        assert _expected_text({"expected_answer": "Answer B"}) == "Answer B"

    def test_expected_text_from_string(self) -> None:
        assert _expected_text("plain expected") == "plain expected"


class TestScoreFactuality:
    def test_identical_is_one(self) -> None:
        score = score_factuality("MLflow is a platform", {"expected_response": "MLflow is a platform"})
        assert score == 1.0

    def test_disjoint_is_zero(self) -> None:
        score = score_factuality("foo bar", {"expected_response": "hello world"})
        assert score == 0.0

    def test_partial_between(self) -> None:
        score = score_factuality("MLflow is great", {"expected_response": "MLflow is a platform"})
        assert 0.0 < score < 1.0


class TestScoreRelevance:
    def test_relevant_response(self) -> None:
        score = score_relevance({"question": "What is MLflow?"}, "MLflow is a tracking platform")
        assert score > 0.0

    def test_irrelevant_response(self) -> None:
        score = score_relevance({"question": "What is MLflow?"}, "The weather is sunny")
        assert score == 0.0


class TestScoreNoHedging:
    def test_confident_response_passes(self) -> None:
        assert score_no_hedging("The answer is MLflow.") is True

    def test_hedged_response_fails(self) -> None:
        assert score_no_hedging("I think it might be MLflow, maybe.") is False


class TestScoreResponseWords:
    def test_word_count(self) -> None:
        assert score_response_words("one two three") == 3

    def test_empty(self) -> None:
        assert score_response_words("") == 0


class TestBuildRowsFromCombo:
    def test_build_rows(self) -> None:
        # Minimal fake combo with records
        class FakeRecord:
            def __init__(self, q, a):
                self.question = q
                self.expected_answer = a

        class FakeCombo:
            records = [FakeRecord("What is X?", "X is a thing"), FakeRecord("What is Y?", "Y is another")]

        rows = build_rows_from_combo(FakeCombo())
        assert len(rows) == 2
        assert rows[0]["inputs"]["question"] == "What is X?"
        assert rows[0]["expectations"]["expected_response"] == "X is a thing"

    def test_rows_have_no_outputs(self) -> None:
        """Rows are meant to be paired with a predict_fn."""
        class FakeRecord:
            question = "Q?"
            expected_answer = "A"

        class FakeCombo:
            records = [FakeRecord()]

        rows = build_rows_from_combo(FakeCombo())
        assert "outputs" not in rows[0]


class TestDefaultScorers:
    def test_default_scorers_count(self) -> None:
        assert len(DEFAULT_SCORERS) == 4

    def test_scorers_have_names(self) -> None:
        names = {s.name for s in DEFAULT_SCORERS}
        assert "factuality" in names
        assert "relevance" in names
        assert "no_hedging" in names
        assert "response_words" in names


@pytest.mark.integration
class TestGenaiEvaluateIntegration:
    """Drives the real mlflow.genai.evaluate() over a tiny dataset."""

    @pytest.fixture(autouse=True)
    def _local_tracking_store(self, tmp_path):
        # Use a throwaway local store: the server named in .env may hold a soft-deleted experiment
        # of the same name, and this test must not write runs and traces into a real one.
        import mlflow

        previous = mlflow.get_tracking_uri()
        mlflow.set_tracking_uri(f"sqlite:///{tmp_path / 'mlflow.db'}")
        yield
        mlflow.set_tracking_uri(previous)

    def test_evaluate_runs_and_returns_metrics(self) -> None:
        from ai_engineer_lab.evaluation.mlflow_genai_eval import evaluate_dataset

        data = [
            {
                "inputs": {"question": "What is MLflow?"},
                "outputs": "MLflow is an open-source platform for managing the ML lifecycle",
                "expectations": {"expected_response": "MLflow is an open-source platform for the ML lifecycle"},
            },
            {
                "inputs": {"question": "What is RAG?"},
                "outputs": "I think RAG might be retrieval augmented generation maybe",
                "expectations": {"expected_response": "RAG is Retrieval Augmented Generation"},
            },
        ]

        result = evaluate_dataset(data, experiment_name="scorer-test")

        # Aggregated metrics are keyed like "<scorer>/mean"
        assert any("factuality" in k for k in result.metrics)
        assert any("relevance" in k for k in result.metrics)
        assert any("no_hedging" in k for k in result.metrics)
        assert any("response_words" in k for k in result.metrics)


class TestEvaluateDatasetExperiment:
    """By name for scripts; by id for the API, scoped to the organization's workspace."""

    @pytest.fixture
    def fake_mlflow(self, monkeypatch):
        import contextlib

        import ai_engineer_lab.evaluation.mlflow_genai_eval as module

        events: list[tuple] = []

        class _Run:
            def __enter__(self):
                events.append(("run-start",))
                return self

            def __exit__(self, *exc):
                events.append(("run-end",))
                return False

        @contextlib.contextmanager
        def fake_workspace(name):
            events.append(("workspace-set", name))
            try:
                yield name
            finally:
                events.append(("workspace-restored", name))

        fake_tracing = type(
            "_Tracing",
            (),
            {
                "set_destination": staticmethod(
                    lambda destination, context_local=False: events.append(
                        ("destination", destination.experiment_id, context_local)
                    )
                )
            },
        )()
        fake = type(
            "_Mlflow",
            (),
            {
                "set_experiment": staticmethod(lambda name: events.append(("set_experiment", name))),
                "start_run": staticmethod(
                    lambda **kwargs: events.append(("start_run", kwargs)) or _Run()
                ),
                "tracing": fake_tracing,
            },
        )()
        registry = type(
            "_Registry", (), {"reset": staticmethod(lambda: events.append(("destination-reset",)))}
        )()
        monkeypatch.setattr(module, "mlflow", fake)
        import ai_engineer_lab.evaluation.workspace_scope as scope

        monkeypatch.setattr(scope, "WorkspaceContext", fake_workspace)
        monkeypatch.setattr(module, "_MLFLOW_TRACE_USER_DESTINATION", registry)
        monkeypatch.setattr(
            module, "genai_evaluate", lambda **kwargs: events.append(("evaluate",)) or "result"
        )
        return events

    def test_by_name_selects_the_experiment_for_the_process(self, fake_mlflow) -> None:
        from ai_engineer_lab.evaluation.mlflow_genai_eval import evaluate_dataset

        assert evaluate_dataset([{}], experiment_name="genai-eval") == "result"

        assert fake_mlflow == [("set_experiment", "genai-eval"), ("evaluate",)]

    def test_by_id_the_workspace_and_destination_cover_the_whole_evaluation_then_are_undone(
        self, fake_mlflow
    ) -> None:
        from ai_engineer_lab.evaluation.mlflow_genai_eval import evaluate_dataset

        assert evaluate_dataset([{}], experiment_id="exp-org", workspace="org-ws") == "result"

        assert all(event[0] != "set_experiment" for event in fake_mlflow)
        assert fake_mlflow == [
            ("workspace-set", "org-ws"),
            # process-wide, because the harness scores on threads a context variable cannot reach
            ("destination", "exp-org", False),
            ("start_run", {"experiment_id": "exp-org"}),
            ("run-start",),
            ("evaluate",),
            ("run-end",),
            ("destination-reset",),
            ("workspace-restored", "org-ws"),
        ]

    def test_without_a_workspace_the_default_one_is_used(self, fake_mlflow) -> None:
        from ai_engineer_lab.evaluation.mlflow_genai_eval import evaluate_dataset

        evaluate_dataset([{}], experiment_id="exp-org")

        assert not any(event[0].startswith("workspace") for event in fake_mlflow)

    def test_the_destination_and_workspace_are_undone_when_the_evaluation_fails(
        self, fake_mlflow, monkeypatch
    ) -> None:
        import ai_engineer_lab.evaluation.mlflow_genai_eval as module

        def boom(**kwargs):
            raise RuntimeError("scorer failed")

        monkeypatch.setattr(module, "genai_evaluate", boom)

        with pytest.raises(RuntimeError):
            module.evaluate_dataset([{}], experiment_id="exp-org", workspace="org-ws")

        assert ("destination-reset",) in fake_mlflow
        assert fake_mlflow[-1] == ("workspace-restored", "org-ws")


class TestEvaluationProvenance:
    def test_the_evaluation_run_is_tagged_with_what_it_ran_under(self, monkeypatch) -> None:
        from types import SimpleNamespace

        from ai_engineer_lab.evaluation import mlflow_genai_eval as module

        tagged: list[tuple] = []
        monkeypatch.setattr(module.mlflow, "set_experiment", lambda name: None)
        monkeypatch.setattr(module, "genai_evaluate", lambda **kw: SimpleNamespace(run_id="run-9"))
        monkeypatch.setattr(module, "MlflowClient", lambda: SimpleNamespace(set_tag=lambda *a: tagged.append(a)))

        result = module.evaluate_dataset([], provenance={"prompt.agent_step": "v2", "eval.agent": "billing:v3"})

        assert result.run_id == "run-9"
        assert tagged == [("run-9", "prompt.agent_step", "v2"), ("run-9", "eval.agent", "billing:v3")]

    def test_nothing_is_tagged_without_provenance_or_without_a_run(self, monkeypatch) -> None:
        from types import SimpleNamespace

        from ai_engineer_lab.evaluation import mlflow_genai_eval as module

        def no_client():
            raise AssertionError("no tag to write, so no client is needed")

        monkeypatch.setattr(module, "MlflowClient", no_client)

        module._record_provenance(SimpleNamespace(run_id="run-9"), None)
        module._record_provenance(SimpleNamespace(run_id="run-9"), {})
        module._record_provenance(SimpleNamespace(run_id=None), {"a": "b"})
        module._record_provenance(object(), {"a": "b"})

    def test_a_failure_to_tag_is_reported_and_does_not_lose_the_evaluation(self, monkeypatch, caplog) -> None:
        from types import SimpleNamespace

        from ai_engineer_lab.evaluation import mlflow_genai_eval as module

        def broken():
            raise RuntimeError("tracking server gone")

        monkeypatch.setattr(module, "MlflowClient", broken)

        with caplog.at_level("WARNING"):
            module._record_provenance(SimpleNamespace(run_id="run-9"), {"a": "b"})

        assert "could not be tagged" in caplog.text
