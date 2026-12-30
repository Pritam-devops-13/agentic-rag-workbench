"""The evaluation job on the disposable stack: real traces in MLflow, the real feedback table in PostgreSQL, the
real relay and worker, and the real API in front. The one stand-in is the model: ``judge_response`` is replaced
by a deterministic grader that counts how often it is asked, because that count is what resumability is about.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid

import ai_engineer_lab.evaluation.judge as judge_module
import mlflow
import pytest
from ai_engineer_lab.evaluation.feedback_store import postgres_feedback_store
from job_api_support import Api, api_scenario, real_services, wait_for_state  # noqa: F401
from mlflow.entities import SpanType
from mlflow.entities.trace_location import MlflowExperimentLocation

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.jobs.states import JobState
from ai_engineer_lab.tracking.experiments import (
    EXPERIMENT_CHAT,
    EXPERIMENT_EVAL_JUDGE,
    org_experiment,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("real_services")]


def new_tenant(prefix: str = "org_judge") -> str:
    # A fresh organization per test: the disposable MLflow keeps its workspaces between runs.
    return prefix + uuid.uuid4().hex[:8]


def admin_of(tenant: str) -> AuthenticatedUser:
    return AuthenticatedUser(user_id="root", tenant_id=tenant, role="admin")


def member_of(tenant: str) -> AuthenticatedUser:
    return AuthenticatedUser(user_id="alice", tenant_id=tenant, role="member")


def record_chats(tenant: str, count: int, *, prefix: str = "Q") -> list[str]:
    """Record ``count`` chats the way the API does: one trace per chat in the organization's experiment."""
    questions = [f"{prefix}{i}: what is {i} plus {i}?" for i in range(count)]
    with org_experiment(get_settings(), tenant, EXPERIMENT_CHAT) as (_, experiment_id):
        for question in questions:
            with mlflow.start_span(
                name="chat",
                span_type=SpanType.CHAIN,
                trace_destination=MlflowExperimentLocation(experiment_id=experiment_id),
            ) as span:
                span.set_inputs({"question": question})
                span.set_outputs(f"The answer to {question}")
        mlflow.flush_trace_async_logging()
    return questions


class Model:
    """A deterministic grader: every question is judged 0.8 except those containing '3' (0.2)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.asked: list[str] = []  # every call, including ones that failed
        self.graded: list[str] = []  # calls that returned a verdict
        self.fail_on_call: set[int] = set()
        self.always_fail = False
        self.delay = 0.0

    def __call__(self, question, response, reference=None):
        with self.lock:
            self.asked.append(question)
            number = len(self.asked)
        if self.delay:
            time.sleep(self.delay)
        if self.always_fail or number in self.fail_on_call:
            raise ConnectionError("the model gateway went away")
        with self.lock:
            self.graded.append(question)
        score = 0.2 if "3" in question else 0.8
        return judge_module.JudgeVerdict(
            score=score, label="pass" if score >= 0.6 else "fail", rationale="graded"
        )


@pytest.fixture
def model(monkeypatch) -> Model:
    fake = Model()
    monkeypatch.setattr(judge_module, "judge_response", fake)
    monkeypatch.setenv("MLFLOW_ENABLE_ASYNC_TRACE_LOGGING", "false")
    return fake


def verdicts(tenant: str, run_id: str) -> dict[str, float]:
    with postgres_feedback_store(tenant_id=tenant) as store:
        return store.get_judged_scores(run_id)


def summary_runs(tenant: str, job_id: str):
    with org_experiment(get_settings(), tenant, EXPERIMENT_EVAL_JUDGE) as (_, experiment_id):
        return mlflow.search_runs(
            experiment_ids=[experiment_id],
            filter_string=f"tags.async_job_id = '{job_id}'",
            output_format="list",
        )


async def start_judge(api: Api, tenant: str, run_id: str, **params):
    return await api.call(
        admin_of(tenant),
        "POST",
        "/jobs",
        json={"type": "eval.judge", "params": {"run_id": run_id, **params}},
    )


@api_scenario
async def test_a_judge_job_grades_every_recorded_chat_and_records_one_summary_run(
    harness, api, model
) -> None:
    tenant = new_tenant()
    questions = record_chats(tenant, 6)
    queued = await start_judge(api, tenant, "nightly")
    assert queued.status_code == 202, queued.text
    job_id = queued.json()["job_id"]
    assert queued.json()["title"] == "Judge run nightly"
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"])

    done = await wait_for_state(api, job_id, "COMPLETED", who=admin_of(tenant), timeout=90)

    result = done["result"]
    assert result["sample_count"] == 6 and result["resumed_from"] == 0
    assert result["mean_score"] == pytest.approx(
        (5 * 0.8 + 0.2) / 6, abs=1e-3
    )  # the one with a "3" fails
    assert result["pass_rate"] == pytest.approx(5 / 6, abs=1e-3)
    assert sorted(model.graded) == sorted(questions)
    assert len(verdicts(tenant, "nightly")) == 6
    (run,) = summary_runs(tenant, job_id)
    assert run.data.metrics["sample_count"] == 6.0
    assert harness.repo.blob(job_id) is None, "the saved sample set is deleted once the job is done"


@api_scenario
async def test_a_failure_midway_resumes_without_judging_anything_twice(harness, api, model) -> None:
    tenant = new_tenant()
    questions = record_chats(tenant, 6)
    model.fail_on_call = {4}  # the model drops the fourth request, once
    job_id = (await start_judge(api, tenant, "flaky")).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"])

    done = await wait_for_state(api, job_id, "COMPLETED", who=admin_of(tenant), timeout=90)

    assert done["attempt"] == 2, "one retry was enough"
    assert done["result"]["resumed_from"] == 3 and done["result"]["sample_count"] == 6
    assert sorted(model.graded) == sorted(questions), "every chat was graded, exactly once"
    assert len(model.asked) == 7  # six verdicts and the one request that failed
    assert len(summary_runs(tenant, job_id)) == 1, "a retry does not leave a second summary run"
    events = [
        e["event"]
        for e in (await api.call(admin_of(tenant), "GET", f"/jobs/{job_id}/events")).json()
    ]
    assert "retry_scheduled" in events


@api_scenario
async def test_chats_recorded_after_the_first_attempt_do_not_change_what_a_run_judges(
    harness, api, model
) -> None:
    tenant = new_tenant()
    record_chats(tenant, 4)
    model.fail_on_call = {3}
    job_id = (await start_judge(api, tenant, "frozen")).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"])
    await harness.wait_for(lambda: len(model.asked) >= 3, what="the first attempt to fail")
    record_chats(tenant, 3, prefix="LATE")  # arrive while the job waits for its retry

    done = await wait_for_state(api, job_id, "COMPLETED", who=admin_of(tenant), timeout=90)

    assert done["result"]["sample_count"] == 4
    assert not any(q.startswith("LATE") for q in model.graded)


@api_scenario
async def test_cancelling_stops_the_run_keeps_what_was_graded_and_records_no_summary(
    harness, api, model
) -> None:
    tenant = new_tenant()
    record_chats(tenant, 8)
    model.delay = 0.4
    job_id = (await start_judge(api, tenant, "abandoned")).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"])
    await harness.wait_for(lambda: len(model.graded) >= 2, what="two verdicts", timeout=60)

    asked = await api.call(admin_of(tenant), "POST", f"/jobs/{job_id}/cancel")
    cancelled = await wait_for_state(api, job_id, "CANCELLED", who=admin_of(tenant), timeout=30)

    assert asked.status_code == 200 and cancelled["finished_at"] is not None
    kept = verdicts(tenant, "abandoned")
    assert 2 <= len(kept) < 8
    assert summary_runs(tenant, job_id) == []


@api_scenario
async def test_a_worker_that_stops_heartbeating_is_replaced_and_the_run_still_adds_up(
    harness, api, model
) -> None:
    tenant = new_tenant()
    record_chats(tenant, 8)
    # Slow enough that the job outlives the reconciler's start-up hold (one lease period, 5 s here).
    model.delay = 1.2
    job_id = (await start_judge(api, tenant, "takeover")).json()["job_id"]
    await harness.start_relay()
    stalled = await harness.start_worker(["q.eval.judge"], name="stalled")
    await harness.wait_for(lambda: len(model.graded) >= 2, what="two verdicts", timeout=60)
    harness.hang(stalled)  # no more lease renewals and no more work taken: as if its process hung
    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE async_jobs SET lease_expires_at = now() - interval '1 second' WHERE state = 'RUNNING'"
        )
    await harness.start_worker(["q.eval.judge"], name="rescuer")

    done = await wait_for_state(api, job_id, "COMPLETED", who=admin_of(tenant), timeout=90)

    assert done["result"]["sample_count"] == 8
    assert len(verdicts(tenant, "takeover")) == 8
    assert len(summary_runs(tenant, job_id)) == 1
    assert done["attempt"] >= 2 and done["result"]["resumed_from"] >= 2


@api_scenario
async def test_a_job_that_keeps_failing_ends_failed_and_a_replay_finishes_it_from_its_saved_samples(
    harness, api, model
) -> None:
    tenant = new_tenant()
    record_chats(tenant, 4)
    model.fail_on_call = {
        3,
        4,
        5,
        6,
        7,
        8,
    }  # two samples succeed, then the model is gone for every retry
    job_id = (await start_judge(api, tenant, "doomed")).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"])

    failed = await wait_for_state(api, job_id, "FAILED", who=admin_of(tenant), timeout=90)

    assert failed["error"]["class"] == "transient" and failed["attempt"] == 4
    assert len(verdicts(tenant, "doomed")) == 2
    assert harness.repo.blob(job_id) is not None, (
        "the sample set survives a failure, for the replay"
    )
    record_chats(tenant, 2, prefix="LATE")  # a replay must not pick these up
    model.fail_on_call = set()

    replayed = await api.call(admin_of(tenant), "POST", f"/jobs/{job_id}/replay")
    done = await wait_for_state(api, job_id, "COMPLETED", who=admin_of(tenant), timeout=90)

    assert replayed.status_code == 202
    assert done["result"]["sample_count"] == 4 and done["result"]["resumed_from"] == 2
    assert not any(q.startswith("LATE") for q in model.graded)


@api_scenario
async def test_only_administrators_start_evaluations_and_a_run_name_cannot_be_used_twice(
    harness, api, model
) -> None:
    tenant = new_tenant()
    record_chats(tenant, 2)

    by_member = await api.call(
        member_of(tenant), "POST", "/jobs", json={"type": "eval.judge", "params": {"run_id": "x"}}
    )
    first = await start_judge(api, tenant, "contested")
    second = await start_judge(api, tenant, "contested")
    other_org = await start_judge(api, new_tenant(), "contested")

    assert by_member.status_code == 403
    assert first.status_code == 202
    assert second.status_code == 409 and "already in progress" in second.json()["detail"]
    assert other_org.status_code == 202, "another organization's run names are its own"


@api_scenario
async def test_an_organization_is_only_ever_graded_on_its_own_chats(harness, api, model) -> None:
    mine, theirs = new_tenant("org_mine"), new_tenant("org_theirs")
    my_chats = record_chats(mine, 3, prefix="MINE")
    record_chats(theirs, 3, prefix="THEIRS")
    job_id = (await start_judge(api, mine, "isolated")).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"])

    done = await wait_for_state(api, job_id, "COMPLETED", who=admin_of(mine), timeout=90)

    assert sorted(model.graded) == sorted(my_chats) and done["result"]["sample_count"] == 3
    assert verdicts(theirs, "isolated") == {}
    assert (await api.call(admin_of(theirs), "GET", f"/jobs/{job_id}")).status_code == 404


@api_scenario
async def test_two_judge_workers_never_run_two_evaluations_at_once(harness, api, model) -> None:
    tenant = new_tenant()
    record_chats(tenant, 4)
    model.delay = 0.3
    ids = [(await start_judge(api, tenant, f"serial-{n}")).json()["job_id"] for n in range(2)]
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"], name="judge-1")
    await harness.start_worker(["q.eval.judge"], name="judge-2")

    deadline = asyncio.get_running_loop().time() + 90
    peak = 0
    while asyncio.get_running_loop().time() < deadline:
        running = harness.repo.running_in_lane("eval.judge")
        peak = max(peak, running)
        states = {harness.repo.get_job(i).state for i in ids}
        if states == {JobState.COMPLETED}:
            break
        await asyncio.sleep(0.1)

    assert peak == 1, f"{peak} evaluations ran at once"
    assert {harness.repo.get_job(i).state for i in ids} == {JobState.COMPLETED}
