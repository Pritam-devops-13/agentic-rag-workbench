"""The relay and the workers on a real RabbitMQ and PostgreSQL (see conftest.py for the disposable stack).

Each test is one scenario: it creates jobs, runs a relay and workers in this process, and checks what the
database says happened. Every scenario ends by running the invariant auditor.
"""

from __future__ import annotations

import asyncio
import os

import aio_pika
import httpx
import pytest

from ai_engineer_lab.jobs.audit import audit
from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.integration

AUTH = ("it", "it-only-password")
API = os.getenv("JOBS_IT_RABBITMQ_API", "http://127.0.0.1:25673/api")


def scenario(test):
    """Run an async scenario test body with a harness, always stopping it and auditing afterwards."""

    def wrapper(harness, *args, **kwargs):
        async def main():
            try:
                await test(harness, *args, **kwargs)
            finally:
                await harness.stop()
            problems = audit(harness.repo.database, grace_seconds=0)
            assert problems == [], problems

        asyncio.run(main())

    wrapper.__name__ = test.__name__
    wrapper.__doc__ = test.__doc__
    return wrapper


def events(harness, job_id):
    return [e["event_type"] for e in harness.repo.events(job_id)]


# ── the normal path ──────────────────────────────────────────────────────────


@scenario
async def test_a_job_goes_from_the_database_through_the_broker_to_a_worker_and_back(
    harness,
) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.echo", payload={"hello": "world"})

    done = await harness.wait_state(job.job_id, JobState.COMPLETED)

    assert done.result == {"echo": {"hello": "world"}, "attempt": 1}
    assert events(harness, job.job_id) == ["created", "queued", "started", "stage", "completed"]
    assert done.progress["percent"] == 100


@scenario
async def test_each_lane_is_served_by_its_own_workers(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"], name="fast-worker")
    await harness.start_worker(["q.ingest.bulk"], name="bulk-worker")
    fast = harness.create("test.echo", lane="ingest.fast")
    bulk = harness.create("test.echo", lane="ingest.bulk")

    done_fast = await harness.wait_state(fast.job_id, JobState.COMPLETED)
    await harness.wait_state(bulk.job_id, JobState.COMPLETED)

    assert done_fast.locked_by is None  # released on completion
    started = {
        j: next(e for e in harness.repo.events(j) if e["event_type"] == "started")["actor"]
        for j in (fast.job_id, bulk.job_id)
    }
    assert started == {fast.job_id: "fast-worker", bulk.job_id: "bulk-worker"}


@scenario
async def test_a_small_job_is_not_stuck_behind_a_long_one_on_another_lane(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"], name="fast")
    await harness.start_worker(["q.ingest.bulk"], name="bulk")
    slow = harness.create("test.sleep", lane="ingest.bulk", payload={"seconds": 6})
    await harness.wait_state(slow.job_id, JobState.RUNNING)
    quick = harness.create("test.echo", lane="ingest.fast")

    await harness.wait_state(quick.job_id, JobState.COMPLETED, timeout=4)

    assert harness.repo.get_job(slow.job_id).state is JobState.RUNNING  # the big one is still going


@scenario
async def test_an_idle_worker_takes_the_next_job_instead_of_it_waiting_behind_a_busy_one(
    harness,
) -> None:
    """Nothing is prefetched: a busy worker does not hold a job that a free worker could start."""
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"], name="busy")
    first = harness.create("test.sleep", payload={"seconds": 5}, idempotency_key="a")
    await harness.wait_state(first.job_id, JobState.RUNNING)
    await harness.start_worker(["q.ingest.fast"], name="free")
    second = harness.create("test.echo", idempotency_key="b")

    done = await harness.wait_state(second.job_id, JobState.COMPLETED, timeout=4)

    assert (
        next(e for e in harness.repo.events(done.job_id) if e["event_type"] == "started")["actor"]
        == "free"
    )


# ── failures and retries ─────────────────────────────────────────────────────


@scenario
async def test_a_transient_failure_is_retried_with_a_delay_until_it_succeeds(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.fail", payload={"succeed_on_attempt": 3}, max_attempts=5)

    done = await harness.wait_state(job.job_id, JobState.COMPLETED)

    assert done.result == {"succeeded_on_attempt": 3} and done.failures == 2
    kinds = events(harness, job.job_id)
    assert kinds.count("retry_scheduled") == 2 and kinds.count("started") == 3
    retry = next(e for e in harness.repo.events(job.job_id) if e["event_type"] == "retry_scheduled")
    assert (
        retry["detail"]["code"] == "database_unavailable"
        and retry["detail"]["retry_in_seconds"] > 0
    )


@scenario
async def test_a_permanent_failure_is_not_retried(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.fail", payload={"permanent": True}, blob=b"file", blob_sha256="x")

    failed = await harness.wait_state(job.job_id, JobState.FAILED)

    assert failed.attempt == 1 and failed.failures == 1 and failed.error["class"] == "permanent"
    assert "Reference: req-it-0001" in failed.error["message"]
    assert harness.repo.blob(job.job_id) == b"file"  # kept so that an admin can replay it


@scenario
async def test_retries_stop_when_the_budget_is_spent(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.fail", payload={"succeed_on_attempt": 99}, max_attempts=3)

    failed = await harness.wait_state(job.job_id, JobState.FAILED)

    assert failed.failures == 3 and events(harness, job.job_id).count("started") == 3


@scenario
async def test_an_admin_replay_runs_a_failed_job_again_and_it_can_succeed(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.fail", payload={"succeed_on_attempt": 4}, max_attempts=2)
    failed = await harness.wait_state(job.job_id, JobState.FAILED)
    assert failed.attempt == 2

    harness.repo.replay(job.job_id, tenant_id="org_it", actor="admin")

    done = await harness.wait_state(job.job_id, JobState.COMPLETED)
    # the replay gave a fresh budget: the one retry it needed (attempt 3 failed, attempt 4 succeeded) is all it spent
    assert done.failures == 1 and done.attempt >= 4 and "replayed" in events(harness, job.job_id)


# ── duplicate delivery ───────────────────────────────────────────────────────


@scenario
async def test_a_duplicate_message_does_not_run_the_job_twice(harness) -> None:
    await harness.start_relay()
    job = harness.create("test.effect", payload={"seconds": 0.3})
    # the broker (or a relay crash after publishing) delivers the same attempt three times
    from ai_engineer_lab.jobs.repository import (
        _outbox,
    )  # the same writer the repository itself uses

    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        for _ in range(2):
            _outbox(cur, job_id=job.job_id, job_type="test.effect", lane="ingest.fast", attempt=1,
                    correlation_id="req-it-0001")  # fmt: skip
    await harness.start_worker(["q.ingest.fast"], concurrency=3)

    await harness.wait_state(job.job_id, JobState.COMPLETED)
    await asyncio.sleep(1.5)  # let the other copies arrive and be dropped

    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT runs FROM async_test_effects WHERE job_id = %s", (job.job_id,))
        assert cur.fetchall() == [{"runs": 1}]  # the business effect happened exactly once
    assert events(harness, job.job_id).count("started") == 1


@scenario
async def test_an_unreadable_message_is_rejected_stored_and_does_not_block_the_queue(
    harness,
) -> None:
    relay = await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    await harness.wait_for(lambda: relay.published >= 0 and True, timeout=2, what="relay start")
    await asyncio.sleep(1.0)  # let the relay declare the topology
    connection = await aio_pika.connect_robust("amqp://it:it-only-password@127.0.0.1:25672/")
    async with connection:
        channel = await connection.channel()
        exchange = await channel.get_exchange("jobs")
        await exchange.publish(
            aio_pika.Message(b"{this is not json", delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
            routing_key="ingest.fast",
        )
    good = harness.create("test.echo")

    await harness.wait_state(good.job_id, JobState.COMPLETED)  # the poison message did not block it

    def stored():
        with harness.repo.database.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT reason, job_id, body FROM async_dead_letters")
            return cur.fetchall()

    rows = await harness.wait_for(stored, timeout=15, what="the dead letter to be recorded")
    assert (
        rows[0]["reason"] == "rejected"
        and rows[0]["job_id"] is None
        and "not json" in rows[0]["body"]
    )


@scenario
async def test_a_message_that_crashes_consumers_is_dead_lettered_and_fails_its_job(harness) -> None:
    """The delivery limit (a broker policy) turns a crash loop into a FAILED job instead of an endless one."""
    await harness.start_relay()
    job = harness.create("test.echo")
    async with httpx.AsyncClient(auth=AUTH, timeout=10) as client:
        for _ in range(50):  # wait until the relay has declared the queues
            if (await client.get(f"{API}/queues/%2F/q.ingest.fast")).status_code == 200:
                break
            await asyncio.sleep(0.2)
        await client.put(
            f"{API}/policies/%2F/it-work",
            json={
                "pattern": r"^q\.ingest\.",
                "apply-to": "queues",
                "definition": {"delivery-limit": 2},
            },
        )
    connection = await aio_pika.connect_robust("amqp://it:it-only-password@127.0.0.1:25672/")
    async with connection:
        channel = await connection.channel()
        await channel.set_qos(
            prefetch_count=1
        )  # the limit is only enforced with an explicit prefetch
        queue = await channel.get_queue("q.ingest.fast")
        seen = 0

        async def crash_on_it(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            nonlocal seen
            seen += 1
            await message.reject(requeue=True)  # what a consumer that dies mid-message amounts to

        await queue.consume(crash_on_it)
        failed = await harness.wait_state(job.job_id, JobState.FAILED, timeout=20)

    assert failed.error["code"] == "dead_lettered_delivery_limit"
    assert seen == 3  # the first delivery plus two redeliveries, then the broker gave up


# ── stopping, cancelling, limiting ───────────────────────────────────────────


@scenario
async def test_a_worker_that_shuts_down_hands_its_job_back_and_another_finishes_it(harness) -> None:
    await harness.start_relay()
    first = await harness.start_worker(["q.ingest.fast"], name="leaving")
    job = harness.create("test.sleep", payload={"seconds": 8})
    await harness.wait_state(job.job_id, JobState.RUNNING)

    first.stop()  # SIGTERM: the handler is asked to stop at its next checkpoint
    released = await harness.wait_state(job.job_id, JobState.RETRY_WAIT, timeout=10)

    assert released.failures == 0 and released.attempt == 2  # a clean hand-over spends no retry
    await harness.start_worker(["q.ingest.fast"], name="staying")
    done = await harness.wait_state(job.job_id, JobState.COMPLETED, timeout=20)
    assert done.attempt == 2 and "released" in events(harness, job.job_id)


@scenario
async def test_cancelling_a_running_job_stops_it_within_a_heartbeat(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.sleep", payload={"seconds": 60})
    await harness.wait_state(job.job_id, JobState.RUNNING)

    harness.repo.request_cancel(job.job_id, tenant_id="org_it", actor="tester")

    cancelled = await harness.wait_state(job.job_id, JobState.CANCELLED, timeout=6)
    assert cancelled.finished_at is not None
    seen = events(harness, job.job_id)
    # the handler may report its first stage between the request and the stop, so only the order is fixed
    assert seen.index("cancel_requested") < seen.index("cancelled") and seen[-1] == "cancelled"


@scenario
async def test_a_waiting_job_that_is_cancelled_never_runs(harness) -> None:
    await harness.start_relay()
    job = harness.create("test.effect")
    harness.repo.request_cancel(job.job_id, tenant_id="org_it", actor="tester")
    await harness.start_worker(["q.ingest.fast"])
    await asyncio.sleep(2)

    assert harness.repo.get_job(job.job_id).state is JobState.CANCELLED
    assert "started" not in events(harness, job.job_id)


@scenario
async def test_the_judge_lane_never_runs_two_jobs_at_once_even_with_two_workers(harness) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.eval.judge"], name="judge-1")
    await harness.start_worker(["q.eval.judge"], name="judge-2")
    jobs = [
        harness.create(
            "test.sleep", lane="eval.judge", payload={"seconds": 1.5}, idempotency_key=str(i)
        )
        for i in range(3)
    ]

    most = 0
    for _ in range(300):
        running = await asyncio.to_thread(harness.repo.running_in_lane, "eval.judge")
        most = max(most, running)
        if all(harness.repo.get_job(j.job_id).state is JobState.COMPLETED for j in jobs):
            break
        await asyncio.sleep(0.1)

    assert most == 1  # a hard cap, enforced in the database across worker processes
    assert all(harness.repo.get_job(j.job_id).state is JobState.COMPLETED for j in jobs)


# ── the broker pushing back, and losing things ───────────────────────────────


@scenario
async def test_a_full_queue_slows_the_relay_down_without_losing_or_failing_anything(
    harness,
) -> None:
    await harness.start_relay()
    async with httpx.AsyncClient(auth=AUTH, timeout=10) as client:
        await asyncio.sleep(1.0)  # the relay declares the queues
        await client.put(
            f"{API}/policies/%2F/it-work",
            json={
                "pattern": r"^q\.ingest\.fast$",
                "apply-to": "queues",
                "definition": {"max-length": 2},
            },
        )
    await asyncio.sleep(
        1.0
    )  # policies reach the queues asynchronously; publish only once it is in force
    jobs = [harness.create("test.echo", idempotency_key=str(i)) for i in range(6)]
    await asyncio.sleep(2.0)  # the queue holds 2; the rest are refused and kept in the outbox
    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        # not `stats()["outbox_pending"]`: refused rows are backed off, so they are not "due" at this instant
        cur.execute("SELECT count(*) AS n FROM async_outbox WHERE published_at IS NULL")
        assert cur.fetchone()["n"] >= 1

    await harness.start_worker(
        ["q.ingest.fast"]
    )  # drains the queue, so the relay can publish the rest

    for job in jobs:
        await harness.wait_state(job.job_id, JobState.COMPLETED, timeout=40)
    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM async_outbox WHERE attempts > 0")
        assert (
            cur.fetchone()["n"] == 0
        )  # backpressure is not a fault: it was never counted as a failure


@scenario
async def test_a_deleted_queue_is_declared_again_and_the_job_still_runs(harness) -> None:
    await harness.start_relay()
    await asyncio.sleep(1.0)
    async with httpx.AsyncClient(auth=AUTH, timeout=10) as client:
        assert (await client.delete(f"{API}/queues/%2F/q.ingest.fast")).status_code in (200, 204)
    job = harness.create(
        "test.echo"
    )  # nothing is bound to the routing key any more: the publish is returned
    await harness.start_worker(["q.ingest.fast"])

    await harness.wait_state(job.job_id, JobState.COMPLETED, timeout=30)


@scenario
async def test_a_message_the_broker_lost_is_sent_again_by_the_reconciler(harness) -> None:
    relay = await harness.start_relay()
    job = harness.create("test.echo")
    await harness.wait_state(job.job_id, JobState.QUEUED)  # the broker confirmed it
    async with httpx.AsyncClient(
        auth=AUTH, timeout=10
    ) as client:  # ...and then it vanished (a purge, a wipe)
        await client.delete(f"{API}/queues/%2F/q.ingest.fast/contents")
    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE async_jobs SET queued_at = now() - interval '1 hour'"
        )  # it has waited a long time
    await harness.start_worker(["q.ingest.fast"])

    await harness.wait_state(job.job_id, JobState.COMPLETED, timeout=40)

    assert "republished" in events(harness, job.job_id) and relay is not None


@scenario
async def test_a_job_its_worker_abandoned_without_recording_is_rescued_and_not_renewed_for_ever(
    harness,
) -> None:
    """The worker believes it lost a job (here: the handler says so) and stops, but nothing marked the row, so it
    is still RUNNING and locked by that worker. While the worker is busy with *other* work its heartbeat runs, and
    it must not drag the abandoned job along: that job's lease runs out, the reconciler retries it, and it
    finishes. (Renewing everything a worker has locked left such a job stuck for ever.)"""
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"], concurrency=2)
    busy = harness.create(
        "test.sleep", payload={"seconds": 30}
    )  # keeps the worker's heartbeat running
    await harness.wait_state(busy.job_id, JobState.RUNNING)
    job = harness.create(
        "test.lose_lease", payload={"succeed_on_attempt": 2}, idempotency_key="abandoned"
    )

    done = await harness.wait_state(job.job_id, JobState.COMPLETED, timeout=40)

    assert done.attempt == 2 and done.failures == 1
    assert "retry_scheduled" in events(harness, job.job_id)
    assert harness.repo.get_job(busy.job_id).state is JobState.RUNNING, (
        "the other job was never disturbed"
    )
    harness.repo.request_cancel(busy.job_id, tenant_id="org_it", actor="tester")


@scenario
async def test_a_job_whose_worker_stops_heartbeating_is_taken_over(harness) -> None:
    """The in-process version of a crashed worker: its lease is allowed to run out while it is still 'alive'."""
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"], name="stalled")
    job = harness.create("test.sleep", payload={"seconds": 12})
    await harness.wait_state(job.job_id, JobState.RUNNING)
    stalled = harness.workers[0]
    harness.hang(stalled)
    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE async_jobs SET lease_expires_at = now() - interval '1 second' WHERE state = 'RUNNING'"
        )
    await harness.start_worker(["q.ingest.fast"], name="rescuer")

    done = await harness.wait_state(job.job_id, JobState.COMPLETED, timeout=40)

    kinds = events(harness, job.job_id)
    assert "retry_scheduled" in kinds and done.attempt >= 2
    assert (
        next(e for e in reversed(harness.repo.events(job.job_id)) if e["event_type"] == "started")[
            "actor"
        ]
        == "rescuer"
    )
