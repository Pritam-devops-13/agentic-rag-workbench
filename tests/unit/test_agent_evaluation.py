"""Evaluating an agent version: the pure comparison, the job's parameters, and the job that runs it."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from job_fakes import FakeRepository

import ai_engineer_lab.jobs.handlers.agent_eval as handler
from ai_engineer_lab.agents import evaluation as ev
from ai_engineer_lab.agents.catalog import AgentDefinition
from ai_engineer_lab.agents.spec import parse_spec
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import PermanentError
from ai_engineer_lab.jobs.specs import InvalidParams, creatable_specs
from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.unit


def verdict(score: float):
    return SimpleNamespace(score=score, label="pass" if score >= 0.6 else "fail", rationale="because")


def state(answer="an answer", tokens=100, trace=("a", "b")):
    return {"final_answer": answer, "total_tokens": tokens, "trace": list(trace)}


def row(score=0.8, **fields):
    base = {"question": "q", "version": 1, "answer": "a", "tokens": 100, "steps": 2, "failed": False, "error": "",
            "score": score, "label": "pass", "rationale": ""}
    return {**base, **fields}


# ── one answer ───────────────────────────────────────────────────────────────


def test_an_answer_is_graded_and_counted() -> None:
    result = ev.run_one("q?", 2, lambda q, v: state(tokens=250), lambda q, a: verdict(0.75))

    assert (result["answer"], result["tokens"], result["steps"], result["score"], result["failed"]) == ("an answer", 250, 2, 0.75, False)


def test_a_run_that_raises_is_a_failure_scored_zero_not_an_exception() -> None:
    def boom(q, v):
        raise RuntimeError("model gateway down")

    result = ev.run_one("q?", 2, boom, lambda q, a: verdict(1.0))

    assert result["failed"] and result["score"] == 0.0 and "RuntimeError" in result["error"]


def test_no_answer_is_a_failure() -> None:
    result = ev.run_one("q?", 2, lambda q, v: state(answer="  "), lambda q, a: verdict(1.0))

    assert result["failed"] and result["score"] == 0.0


def test_an_unavailable_model_ends_the_attempt_instead_of_scoring_the_agent() -> None:
    def down(q, v):
        raise ConnectionError("gateway")

    with pytest.raises(ConnectionError):
        ev.run_one("q?", 2, down, lambda q, a: verdict(1.0))
    with pytest.raises(TimeoutError):
        ev.run_one("q?", 2, lambda q, v: state(), lambda q, a: (_ for _ in ()).throw(TimeoutError()))


def test_a_judge_that_fails_leaves_the_answer_unscored_and_is_not_a_failure_of_the_agent() -> None:
    def judge(q, a):
        raise ValueError("the judge's reply could not be read")

    result = ev.run_one("q?", 2, lambda q, v: state(), judge)

    assert result["score"] is None and not result["failed"] and result["error"].startswith("judge")


# ── comparing ────────────────────────────────────────────────────────────────


def test_metrics_leave_out_unscored_answers_from_the_mean() -> None:
    m = ev.metrics([row(0.9), row(None), row(0.0, failed=True, tokens=300)])

    assert (m["n"], m["scored"], m["failures"], m["mean_score"]) == (3, 2, 1, 0.45)
    assert m["mean_tokens"] == 167 and m["pass_rate"] == 0.5


def test_pairs_count_wins_losses_and_ties_with_a_margin_and_skip_unscored() -> None:
    mine = [row(0.9), row(0.5), row(0.80), row(None), row(0.7)]
    theirs = [row(0.6), row(0.9), row(0.78), row(0.9), row(None)]

    assert ev.compare(mine, theirs) == {"wins": 1, "losses": 1, "ties": 1}


def test_a_lower_score_and_more_failures_warn_but_nothing_blocks() -> None:
    mine, theirs = ev.metrics([row(0.4)] * 6 + [row(0.0, failed=True)]), ev.metrics([row(0.8)] * 7)

    found = ev.warnings_for(mine, theirs, planned=7, delta=-0.343)

    assert any("lower than the live version" in w for w in found)
    assert any("failed on 1" in w for w in found)


def test_a_small_sample_a_missing_baseline_and_an_early_stop_are_said() -> None:
    mine = ev.metrics([row(0.9)] * 3)

    assert any("too few" in w for w in ev.warnings_for(mine, None, planned=3, delta=None))
    assert any("no other live version" in w for w in ev.warnings_for(mine, None, planned=3, delta=None))
    assert any("Stopped early" in w for w in ev.warnings_for(mine, None, planned=9, delta=None))


def test_a_better_version_has_no_warnings_beyond_sample_size() -> None:
    mine, theirs = ev.metrics([row(0.9)] * 8), ev.metrics([row(0.7)] * 8)

    assert ev.warnings_for(mine, theirs, planned=8, delta=0.2) == []


# ── the tag ──────────────────────────────────────────────────────────────────


def summary(**changes):
    prov = {f"prompt.{n}": "v1" for n in ("agent_router", "agent_answer", "agent_answer_plain", "agent_answer_tool", "agent_step", "agent_supervisor_select")}
    base = ev.build_summary(
        agent="billing", version=3, baseline_version=2, candidate_rows=[row(0.9)] * 6, baseline_rows=[row(0.7)] * 6,
        planned=6, provenance={**prov, "eval.model": "qwen"}, run_id="run-9", job_id="job-9",
    )
    return {**base, **changes}


def test_the_summary_fits_a_tag_and_round_trips() -> None:
    tag = ev.to_tag(summary(warnings=["x" * 300] * 3))

    assert len(tag) <= 2500
    shown = ev.view_from_tag(tag, version=3, live_version=2, current_stage={"agent_step": "v1"})
    assert shown is not None and shown.candidate.mean_score == 0.9 and shown.run_id == "run-9"


def test_a_score_is_out_of_date_when_the_live_version_or_a_stage_prompt_moved() -> None:
    tag = ev.to_tag(summary())
    stage = {n: "v1" for n in ("agent_router", "agent_answer", "agent_answer_plain", "agent_answer_tool", "agent_step", "agent_supervisor_select")}

    assert ev.view_from_tag(tag, version=3, live_version=2, current_stage=stage).out_of_date == []
    moved = ev.view_from_tag(tag, version=3, live_version=4, current_stage={**stage, "agent_step": "v2"}).out_of_date
    assert len(moved) == 2 and "Version 4 is live now" in moved[0] and "agent_step was v1" in moved[1]


def test_without_stage_versions_to_compare_only_the_live_version_is_checked() -> None:
    assert ev.view_from_tag(ev.to_tag(summary()), version=3, live_version=2, current_stage=None).out_of_date == []


@pytest.mark.parametrize("raw", [None, "", "not json", "{}", json.dumps({"v": 99}), json.dumps({"v": 1, "version": 7})])
def test_a_missing_foreign_or_unreadable_tag_is_no_evaluation(raw) -> None:
    assert ev.view_from_tag(raw, version=3, live_version=2, current_stage=None) is None


def test_to_tag_never_emits_invalid_json_and_preserves_config() -> None:
    long_stage = {f"agent_prompt_{i}": f"v{i}" for i in range(60)}
    data = summary(
        warnings=["w" * 500] * 10,
        stage=long_stage,
        config={"model": "m", "spec": "s", "tools": {"calc": "t1"}, "code": "abc"},
    )
    encoded = ev.to_tag(data)
    parsed = json.loads(encoded)
    assert len(encoded) <= ev._MAX_TAG_CHARS
    assert parsed["config"]["tools"] == {"calc": "t1"}
    if parsed["stage"] is None:
        view = ev.view_from_tag(encoded, version=3, live_version=2, current_stage={"agent_step": "v1"})
        assert view is not None and view.out_of_date == []


def test_compare_rejects_misaligned_questions() -> None:
    with pytest.raises(ValueError, match="misaligned"):
        ev.compare([row(0.9, question="q1")], [row(0.7, question="q2")])


def test_to_tag_raises_if_summary_cannot_fit_without_truncating_json() -> None:
    oversized = summary(config={"model": "m" * 3000, "spec": "s", "tools": {}, "code": "c"})
    with pytest.raises(ValueError, match="exceeds"):
        ev.to_tag(oversized)


# ── the job's parameters ─────────────────────────────────────────────────────


def spec():
    return creatable_specs(Settings(_env_file=None))["eval.agent"]


def test_questions_are_trimmed_deduplicated_and_empty_ones_dropped() -> None:
    params = spec().validate({"agent": "billing", "version": 3, "questions": [" a ", "a", "", "b"]})

    assert params["questions"] == ["a", "b"] and params["title"] == "Evaluate billing v3"


@pytest.mark.parametrize(
    "params",
    [
        {"agent": "Billing!", "version": 1, "questions": ["a"]},
        {"agent": "billing", "version": 0, "questions": ["a"]},
        {"agent": "billing", "version": True, "questions": ["a"]},
        {"agent": "billing", "version": 1, "questions": []},
        {"agent": "billing", "version": 1, "questions": ["  "]},
        {"agent": "billing", "version": 1, "questions": [1]},
        {"agent": "billing", "version": 1, "questions": ["x" * (ev.MAX_QUESTION_CHARS + 1)]},
        {"agent": "billing", "version": 1, "questions": [str(i) for i in range(ev.MAX_CASES + 1)]},
        {"agent": "billing", "version": 1, "questions": ["a"], "extra": 1},
    ],
)
def test_unacceptable_parameters_are_refused(params) -> None:
    with pytest.raises(InvalidParams):
        spec().validate(params)


def test_only_one_evaluation_of_an_agent_runs_at_a_time() -> None:
    repo = FakeRepository()
    repo.add(job_type="eval.agent", lane="eval.judge", state=JobState.RUNNING, tenant_id="org_a",
             payload={"agent": "billing", "version": 2, "questions": ["a"]})

    clash = spec().conflict(repo, "org_a", {"agent": "billing", "version": 3, "questions": ["b"]})
    other = spec().conflict(repo, "org_a", {"agent": "support", "version": 1, "questions": ["b"]})

    assert clash and "already running" in clash and other is None


# ── the job ──────────────────────────────────────────────────────────────────


class World:
    def __init__(self) -> None:
        self.versions = [1, 2, 3]
        self.live = 1
        self.kind = "agent_definition"
        self.answers: list[tuple[str, int]] = []
        self.scores: dict[int, float] = {1: 0.7, 3: 0.9}
        self.fail_after: int | None = None
        self.tags: list[tuple] = []
        self.runs: list[dict] = []
        self.tokens = 100
        self.unreadable: set[int] = set()  # versions the catalog cannot give back


@pytest.fixture
def world(monkeypatch) -> World:
    w = World()

    class Writer:
        def __init__(self, settings): ...
        def prompt_kind(self, tenant, name): return w.kind
        def version_numbers(self, tenant, name): return list(w.versions)
        def alias(self, tenant, name, alias): return w.live
        def set_version_tag(self, tenant, name, version, key, value): w.tags.append((tenant, name, version, key, json.loads(value)))

    def invoke(question, *, tenant_id, requested_agent, agent_version):
        if w.fail_after is not None and len(w.answers) >= w.fail_after:
            raise ConnectionError("gateway went away")
        w.answers.append((question, agent_version))
        return {"final_answer": f"{question} by v{agent_version}", "total_tokens": w.tokens, "trace": ["x", "y"]}, 0.1

    @contextmanager
    def org_experiment(settings, tenant, name):
        yield (f"ws-{tenant}" if tenant else None), f"exp-{name}"

    @contextmanager
    def span(**kwargs):
        yield SimpleNamespace(set_inputs=lambda x: None, set_outputs=lambda x: None)

    def log_run(**kwargs):
        w.runs.append(kwargs)
        return "run-1"

    class Catalog:
        def get_version(self, name, number, tenant_id=None):
            if number in w.unreadable:
                raise KeyError(f"{name}:{number}")
            spec = parse_spec(name, json.dumps({"description": "Handles billing.", "tools": ["calculator"]}))
            return AgentDefinition(name, number, f"Version {number}.", spec)

    monkeypatch.setattr(handler, "get_catalog", lambda: Catalog())
    monkeypatch.setattr(handler, "MlflowAgentWriter", Writer)
    monkeypatch.setattr(handler, "invoke_supervisor", invoke)
    monkeypatch.setattr(handler, "judge_response", lambda q, a: verdict(w.scores[int(a.rsplit("v", 1)[1])]))
    monkeypatch.setattr(handler, "org_experiment", org_experiment)
    monkeypatch.setattr(handler, "_log_run", log_run)
    monkeypatch.setattr(handler, "evaluation_provenance", lambda tenant, **kw: {"prompt.agent_step": "v2", "eval.model": "m"})
    monkeypatch.setattr(handler, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(handler, "mlflow", SimpleNamespace(start_span=span, update_current_trace=lambda **kw: None))
    return w


def start(repo, *, version=3, questions=("a", "b", "c", "d", "e"), attempt=1, job=None, tenant="org_a"):
    params = {"agent": "billing", "version": version, "questions": list(questions)}
    if job is None:
        job = repo.add(job_type="eval.agent", lane="eval.judge", state=JobState.RUNNING, tenant_id=tenant, attempt=attempt, payload=params)
    else:
        job = repo._replace(job, attempt=attempt, state=JobState.RUNNING)
    return job, JobContext(job, repo, min_progress_interval=0)


def test_a_staged_version_is_run_against_the_live_one_on_every_question(world) -> None:
    repo = FakeRepository()
    _, ctx = start(repo)

    result = handler.evaluate_agent(ctx)

    assert sorted(world.answers) == sorted([(q, v) for q in "abcde" for v in (1, 3)])
    assert result["baseline_version"] == 1 and result["delta"] == 0.2 and result["wins"] == 5
    assert result["candidate"]["mean_score"] == 0.9 and result["baseline"]["mean_score"] == 0.7
    assert result["run_id"] == "run-1"


def test_the_summary_is_written_on_the_evaluated_version_as_its_tag(world) -> None:
    _, ctx = start(FakeRepository())

    handler.evaluate_agent(ctx)

    (tenant, name, version, key, value), = world.tags
    assert (tenant, name, version, key) == ("org_a", "billing", 3, "eval.summary")
    assert value["candidate"]["mean_score"] == 0.9 and value["run_id"] == "run-1"
    assert value["experiment_id"] == "exp-experiment-eval-agents", "enough to link to the run in MLflow"


def test_the_summary_records_what_the_version_ran_under(world) -> None:
    _, ctx = start(FakeRepository())

    handler.evaluate_agent(ctx)

    config = world.tags[0][4]["config"]
    assert set(config) == {"model", "spec", "tools", "code"}
    assert config["model"] == Settings(_env_file=None).llm_model and list(config["tools"]) == ["calculator"]


def test_a_version_the_catalog_cannot_give_back_is_evaluated_with_no_recorded_configuration(world) -> None:
    world.unreadable = {3}
    _, ctx = start(FakeRepository())

    handler.evaluate_agent(ctx)

    assert world.tags[0][4]["config"] is None


def test_the_configuration_is_taken_before_the_first_answer_and_kept_across_a_retry(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)
    world.fail_after = 2
    with pytest.raises(ConnectionError):
        handler.evaluate_agent(ctx)
    world.fail_after = None
    world.unreadable = {3}  # by the retry the version cannot be read, yet the first attempt's record stands

    handler.evaluate_agent(start(repo, job=job, attempt=2)[1])

    assert world.tags[0][4]["config"] is not None


def test_the_live_version_evaluated_alone_has_no_baseline(world) -> None:
    _, ctx = start(FakeRepository(), version=1)

    result = handler.evaluate_agent(ctx)

    assert {v for _, v in world.answers} == {1} and result["baseline_version"] is None and result["delta"] is None


def test_an_unknown_version_or_agent_fails_for_good_with_a_message(world) -> None:
    with pytest.raises(PermanentError, match="no version 9"):
        handler.evaluate_agent(start(FakeRepository(), version=9)[1])
    world.kind = ""
    with pytest.raises(PermanentError, match="no agent of that name"):
        handler.evaluate_agent(start(FakeRepository())[1])


def test_a_retry_continues_after_the_last_finished_question_without_asking_twice(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)
    world.fail_after = 6  # three questions done (two answers each), the fourth fails in the middle
    with pytest.raises(ConnectionError):
        handler.evaluate_agent(ctx)
    done = len(world.answers)
    world.fail_after = None
    world.live = 2  # a promotion between attempts must not change what this evaluation compares with

    _, retry = start(repo, attempt=2, job=job)
    result = handler.evaluate_agent(retry)

    asked = world.answers
    assert len(asked) == 10 + (done % 2 == 1)  # every (question, version) once; a half-finished question is redone
    assert result["baseline_version"] == 1 and result["candidate"]["n"] == 5


def test_a_run_that_fails_on_one_question_is_recorded_not_fatal(world, monkeypatch) -> None:
    calls = {"n": 0}
    original = handler.invoke_supervisor

    def sometimes(question, **kw):
        calls["n"] += 1
        if question == "c" and kw["agent_version"] == 3:
            raise RuntimeError("tool crashed")
        return original(question, **kw)

    monkeypatch.setattr(handler, "invoke_supervisor", sometimes)
    _, ctx = start(FakeRepository())

    result = handler.evaluate_agent(ctx)

    assert result["candidate"]["failures"] == 1 and result["baseline"]["failures"] == 0
    assert any("failed on 1" in w for w in result["warnings"])


def test_the_token_limit_stops_new_questions_and_says_so(world, monkeypatch) -> None:
    monkeypatch.setattr(handler, "TOKEN_CAP", 450)
    _, ctx = start(FakeRepository())

    result = handler.evaluate_agent(ctx)

    assert result["candidate"]["n"] == 3  # 200 tokens a question for both versions: stops before the third starts
    assert any("Stopped early" in w for w in result["warnings"])


def test_progress_counts_up_through_named_stages(world) -> None:
    repo = FakeRepository()
    _, ctx = start(repo)

    handler.evaluate_agent(ctx)

    stages = [c["stage"] for c in repo.progress_calls]
    assert stages[0] == "preparing" and stages[-1] == "recording" and "evaluating" in stages
