"""The judge records which agent and stage prompt versions the answers it judged were made with."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from ai_engineer_lab.evaluation import judge
from ai_engineer_lab.evaluation.judge import (
    JudgeVerdict,
    iter_judge_batch,
    log_judge_summary,
    sample_production_traces,
)


def trace(trace_id, request, response, tags=None) -> SimpleNamespace:
    return SimpleNamespace(info=SimpleNamespace(trace_id=trace_id, tags=tags or {}), data=SimpleNamespace(request=request, response=response))


class FakeMlflow:
    def __init__(self, traces=()) -> None:
        self.traces = list(traces)
        self.metrics: list[dict] = []
        self.tags: list[dict] = []

    def search_traces(self, **kwargs):
        return self.traces

    @contextmanager
    def _run(self):
        yield

    def start_run(self, **kwargs):
        return self._run()

    def log_metrics(self, metrics):
        self.metrics.append(dict(metrics))

    def set_tags(self, tags):
        self.tags.append(dict(tags))


def verdicts(*scores) -> list[JudgeVerdict]:
    return [JudgeVerdict(score=s, label="pass" if s >= 0.6 else "fail", rationale="r") for s in scores]


def samples():
    return [
        {"sample_id": "a", "question": "q", "response": "r", "agent": "billing", "agent_version": "2", "prompt_versions": {"agent_step": "v1"}},
        {"sample_id": "b", "question": "q", "response": "r", "agent": "billing", "agent_version": "2", "prompt_versions": {"agent_step": "v2"}},
    ]


def test_a_sampled_trace_carries_its_agent_version_and_stage_prompt_versions(monkeypatch) -> None:
    tags = {"agent": "billing", "agent_version": "3", "prompt.agent_step": "v2", "application": "chat-agent"}
    monkeypatch.setattr(judge, "mlflow", FakeMlflow([trace("t1", '{"question": "hi"}', "hello", tags)]))

    [sample] = sample_production_traces(experiment_id="1")

    assert sample == {"sample_id": "t1", "question": "hi", "response": "hello", "agent": "billing", "agent_version": "3", "prompt_versions": {"agent_step": "v2"}}


def test_a_trace_from_before_versions_were_recorded_is_sampled_exactly_as_it_was(monkeypatch) -> None:
    monkeypatch.setattr(judge, "mlflow", FakeMlflow([trace("t1", '{"question": "hi"}', "hello"), trace("t2", "q", "r", {"application": "chat"})]))

    assert sample_production_traces(experiment_id="1") == [
        {"sample_id": "t1", "question": "hi", "response": "hello"},
        {"sample_id": "t2", "question": "q", "response": "r"},
    ]


def test_the_summary_scores_each_version_and_tags_the_run_with_the_stage_prompts_it_covers(monkeypatch) -> None:
    fake = FakeMlflow()
    monkeypatch.setattr(judge, "mlflow", fake)

    log_judge_summary(verdicts(0.5, 0.9), "run-1", experiment_id="7", samples=samples(), scores_by_sample={"a": 0.5, "b": 0.9})

    [first, breakdown] = fake.metrics
    assert first == {"mean_score": 0.7, "pass_rate": 0.5, "sample_count": 2.0}
    assert breakdown == {
        "mean_score.agent.billing.v2": 0.7,
        "sample_count.agent.billing.v2": 2.0,
        "mean_score.prompt.agent_step.v1": 0.5,
        "sample_count.prompt.agent_step.v1": 1.0,
        "mean_score.prompt.agent_step.v2": 0.9,
        "sample_count.prompt.agent_step.v2": 1.0,
    }
    assert fake.tags == [{"prompt.agent_step": "v1,v2"}]  # the batch spans a release


def test_a_summary_without_samples_is_recorded_exactly_as_before(monkeypatch) -> None:
    fake = FakeMlflow()
    monkeypatch.setattr(judge, "mlflow", fake)

    log_judge_summary(verdicts(0.5, 0.9), "run-1", experiment_id="7")

    assert fake.metrics == [{"mean_score": 0.7, "pass_rate": 0.5, "sample_count": 2.0}] and fake.tags == []


def test_samples_with_no_recorded_versions_add_nothing_to_the_summary(monkeypatch) -> None:
    fake = FakeMlflow()
    monkeypatch.setattr(judge, "mlflow", fake)

    log_judge_summary(verdicts(0.5), "run-1", experiment_id="7", samples=[{"sample_id": "a", "question": "q", "response": "r"}], scores_by_sample={"a": 0.5})

    assert len(fake.metrics) == 1 and fake.tags == []


def test_only_the_judged_samples_decide_which_versions_the_run_covers(monkeypatch) -> None:
    fake = FakeMlflow()
    monkeypatch.setattr(judge, "mlflow", fake)

    log_judge_summary(verdicts(0.5), "run-1", experiment_id="7", samples=samples(), scores_by_sample={"a": 0.5})  # b was not judged

    assert fake.tags == [{"prompt.agent_step": "v1"}]


def test_a_batch_that_spans_many_versions_cannot_fill_a_run_with_metrics(monkeypatch) -> None:
    fake = FakeMlflow()
    monkeypatch.setattr(judge, "mlflow", fake)
    many = [{"sample_id": f"s{n}", "agent": "billing", "agent_version": str(n)} for n in range(60)]

    log_judge_summary(verdicts(*[0.5] * 60), "run-1", experiment_id="7", samples=many, scores_by_sample={s["sample_id"]: 0.5 for s in many})

    assert len(fake.metrics[1]) == 2 * judge.MAX_VERSION_GROUPS


def test_the_command_line_batch_passes_its_samples_and_their_scores_to_the_summary(monkeypatch) -> None:
    batch = samples()
    seen: dict = {}
    monkeypatch.setattr(judge, "sample_production_traces", lambda *a, **k: batch)
    monkeypatch.setattr(judge, "judge_samples", lambda s, run_id, store=None: iter(verdicts(0.5, 0.9)))
    monkeypatch.setattr(judge, "log_judge_summary", lambda v, run_id, **kw: seen.update(kw))

    list(iter_judge_batch("experiment-chat", "run-1"))

    assert seen["samples"] == batch and seen["scores_by_sample"] == {"a": 0.5, "b": 0.9}
