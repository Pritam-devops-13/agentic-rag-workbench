"""Break the real containers and check that jobs still finish, exactly once in effect, and that nothing is stranded.

Each test creates jobs, injures something (the broker, the database, a worker, the relay), waits, and then asserts
two things: every job reached the state it should, and the invariant auditor (``jobs/audit.py``) finds nothing
inconsistent. A test that passes here has shown the system *recovering by itself*; none of them repairs anything by
hand except where the runbook says an operator would.

Not covered, because a single Docker host cannot reproduce it: multi-node quorum behaviour, network partitions,
and power loss (``docker kill`` is not a power cut).
"""

from __future__ import annotations

import json
import subprocess
import time

import httpx
import pytest

pytestmark = pytest.mark.chaos


def finish_all(stack, jobs, *, timeout=150):
    ids = [j.job_id for j in jobs]
    states = stack.wait_terminal(ids, timeout=timeout)
    assert set(states.values()) == {"COMPLETED"}, states
    return ids


def clean(stack):
    """The invariant auditor finds nothing wrong: every job terminal or actively owned, valid history, no orphan
    dispatch messages."""
    problems = stack.audit()
    assert problems == [], problems


def management(stack, method, path, **kwargs):
    return httpx.request(
        method,
        f"{stack.management_url}/api{path}",
        auth=("admin", stack.env["RABBITMQ_ADMIN_PASSWORD"]),
        timeout=15,
        **kwargs,
    )


def started_at(stack, service):
    """When the service's container last started, or None while there is none (Docker is restarting it)."""
    ids = stack.compose("ps", "-a", "-q", service).stdout.split()
    if not ids:
        return None
    out = ids[0]
    info = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.StartedAt}}|{{.RestartCount}}", out],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return info


# ── the stack itself ─────────────────────────────────────────────────────────


def test_the_overlay_comes_up_healthy_and_a_job_goes_through_the_api(healthy) -> None:
    stack = healthy
    setup = stack.state("broker-setup")
    assert setup.get("State") == "exited" and setup.get("ExitCode") == 0, (
        "broker-setup must run once and succeed"
    )
    for service in ("job-relay", "worker-interactive", "worker-batch", "worker-eval", "rabbitmq"):
        assert stack.state(service).get("Health") == "healthy", service

    created = httpx.post(
        f"{stack.api_url}/jobs",
        json={"type": "test.echo", "params": {"hello": "chaos"}},
        timeout=15,
    )
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    states = stack.wait_terminal([job_id], timeout=60)
    assert states == {job_id: "COMPLETED"}
    assert httpx.get(f"{stack.api_url}/jobs/{job_id}", timeout=15).json()["result"]["echo"] == {
        "hello": "chaos"
    }
    clean(stack)


def test_mlflow_and_the_job_tables_share_one_database_without_trouble(healthy) -> None:
    """In production MLflow owns public.jobs and alembic_version in the same database as our async_* tables."""
    stack = healthy
    with stack.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        tables = {row["tablename"] for row in cur.fetchall()}
        cur.execute("SELECT count(*) AS n FROM alembic_version")
        assert cur.fetchone()["n"] == 1
    assert {"jobs", "alembic_version", "experiments"} <= tables, "MLflow's own tables"
    assert {"async_jobs", "async_outbox", "async_job_events", "async_job_blobs"} <= tables
    assert httpx.get(f"{stack.api_url}/livez", timeout=10).status_code == 200


# ── the broker ───────────────────────────────────────────────────────────────


def test_a_broker_restart_in_the_middle_of_a_stream_of_jobs_loses_nothing(healthy) -> None:
    stack = healthy
    jobs = [stack.create("test.sleep", seconds=2) for _ in range(12)]
    stack.wait_until(
        lambda: any(v == "RUNNING" for v in stack.states([j.job_id for j in jobs]).values()),
        what="work to start",
    )

    stack.compose("restart", "rabbitmq")

    finish_all(stack, jobs)
    clean(stack)


def test_a_broker_that_lost_all_its_data_is_rebuilt_by_the_runbook_and_the_jobs_still_finish(
    healthy,
) -> None:
    stack = healthy
    before = [stack.create("test.sleep", seconds=1) for _ in range(5)]
    finish_all(stack, before)
    stack.compose("rm", "-sf", "rabbitmq")
    subprocess.run(
        ["docker", "volume", "rm", "-f", "ai-lab-chaos_rabbitmq_data"],
        check=True,
        capture_output=True,
    )
    queued_while_gone = [
        stack.create("test.echo") for _ in range(4)
    ]  # accepted although there is no broker at all
    held = set(stack.states([j.job_id for j in queued_while_gone]).values())
    assert held <= {"PENDING", "QUEUED"}, held

    stack.compose("up", "-d", "--wait", "--wait-timeout", "120", "rabbitmq")
    stack.compose(
        "up", "-d", "--force-recreate", "--no-deps", "broker-setup"
    )  # the documented step
    stack.wait_until(
        lambda: stack.state("broker-setup").get("State") == "exited",
        timeout=90,
        what="broker-setup",
    )
    assert stack.state("broker-setup").get("ExitCode") == 0

    finish_all(stack, queued_while_gone, timeout=180)
    after = [stack.create("test.sleep", seconds=1) for _ in range(5)]
    finish_all(stack, after)
    clean(stack)


def test_a_memory_alarm_blocks_dispatch_and_it_resumes_when_the_alarm_clears(healthy) -> None:
    stack = healthy
    stack.rabbitmqctl("set_vm_memory_high_watermark", "0.0001")
    try:
        stack.wait_until(
            lambda: (
                "memory"
                in stack.compose(
                    "exec", "-T", "rabbitmq", "rabbitmq-diagnostics", "-q", "alarms", check=False
                ).stdout.lower()
            ),
            timeout=30,
            what="the memory alarm to be raised",
        )
        jobs = [stack.create("test.echo") for _ in range(6)]
        time.sleep(15)
        states = stack.states([j.job_id for j in jobs])
        assert "COMPLETED" not in states.values(), f"publishers should be blocked: {states}"
    finally:
        stack.rabbitmqctl("set_vm_memory_high_watermark", "0.6")

    finish_all(stack, jobs, timeout=120)
    clean(stack)


def test_a_poison_message_is_dead_lettered_and_recorded_and_the_next_job_is_unaffected(
    healthy,
) -> None:
    stack = healthy
    published = management(
        stack,
        "POST",
        "/exchanges/%2Fai-lab/jobs/publish",
        json={
            "properties": {"delivery_mode": 2},
            "routing_key": "ingest.fast",
            "payload": "this is not a dispatch message",
            "payload_encoding": "string",
        },
    )
    assert published.json().get("routed") is True

    stack.wait_until(
        lambda: _dead_letter_count(stack) >= 1,
        timeout=60,
        what="the bad message to be recorded as a dead letter",
    )
    healthy_job = stack.create("test.echo")
    finish_all(stack, [healthy_job])
    queues = {q["name"]: q for q in management(stack, "GET", "/queues/%2Fai-lab").json()}
    assert queues["q.dead"]["messages"] == 0, "the relay drained the dead-letter queue"
    clean(stack)


def _dead_letter_count(stack) -> int:
    with stack.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM async_dead_letters")
        return int(cur.fetchone()["n"])


def test_a_dispatch_message_delivered_three_times_has_its_effect_once(healthy) -> None:
    stack = healthy
    job = stack.create("test.effect", seconds=4)
    stack.wait_until(
        lambda: stack.repo.get_job(job.job_id).state.value == "RUNNING", what="the job to start"
    )
    with stack.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT body FROM async_outbox WHERE job_id = %s ORDER BY id LIMIT 1", (job.job_id,)
        )
        body = cur.fetchone()["body"]
    for _ in range(
        2
    ):  # the same message, again, as a broker redelivery or a relay crash could cause
        management(
            stack,
            "POST",
            "/exchanges/%2Fai-lab/jobs/publish",
            json={"properties": {"delivery_mode": 2}, "routing_key": "ingest.fast",
                  "payload": json.dumps(body), "payload_encoding": "string"},
        )  # fmt: skip

    finish_all(stack, [job])
    with stack.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT runs FROM async_test_effects WHERE job_id = %s", (job.job_id,))
        assert [r["runs"] for r in cur.fetchall()] == [1], "the handler body ran exactly once"
    assert stack.repo.get_job(job.job_id).attempt == 1
    clean(stack)


# ── the database ─────────────────────────────────────────────────────────────


def test_a_database_outage_pauses_everything_and_the_api_says_try_again_then_all_jobs_finish(
    healthy,
) -> None:
    stack = healthy
    jobs = [stack.create("test.sleep", seconds=3) for _ in range(8)]
    stack.wait_until(
        lambda: any(v == "RUNNING" for v in stack.states([j.job_id for j in jobs]).values()),
        what="work to start",
    )

    stack.compose("stop", "postgres")
    try:
        during = httpx.get(f"{stack.api_url}/jobs", timeout=30)
        assert during.status_code == 503 and "retry-after" in during.headers, during.text
        time.sleep(12)  # long enough for leases to run out had anyone judged them
    finally:
        stack.compose("start", "postgres")
    stack.wait_healthy("postgres")

    finish_all(stack, jobs, timeout=180)
    assert httpx.get(f"{stack.api_url}/jobs", timeout=30).status_code == 200
    clean(stack)


# ── the workers and the relay ────────────────────────────────────────────────


def test_a_worker_killed_with_sigkill_mid_job_loses_nothing_and_the_job_is_taken_over(
    healthy,
) -> None:
    """The worker is killed without any chance to clean up. With no worker alive at all, the relay's reconciler must
    notice the lease run out and take the job back; when a worker is there again the job finishes.

    ``compose kill`` is an operator's action: Docker (29.4.3, ``restart: unless-stopped``) does not restart a
    container that was killed through its API, so the test starts it again itself. A crash the container did not
    ask for *is* restarted by Docker; that is the next test and the watchdog test.
    """
    stack = healthy
    job = stack.create("test.sleep", seconds=25)
    stack.wait_until(
        lambda: stack.repo.get_job(job.job_id).state.value == "RUNNING", what="the job to start"
    )

    stack.compose("kill", "-s", "KILL", "worker-interactive")

    stack.wait_until(
        lambda: stack.state("worker-interactive").get("State") != "running",
        timeout=30,
        what="the worker to be dead",
    )
    stack.wait_until(
        lambda: stack.repo.get_job(job.job_id).state.value != "RUNNING",
        timeout=150,
        what="the reconciler to take the job back after its lease ran out",
    )
    stack.compose("start", "worker-interactive")
    finish_all(stack, [job], timeout=150)
    done = stack.repo.get_job(job.job_id)
    assert done.attempt >= 2 and done.failures >= 1, "taken over after the lease ran out"
    clean(stack)


def test_a_handler_that_kills_its_whole_process_like_an_out_of_memory_kill_still_finishes(
    healthy,
) -> None:
    stack = healthy
    job = stack.create("test.crash", crash_until_attempt=3)

    finish_all(stack, [job], timeout=240)

    assert stack.repo.get_job(job.job_id).attempt >= 3
    clean(stack)


def test_a_graceful_stop_hands_the_running_job_back_without_spending_an_attempt(healthy) -> None:
    stack = healthy
    job = stack.create("test.sleep", seconds=30)
    stack.wait_until(
        lambda: stack.repo.get_job(job.job_id).state.value == "RUNNING", what="the job to start"
    )

    stack.compose("stop", "-t", "60", "worker-interactive")
    released = stack.repo.get_job(job.job_id)
    assert released.state.value in {"QUEUED", "PENDING", "RETRY_WAIT"} and released.failures == 0
    stack.compose("start", "worker-interactive")

    finish_all(stack, [job], timeout=150)
    assert stack.repo.get_job(job.job_id).failures == 0
    assert "released" in [e["event_type"] for e in stack.repo.events(job.job_id)]
    clean(stack)


def test_jobs_accepted_while_the_relay_is_dead_are_delivered_when_it_returns(healthy) -> None:
    stack = healthy
    stack.compose(
        "stop", "job-relay"
    )  # a manual stop keeps it down; a crash would be restarted by Docker at once
    jobs = [stack.create("test.echo") for _ in range(6)]
    time.sleep(8)
    assert set(stack.states([j.job_id for j in jobs]).values()) == {"PENDING"}, (
        "nothing moves without the relay"
    )

    stack.compose("start", "job-relay")

    finish_all(stack, jobs)
    clean(stack)


@pytest.mark.slow
def test_a_worker_frozen_past_its_lease_and_thawed_loses_nothing_and_duplicates_nothing(
    healthy,
) -> None:
    """`docker pause` freezes every process in the container for longer than the 60 s lease, as a suspended VM or an
    overloaded host would. Meanwhile the reconciler takes the job back; on thawing, the old worker must not finish
    it a second time. Whether the worker then reconnects or is ended by its own watchdog is a race (the watchdog
    thread is frozen too), so the outcome is what is asserted, not the route to it.

    Not covered here, by design: a stalled event loop inside a live process. ``docker pause`` cannot make one (it
    stops the watchdog with it); the watchdog's decision is tested in tests/unit/test_messaging.py."""
    stack = healthy
    job = stack.create("test.sleep", lane="ingest.bulk", seconds=20)
    stack.wait_until(
        lambda: stack.repo.get_job(job.job_id).state.value == "RUNNING", what="the job to start"
    )

    stack.compose("pause", "worker-batch")
    time.sleep(100)
    stack.compose("unpause", "worker-batch")

    finish_all(stack, [job], timeout=180)
    done = stack.repo.get_job(job.job_id)
    assert done.attempt >= 2 and done.failures >= 1, (
        "the lease ran out while frozen, so the job was taken back and run again",
        done.attempt,
        done.failures,
    )
    stack.wait_healthy("worker-batch")
    follow_up = stack.create("test.echo", lane="ingest.bulk")
    finish_all(stack, [follow_up])
    clean(stack)
