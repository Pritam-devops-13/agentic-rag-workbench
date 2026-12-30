from __future__ import annotations

from types import SimpleNamespace

import pytest
from ai_engineer_lab.evaluation.judge import (
    DEFAULT_TARGET_TONE,
    JudgeVerdict,
    _build_tone_prompt,
    _extract_trace_field,
    _parse_judge_output,
    detect_drift,
    iter_judge_batch,
    judge_samples,
    log_judge_summary,
    run_judge_batch,
    sample_production_traces,
)


class TestParseJudgeOutput:
    def test_well_formed_pass(self) -> None:
        verdict = _parse_judge_output("SCORE: 4\nRATIONALE: Correct and complete.")
        assert verdict == JudgeVerdict(score=0.8, label="pass", rationale="Correct and complete.")

    def test_well_formed_fail(self) -> None:
        verdict = _parse_judge_output("SCORE: 2\nRATIONALE: Missed the point.")
        assert verdict.score == 0.4
        assert verdict.label == "fail"

    def test_boundary_score_is_pass(self) -> None:
        verdict = _parse_judge_output("SCORE: 3\nRATIONALE: Partially correct.")
        assert verdict.label == "pass"

    def test_score_clamped_to_max(self) -> None:
        verdict = _parse_judge_output("SCORE: 7\nRATIONALE: Great.")
        assert verdict.score == 1.0
        assert verdict.label == "pass"

    def test_missing_rationale_falls_back(self) -> None:
        verdict = _parse_judge_output("SCORE: 5")
        assert verdict.rationale == "(no rationale given)"

    def test_unparseable_output_never_raises(self) -> None:
        verdict = _parse_judge_output("I refuse to grade this.")
        assert verdict.score == 0.5
        assert verdict.label == "fail"
        assert "could not parse" in verdict.rationale


class TestDetectDrift:
    def test_no_data_is_not_drifted(self) -> None:
        report = detect_drift([], [0.8])
        assert report.drifted is False
        assert "not enough data" in report.explanation

    def test_stable_scores_not_drifted(self) -> None:
        report = detect_drift([0.8, 0.82], [0.8, 0.79])
        assert report.drifted is False

    def test_score_drop_is_drifted(self) -> None:
        report = detect_drift([0.4, 0.5], [0.9, 0.85])
        assert report.drifted is True
        assert "dropped" in report.explanation

    def test_score_rise_is_drifted(self) -> None:
        report = detect_drift([0.9, 0.95], [0.5, 0.4])
        assert report.drifted is True
        assert "rose" in report.explanation

    def test_custom_threshold(self) -> None:
        report = detect_drift([0.7], [0.8], threshold=0.5)
        assert report.drifted is False


class TestExtractTraceField:
    def test_none_becomes_empty(self) -> None:
        assert _extract_trace_field(None) == ""

    def test_plain_string_passthrough(self) -> None:
        assert _extract_trace_field("plain text") == "plain text"

    def test_json_string_prefers_key(self) -> None:
        assert (
            _extract_trace_field('{"question": "What is MLflow?"}', prefer_key="question")
            == "What is MLflow?"
        )

    def test_json_string_without_key_joins_values(self) -> None:
        result = _extract_trace_field('{"a": "hello", "b": "world"}')
        assert "hello" in result and "world" in result

    def test_dict_input(self) -> None:
        assert (
            _extract_trace_field({"response": "answer text"}, prefer_key="response")
            == "answer text"
        )

    def test_non_string_coerced(self) -> None:
        assert _extract_trace_field(42) == "42"


class FakeTraceInfo:
    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id


class FakeTraceData:
    def __init__(self, request, response) -> None:
        self.request = request
        self.response = response


class FakeTrace:
    def __init__(self, trace_id: str, request, response) -> None:
        self.info = FakeTraceInfo(trace_id)
        self.data = FakeTraceData(request, response)


class TestSampleProductionTraces:
    def test_extracts_fields_from_traces(self, monkeypatch) -> None:
        import ai_engineer_lab.evaluation.judge as module

        fake_traces = [
            FakeTrace(
                "tr-1", '{"question": "What is MLflow?"}', '{"response": "A tracking platform"}'
            ),
            FakeTrace("tr-2", "plain question text", "plain response text"),
        ]
        captured = {}

        class FakeExperiment:
            experiment_id = "exp-123"

        def fake_get_experiment_by_name(name):
            captured["experiment_name"] = name
            return FakeExperiment()

        def fake_search_traces(**kwargs):
            captured.update(kwargs)
            return fake_traces

        monkeypatch.setattr(module.mlflow, "get_experiment_by_name", fake_get_experiment_by_name)
        monkeypatch.setattr(module.mlflow, "search_traces", fake_search_traces)

        samples = sample_production_traces("my-experiment", max_results=10)

        assert captured["experiment_name"] == "my-experiment"
        assert captured["experiment_ids"] == ["exp-123"]
        assert captured["max_results"] == 10
        assert captured["return_type"] == "list"

        assert samples[0] == {
            "sample_id": "tr-1",
            "question": "What is MLflow?",
            "response": "A tracking platform",
        }
        assert samples[1] == {
            "sample_id": "tr-2",
            "question": "plain question text",
            "response": "plain response text",
        }

    def test_raises_for_unknown_experiment(self, monkeypatch) -> None:
        import ai_engineer_lab.evaluation.judge as module

        monkeypatch.setattr(module.mlflow, "get_experiment_by_name", lambda name: None)

        with pytest.raises(ValueError):
            sample_production_traces("does-not-exist")


class _NullMlflowRun:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _patch_judge_batch_deps(monkeypatch, samples, verdicts_by_question, logged_metrics=None):
    import ai_engineer_lab.evaluation.judge as module

    monkeypatch.setattr(
        module, "sample_production_traces", lambda experiment_name=None, max_results=500, **kwargs: samples
    )
    monkeypatch.setattr(
        module,
        "judge_response",
        lambda question, response, reference=None: verdicts_by_question[question],
    )
    monkeypatch.setattr(module, "setup_experiment", lambda name: None)
    monkeypatch.setattr(module.mlflow, "start_run", lambda **kwargs: _NullMlflowRun())
    if logged_metrics is not None:
        monkeypatch.setattr(module.mlflow, "log_metrics", logged_metrics.update)
    else:
        monkeypatch.setattr(module.mlflow, "log_metrics", lambda metrics: None)


class TestIterJudgeBatch:
    def test_yields_before_aggregate_logging_runs(self, monkeypatch) -> None:
        samples = [
            {"sample_id": "tr-1", "question": "Q1", "response": "A1"},
            {"sample_id": "tr-2", "question": "Q2", "response": "A2"},
        ]
        verdicts_by_question = {
            "Q1": JudgeVerdict(score=0.8, label="pass", rationale="good"),
            "Q2": JudgeVerdict(score=0.2, label="fail", rationale="bad"),
        }
        logged_metrics: dict = {}
        _patch_judge_batch_deps(monkeypatch, samples, verdicts_by_question, logged_metrics)

        gen = iter_judge_batch("exp", "run-1")

        first = next(gen)
        assert first.rationale == "good"
        assert logged_metrics == {}  # aggregate logging hasn't run yet — only one sample consumed

        remaining = list(gen)
        assert len(remaining) == 1
        assert logged_metrics["sample_count"] == 2.0
        assert logged_metrics["mean_score"] == 0.5

    def test_records_judgment_to_store_per_sample(self, monkeypatch) -> None:
        samples = [{"sample_id": "tr-1", "question": "Q1", "response": "A1"}]
        verdicts_by_question = {"Q1": JudgeVerdict(score=0.9, label="pass", rationale="ok")}
        _patch_judge_batch_deps(monkeypatch, samples, verdicts_by_question)

        recorded = []

        class FakeStore:
            def record_judgment(self, sample_id, run_id, score, rationale):
                recorded.append((sample_id, run_id, score, rationale))

        list(iter_judge_batch("exp", "run-1", store=FakeStore()))

        assert recorded == [("tr-1", "run-1", 0.9, "ok")]

    def test_no_samples_skips_aggregate_logging(self, monkeypatch) -> None:
        logged_metrics: dict = {}
        _patch_judge_batch_deps(monkeypatch, [], {}, logged_metrics)

        assert list(iter_judge_batch("exp", "run-1")) == []
        assert logged_metrics == {}


class TestJudgeSamplesAndSummary:
    """The two halves of a batch, split so a caller can run the judging with no MLflow state."""

    def test_judge_samples_touches_the_model_and_the_store_only(self, monkeypatch) -> None:
        import ai_engineer_lab.evaluation.judge as module

        verdict = JudgeVerdict(score=0.9, label="pass", rationale="ok")
        monkeypatch.setattr(module, "judge_response", lambda q, r, reference=None: verdict)
        monkeypatch.setattr(
            module, "setup_experiment", lambda name: pytest.fail("MLflow must not be touched")
        )
        monkeypatch.setattr(
            module.mlflow, "start_run", lambda **kw: pytest.fail("MLflow must not be touched")
        )
        recorded = []

        class FakeStore:
            def record_judgment(self, sample_id, run_id, score, rationale):
                recorded.append((sample_id, run_id, score))

        samples = [{"sample_id": "tr-1", "question": "Q", "response": "A"}]

        assert list(judge_samples(samples, "run-1", FakeStore())) == [verdict]
        assert recorded == [("tr-1", "run-1", 0.9)]

    def test_the_summary_goes_to_the_given_experiment_without_set_experiment(
        self, monkeypatch
    ) -> None:
        import ai_engineer_lab.evaluation.judge as module

        started, logged = [], {}
        monkeypatch.setattr(
            module, "setup_experiment", lambda name: pytest.fail("set_experiment is process-wide")
        )
        monkeypatch.setattr(
            module.mlflow, "start_run", lambda **kw: started.append(kw) or _NullMlflowRun()
        )
        monkeypatch.setattr(module.mlflow, "log_metrics", logged.update)
        verdicts = [JudgeVerdict(1.0, "pass", ""), JudgeVerdict(0.0, "fail", "")]

        log_judge_summary(verdicts, "run-1", experiment_id="exp-org")

        assert started == [{"experiment_id": "exp-org", "run_name": "judge-run-1"}]
        assert logged == {"mean_score": 0.5, "pass_rate": 0.5, "sample_count": 2.0}

    def test_a_tagged_summary_updates_the_run_it_already_made_instead_of_adding_another(
        self, monkeypatch
    ) -> None:
        import ai_engineer_lab.evaluation.judge as module

        started, logged, searched = [], {}, []
        existing = SimpleNamespace(info=SimpleNamespace(run_id="run-already"))
        monkeypatch.setattr(
            module.mlflow,
            "search_runs",
            lambda **kw: searched.append(kw) or [existing],
        )
        monkeypatch.setattr(
            module.mlflow, "start_run", lambda **kw: started.append(kw) or _NullMlflowRun()
        )
        monkeypatch.setattr(module.mlflow, "log_metrics", logged.update)

        log_judge_summary(
            [JudgeVerdict(1.0, "pass", "")],
            "run-1",
            experiment_id="exp-org",
            dedupe_tag=("async_job_id", "job-1"),
        )

        assert searched[0]["filter_string"] == "tags.async_job_id = 'job-1'"
        assert searched[0]["experiment_ids"] == ["exp-org"]
        assert started == [{"run_id": "run-already"}], (
            "the existing run is reopened, none is created"
        )
        assert logged["sample_count"] == 1.0

    def test_a_tagged_summary_with_no_earlier_run_creates_one_carrying_the_tag(
        self, monkeypatch
    ) -> None:
        import ai_engineer_lab.evaluation.judge as module

        started = []
        monkeypatch.setattr(module.mlflow, "search_runs", lambda **kw: [])
        monkeypatch.setattr(
            module.mlflow, "start_run", lambda **kw: started.append(kw) or _NullMlflowRun()
        )
        monkeypatch.setattr(module.mlflow, "log_metrics", lambda values: None)

        log_judge_summary(
            [JudgeVerdict(1.0, "pass", "")],
            "run-1",
            experiment_id="exp-org",
            dedupe_tag=("async_job_id", "job-1"),
        )

        assert started == [
            {
                "experiment_id": "exp-org",
                "run_name": "judge-run-1",
                "tags": {"async_job_id": "job-1"},
            }
        ]

    def test_a_dedupe_tag_without_an_experiment_id_is_refused_and_searches_nothing(
        self, monkeypatch
    ) -> None:
        """Searching ``experiment_ids=[None]`` would look in the wrong place without saying so."""
        import ai_engineer_lab.evaluation.judge as module

        searched = []
        monkeypatch.setattr(module, "setup_experiment", lambda name: None)
        monkeypatch.setattr(module.mlflow, "search_runs", lambda **kw: searched.append(kw) or [])

        with pytest.raises(ValueError, match="experiment_id"):
            log_judge_summary(
                [JudgeVerdict(1.0, "pass", "")],
                "run-1",
                experiment_name="some-name",
                dedupe_tag=("async_job_id", "job-1"),
            )

        assert searched == []

    def test_an_empty_batch_records_nothing(self, monkeypatch) -> None:
        import ai_engineer_lab.evaluation.judge as module

        monkeypatch.setattr(
            module.mlflow, "start_run", lambda **kw: pytest.fail("nothing to record")
        )

        log_judge_summary([], "run-1", experiment_id="exp-org")

    def test_a_name_or_an_id_is_required(self) -> None:
        with pytest.raises(ValueError, match="experiment name or id"):
            log_judge_summary([JudgeVerdict(1.0, "pass", "")], "run-1")


class TestSampleByExperimentId:
    def test_reads_the_given_experiment_without_a_lookup_by_name(self, monkeypatch) -> None:
        import ai_engineer_lab.evaluation.judge as module

        seen = {}

        def search(**kwargs):
            seen.update(kwargs)
            return []

        monkeypatch.setattr(
            module.mlflow,
            "get_experiment_by_name",
            lambda name: pytest.fail("a name lookup is global to the workspace"),
        )
        monkeypatch.setattr(module.mlflow, "search_traces", search)

        assert sample_production_traces(max_results=5, experiment_id="exp-org") == []
        assert seen["experiment_ids"] == ["exp-org"] and seen["max_results"] == 5

    def test_the_search_runs_inside_the_organizations_workspace(self, monkeypatch) -> None:
        # search_traces fetches trace data on threads of its own, which only see a
        # process-wide workspace.
        import contextlib

        import ai_engineer_lab.evaluation.judge as module

        log: list[str] = []

        @contextlib.contextmanager
        def scoped(workspace):
            log.append(f"set {workspace}")
            yield
            log.append("restored")

        monkeypatch.setattr(module, "process_wide_workspace", scoped)
        monkeypatch.setattr(
            module.mlflow, "search_traces", lambda **kw: log.append("search") or []
        )

        sample_production_traces(experiment_id="exp-org", workspace="org-ws")

        assert log == ["set org-ws", "search", "restored"]

    def test_a_name_or_an_id_is_required(self) -> None:
        with pytest.raises(ValueError, match="experiment name or id"):
            sample_production_traces()


class TestRunJudgeBatch:
    def test_returns_the_full_list(self, monkeypatch) -> None:
        samples = [{"sample_id": "tr-1", "question": "Q1", "response": "A1"}]
        verdict = JudgeVerdict(score=1.0, label="pass", rationale="great")
        _patch_judge_batch_deps(monkeypatch, samples, {"Q1": verdict})

        assert run_judge_batch("exp", "run-1") == [verdict]


class TestBuildTonePrompt:
    def test_includes_target_tone_and_response(self) -> None:
        prompt = _build_tone_prompt("Sure thing, happy to help!", target_tone="warm and casual")

        assert "warm and casual" in prompt
        assert "Sure thing, happy to help!" in prompt
        assert "SCORE:" in prompt
        assert "RATIONALE:" in prompt

    def test_defaults_to_professional_tone(self) -> None:
        prompt = _build_tone_prompt("Here is your answer.")

        assert DEFAULT_TARGET_TONE in prompt


@pytest.mark.integration
@pytest.mark.llm
class TestJudgeResponseIntegration:
    """Drives the real local Ollama model as judge."""

    def test_judge_response_returns_verdict(self) -> None:
        from ai_engineer_lab.evaluation.judge import judge_response

        verdict = judge_response(
            question="What is MLflow?",
            response="MLflow is an open-source platform for managing the ML lifecycle.",
            reference="MLflow is an open-source platform for the ML lifecycle.",
        )

        assert 0.0 <= verdict.score <= 1.0
        assert verdict.label in {"pass", "fail"}


@pytest.mark.integration
@pytest.mark.llm
class TestJudgeToneIntegration:
    """Drives the real local Ollama model as a tone judge."""

    def test_judge_tone_returns_verdict(self) -> None:
        from ai_engineer_lab.evaluation.judge import judge_tone

        verdict = judge_tone("Sure, I'd be happy to help you with that! Here's the answer.")

        assert 0.0 <= verdict.score <= 1.0
        assert verdict.label in {"pass", "fail"}
