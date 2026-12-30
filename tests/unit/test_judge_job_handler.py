"""The ``eval.judge`` job: what makes it resumable, and what it must never do twice.

The model, MLflow and the feedback store are replaced by small fakes that count what they are asked, so the
tests can say "this sample was judged exactly once, across a crash" rather than "it did not fail".
"""

from __future__ import annotations

import zlib
from contextlib import contextmanager

import ai_engineer_lab.evaluation.judge as judge_module
import pytest
from job_fakes import FakeRepository

import ai_engineer_lab.jobs.handlers.judge as handler
from ai_engineer_lab.authz.principal import DEV_TENANT_ID
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import ErrorClass, JobCancelled, LeaseLost, classify
from ai_engineer_lab.jobs.specs import InvalidParams, creatable_specs
from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.unit


def chats(n: int) -> list[dict]:
    return [
        {"sample_id": f"trace-{i}", "question": f"question {i}?", "response": f"answer {i}"}
        for i in range(n)
    ]


class FakeFeedbackStore:
    """The slice of FeedbackStore the job uses, keyed like the real one (tenant, sample, run)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[float, str]] = {}
        self.baselines: dict[str, list[float]] = {}
        self.latest_before: str | None = None

    def record_judgment(self, sample_id, run_id, score, rationale):
        self.rows[(sample_id, run_id)] = (score, rationale)

    def get_judged_scores(self, run_id):
        return {sid: score for (sid, rid), (score, _) in self.rows.items() if rid == run_id}

    def get_scores_for_run(self, run_id):
        return self.baselines.get(run_id) or list(self.get_judged_scores(run_id).values())

    def get_latest_run_id(self, before=None):
        return self.latest_before


class World:
    """Everything the handler touches outside itself."""

    def __init__(self) -> None:
        self.store = FakeFeedbackStore()
        self.window = chats(5)  # what MLflow would return if asked
        self.reads = 0
        self.judge_calls: list[str] = []
        self.fail_on_call: int | None = None
        self.scores = {}  # sample question -> score (0..1); default 0.8
        self.summaries: list[dict] = []
        self.orgs: list[tuple] = []
        self.tenants: list[str] = []


@pytest.fixture
def world(monkeypatch) -> World:
    w = World()

    def judge_response(question, response, reference=None):
        w.judge_calls.append(question)
        if w.fail_on_call is not None and len(w.judge_calls) == w.fail_on_call:
            raise ConnectionError("the model gateway went away")
        score = w.scores.get(question, 0.8)
        return judge_module.JudgeVerdict(
            score=score, label="pass" if score >= 0.6 else "fail", rationale=f"graded {question}"
        )

    def sample_production_traces(*, max_results, experiment_id, workspace):
        w.reads += 1
        return list(w.window)[:max_results]

    @contextmanager
    def org_experiment(settings, tenant, name):
        w.orgs.append((tenant, name))
        yield (f"ws-{tenant}" if tenant else None), f"exp-{name}"

    @contextmanager
    def feedback_store(*, tenant_id=""):
        w.tenants.append(tenant_id)
        yield w.store

    def log_summary(verdicts, run_id, **kwargs):
        w.summaries.append({"verdicts": list(verdicts), "run_id": run_id, **kwargs})

    monkeypatch.setattr(judge_module, "judge_response", judge_response)
    monkeypatch.setattr(handler, "sample_production_traces", sample_production_traces)
    monkeypatch.setattr(handler, "org_experiment", org_experiment)
    monkeypatch.setattr(handler, "postgres_feedback_store", feedback_store)
    monkeypatch.setattr(handler, "log_judge_summary", log_summary)
    monkeypatch.setattr(handler, "get_settings", lambda: Settings(_env_file=None))
    return w


def start(repo: FakeRepository, *, attempt=1, tenant="org_a", job=None, **payload):
    """A RUNNING judge job (new, or the same one on a later attempt) and its context."""
    params = {"run_id": "run-1", "max_results": 500, **payload}
    if job is None:
        job = repo.add(
            job_type="eval.judge",
            lane="eval.judge",
            state=JobState.RUNNING,
            tenant_id=tenant,
            attempt=attempt,
            payload=params,
        )
    else:
        job = repo._replace(job, attempt=attempt, state=JobState.RUNNING)
    return job, JobContext(job, repo, min_progress_interval=0)


def test_a_first_attempt_reads_the_chats_once_keeps_them_and_judges_each(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)

    result = handler.judge(ctx)

    assert world.reads == 1 and len(world.judge_calls) == 5
    assert set(repo.blobs) == {job.job_id}, "the sample set is kept with the job"
    assert set(world.store.get_judged_scores("run-1")) == {f"trace-{i}" for i in range(5)}
    assert result["sample_count"] == 5 and result["resumed_from"] == 0
    assert result["mean_score"] == 0.8 and result["pass_rate"] == 1.0


def test_progress_names_the_stages_and_counts_up(world) -> None:
    repo = FakeRepository()
    _, ctx = start(repo)

    handler.judge(ctx)

    calls = repo.progress_calls
    assert calls[0]["stage"] == "reading" and calls[-1]["stage"] == "summarizing"
    judging = [(c["done"], c["total"]) for c in calls if c["stage"] == "judging"]
    assert judging[0] == (0, 5) and judging[-1] == (4, 5)
    assert [d for d, _ in judging] == sorted(d for d, _ in judging)


def test_after_a_crash_the_next_attempt_judges_only_what_is_left(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)
    world.fail_on_call = 4  # three samples are judged, the model goes away on the fourth

    with pytest.raises(ConnectionError) as crashed:
        handler.judge(ctx)
    assert classify(crashed.value).error_class is ErrorClass.TRANSIENT
    assert len(world.store.get_judged_scores("run-1")) == 3

    world.fail_on_call = None
    _, retry = start(repo, attempt=2, job=job)
    result = handler.judge(retry)

    assert len(world.judge_calls) == 6  # 4 in the first attempt (one failed), 2 in the second
    assert sorted(set(world.judge_calls)) == [f"question {i}?" for i in range(5)]
    assert world.judge_calls.count("question 0?") == 1, "a judged sample is never judged again"
    assert result["sample_count"] == 5 and result["resumed_from"] == 3
    assert world.reads == 1, "the second attempt used the saved sample set"


def test_the_chats_that_arrive_between_attempts_do_not_change_the_run(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)
    world.fail_on_call = 2
    with pytest.raises(ConnectionError):
        handler.judge(ctx)
    world.fail_on_call = None
    world.window = [
        *chats(5),
        {"sample_id": "late", "question": "late?", "response": "arrived after the first attempt"},
    ]

    _, retry = start(repo, attempt=2, job=job)
    result = handler.judge(retry)

    assert result["sample_count"] == 5 and "late?" not in world.judge_calls


def test_the_summary_comes_from_the_stored_verdicts_so_attempts_do_not_matter(world) -> None:
    world.scores = {"question 0?": 0.2, "question 1?": 0.4}  # two fail
    repo_a, repo_b = FakeRepository(), FakeRepository()
    _, once = start(repo_a)
    straight = handler.judge(once)

    job, first = start(repo_b, run_id="run-1")
    world.store = FakeFeedbackStore()  # the straight run's rows must not leak into this one
    world.judge_calls.clear()  # the failure below counts calls from here
    world.fail_on_call = 3
    with pytest.raises(ConnectionError):
        handler.judge(first)
    world.fail_on_call = None
    _, second = start(repo_b, attempt=2, job=job)
    interrupted = handler.judge(second)

    assert {k: straight[k] for k in ("sample_count", "mean_score", "pass_rate")} == {
        k: interrupted[k] for k in ("sample_count", "mean_score", "pass_rate")
    }
    assert straight["pass_rate"] == 0.6 and interrupted["resumed_from"] == 2


def test_a_cancel_request_stops_between_samples_and_keeps_what_was_judged(world) -> None:
    repo = FakeRepository()
    _, ctx = start(repo)
    original = judge_module.judge_response

    def cancel_after_two(question, response, reference=None):
        verdict = original(question, response, reference)
        if len(world.judge_calls) == 2:
            ctx.cancel.set()
        return verdict

    judge_module.judge_response = cancel_after_two
    try:
        with pytest.raises(JobCancelled):
            handler.judge(ctx)
    finally:
        judge_module.judge_response = original

    assert len(world.store.get_judged_scores("run-1")) == 2
    assert world.summaries == [], "a cancelled run records no summary"


def test_the_summary_run_is_tagged_with_the_job_so_a_retry_cannot_add_a_second(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)

    handler.judge(ctx)

    (summary,) = world.summaries
    assert summary["dedupe_tag"] == ("async_job_id", job.job_id)
    assert summary["run_id"] == "run-1" and len(summary["verdicts"]) == 5
    assert world.orgs[-1] == ("org_a", "experiment-eval-judge") or world.orgs[-1][0] == "org_a"


def test_a_saved_sample_set_that_cannot_be_read_is_replaced_not_trusted(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)
    repo.blobs[job.job_id] = zlib.compress(b'{"v": 99, "samples": []}')

    result = handler.judge(ctx)

    assert world.reads == 1 and result["sample_count"] == 5


def test_no_chats_is_a_finished_run_of_zero_not_an_error(world) -> None:
    world.window = []
    repo = FakeRepository()
    _, ctx = start(repo)

    result = handler.judge(ctx)

    assert result["sample_count"] == 0 and result["mean_score"] == 0.0
    assert world.summaries == [] and world.judge_calls == []


def test_drift_is_reported_against_the_named_baseline_or_the_latest_earlier_run(world) -> None:
    world.store.baselines = {"base": [0.2, 0.2, 0.2]}
    repo = FakeRepository()
    _, named = start(repo, baseline_run_id="base")

    drifted = handler.judge(named)["drift"]

    assert drifted["drifted"] is True and drifted["baseline_mean"] == 0.2 and drifted["delta"] > 0.5

    world.store = FakeFeedbackStore()
    world.store.latest_before = "yesterday"
    world.store.baselines = {"yesterday": [0.8, 0.8]}
    _, implicit = start(FakeRepository(), run_id="run-2")
    stable = handler.judge(implicit)["drift"]
    assert stable["drifted"] is False

    world.store = FakeFeedbackStore()
    _, alone = start(FakeRepository(), run_id="run-3")
    assert handler.judge(alone)["drift"] is None


def test_the_development_tenant_has_no_workspace_and_a_real_one_is_used_as_given(world) -> None:
    _, dev = start(FakeRepository(), tenant=DEV_TENANT_ID)
    handler.judge(dev)
    assert {o[0] for o in world.orgs} == {None} and world.tenants[-1] == ""

    world.orgs.clear()
    _, real = start(FakeRepository(), tenant="org_real", run_id="run-2")
    handler.judge(real)
    assert {o[0] for o in world.orgs} == {"org_real"} and world.tenants[-1] == "org_real"


def test_a_worker_that_lost_the_job_cannot_save_its_snapshot(world) -> None:
    repo = FakeRepository()
    job, ctx = start(repo)
    repo._replace(job, attempt=job.attempt + 1)  # taken over while this attempt was reading

    with pytest.raises(LeaseLost):
        handler.judge(ctx)

    assert ctx.lost.is_set() and world.judge_calls == []


def test_the_organization_comes_from_the_job_never_from_its_parameters(world) -> None:
    repo = FakeRepository()
    _, ctx = start(repo, tenant="org_a", tenant_id="org_evil", created_by="mallory")

    handler.judge(ctx)

    assert {o[0] for o in world.orgs} == {"org_a"} and set(world.tenants) == {"org_a"}


# ── the job type, as the API accepts it ──────────────────────────────────────


def spec():
    return creatable_specs(Settings(_env_file=None))["eval.judge"]


def test_valid_parameters_are_normalized_and_given_a_title() -> None:
    assert spec().validate({"run_id": "nightly-2026-10-22"}) == {
        "title": "Judge run nightly-2026-10-22",
        "run_id": "nightly-2026-10-22",
        "max_results": 500,
    }
    full = spec().validate({"run_id": "r", "max_results": 20, "baseline_run_id": "b"})
    assert full["max_results"] == 20 and full["baseline_run_id"] == "b"


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"run_id": ""},
        {"run_id": " padded "},
        {"run_id": "x" * 201},
        {"run_id": "bell\x07"},
        {"run_id": 7},
        {"run_id": "r", "max_results": 0},
        {"run_id": "r", "max_results": 1001},
        {"run_id": "r", "max_results": True},
        {"run_id": "r", "max_results": "50"},
        {"run_id": "r", "baseline_run_id": ""},
        {"run_id": "r", "tenant_id": "org_evil"},
    ],
)
def test_unacceptable_parameters_are_refused_with_a_message(params) -> None:
    with pytest.raises(InvalidParams):
        spec().validate(params)


def test_a_run_name_is_held_while_its_job_is_unfinished() -> None:
    repo = FakeRepository()
    repo.add(job_type="eval.judge", state=JobState.RUNNING, payload={"run_id": "taken"})
    repo.add(job_type="eval.judge", state=JobState.COMPLETED, payload={"run_id": "done"})
    repo.add(
        job_type="eval.judge",
        state=JobState.RUNNING,
        tenant_id="org_b",
        payload={"run_id": "theirs"},
    )

    assert "already in progress" in spec().conflict(repo, "org_a", {"run_id": "taken"})
    assert spec().conflict(repo, "org_a", {"run_id": "done"}) is None
    assert spec().conflict(repo, "org_a", {"run_id": "theirs"}) is None, (
        "another organization's name is its own"
    )
    assert spec().conflict(repo, "org_a", {"run_id": "fresh"}) is None


def test_the_job_runs_in_the_serial_lane_with_a_deadline_and_needs_evaluation_rights() -> None:
    from ai_engineer_lab.authz import Action
    from ai_engineer_lab.jobs.lanes import Lane

    judge_spec = spec()
    assert judge_spec.lane is Lane.EVAL_JUDGE and judge_spec.action is Action.EVAL_RUN
    assert judge_spec.deadline_seconds and judge_spec.deadline_seconds >= 3600
