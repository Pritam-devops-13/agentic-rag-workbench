"""The job repository on a real PostgreSQL: races, fencing, retries, recovery.

Each test runs in its own scratch schema (see conftest.py), so nothing touches real data.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from ai_engineer_lab.jobs.audit import audit
from ai_engineer_lab.jobs.errors import BlobExpired, PermanentError, TransientError
from ai_engineer_lab.jobs.migrations import (
    MIGRATIONS,
    Migration,
    MigrationChecksumError,
    apply_migrations,
)
from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.integration

TENANT = "org_A"


def new_job(repo, **overrides):
    args = {
        "tenant_id": TENANT,
        "job_type": "ingest.document",
        "lane": "ingest.fast",
        "created_by": "alice",
        "payload": {"filename": "a.pdf"},
        "blob": b"%PDF-1.4 fake",
        "blob_sha256": "abc",
        "correlation_id": "req-1234567",
        **overrides,
    }
    return repo.create_job(**args)


def sql(database, query, *params):
    with database.connection() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall() if cur.description else None


def run_to_running(repo, job, worker="w1", lease=60.0):
    claimed = repo.claim(job.job_id, job.attempt, worker, lease_seconds=lease)
    assert claimed is not None
    return claimed


# ── migrations ───────────────────────────────────────────────────────────────


def test_migrations_are_idempotent(jobs_conninfo) -> None:
    assert apply_migrations(jobs_conninfo) == []  # the fixture already applied them


def test_many_processes_migrating_at_once_end_with_one_correct_schema(
    jobs_conninfo, it_postgres
) -> None:
    from psycopg.conninfo import make_conninfo

    schema = "jobs_it_concurrent"
    with psycopg.connect(it_postgres, autocommit=True) as admin:
        admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.execute(f'CREATE SCHEMA "{schema}"')
        conninfo = make_conninfo(it_postgres, options=f"-c search_path={schema}")
        try:
            with ThreadPoolExecutor(6) as pool:
                results = list(pool.map(lambda _: apply_migrations(conninfo), range(6)))
            assert sorted(v for applied in results for v in applied) == [
                m.version for m in MIGRATIONS
            ]  # each applied exactly once
        finally:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


def test_an_edited_migration_is_refused(jobs_conninfo) -> None:
    tampered = (Migration(1, MIGRATIONS[0].name, MIGRATIONS[0].sql + "\n-- edited"),)

    with pytest.raises(MigrationChecksumError):
        apply_migrations(jobs_conninfo, migrations=tampered)


# ── creating ─────────────────────────────────────────────────────────────────


def test_creating_a_job_writes_job_file_event_and_message_together(repo, database) -> None:
    created = new_job(repo)

    assert created.created and created.job.state is JobState.PENDING and created.job.attempt == 1
    assert repo.blob(created.job.job_id) == b"%PDF-1.4 fake"
    assert [e["event_type"] for e in repo.events(created.job.job_id)] == ["created"]
    [row] = sql(
        database,
        "SELECT routing_key, body, published_at FROM async_outbox WHERE job_id = %s",
        created.job.job_id,
    )
    assert row["routing_key"] == "ingest.fast" and row["published_at"] is None
    assert row["body"]["job_id"] == created.job.job_id and row["body"]["attempt"] == 1
    assert audit(database, grace_seconds=0) == []


def test_a_repeated_upload_returns_the_job_already_in_flight(repo, database) -> None:
    first = new_job(repo, idempotency_key="sha-1")
    second = new_job(repo, idempotency_key="sha-1")

    assert not second.created and second.job.job_id == first.job.job_id
    assert sql(database, "SELECT count(*) AS n FROM async_jobs")[0]["n"] == 1
    assert sql(database, "SELECT count(*) AS n FROM async_outbox")[0]["n"] == 1  # no second message


def test_the_same_content_from_another_user_is_a_separate_job(repo) -> None:
    a = new_job(repo, idempotency_key="sha-1", created_by="alice")
    b = new_job(repo, idempotency_key="sha-1", created_by="bob")

    assert a.job.job_id != b.job.job_id and b.created


def test_the_same_content_in_another_organization_is_a_separate_job(repo) -> None:
    a = new_job(repo, idempotency_key="sha-1", tenant_id="org_A")
    b = new_job(repo, idempotency_key="sha-1", tenant_id="org_B")

    assert a.job.job_id != b.job.job_id


def test_after_a_failure_the_same_upload_creates_a_new_job(repo) -> None:
    first = new_job(repo, idempotency_key="sha-1")
    run_to_running(repo, first.job)
    repo.fail_or_retry(
        first.job.job_id, 1, PermanentError("document_unreadable", "bad"), delay_seconds=0
    )

    again = new_job(repo, idempotency_key="sha-1")

    assert again.created and again.job.job_id != first.job.job_id


def test_concurrent_identical_uploads_make_exactly_one_job(repo, database) -> None:
    barrier = threading.Barrier(8)

    def upload(_):
        barrier.wait()
        return new_job(repo, idempotency_key="same")

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(upload, range(8)))

    assert sum(r.created for r in results) == 1
    assert len({r.job.job_id for r in results}) == 1
    assert sql(database, "SELECT count(*) AS n FROM async_jobs")[0]["n"] == 1


def test_a_job_of_another_organization_is_not_found(repo) -> None:
    job = new_job(repo, tenant_id="org_A").job

    assert repo.get_job(job.job_id, tenant_id="org_A") is not None
    assert repo.get_job(job.job_id, tenant_id="org_B") is None
    assert repo.list_jobs(tenant_id="org_B") == []
    assert repo.request_cancel(job.job_id, tenant_id="org_B", actor="mallory") is None
    assert repo.replay(job.job_id, tenant_id="org_B", actor="mallory") is None


# ── claiming ─────────────────────────────────────────────────────────────────


def test_exactly_one_of_many_workers_wins_the_claim(repo) -> None:
    job = new_job(repo).job
    barrier = threading.Barrier(10)

    def claim(i):
        barrier.wait()
        return repo.claim(job.job_id, 1, f"worker-{i}", lease_seconds=30)

    with ThreadPoolExecutor(10) as pool:
        winners = [r for r in pool.map(claim, range(10)) if r is not None]

    assert len(winners) == 1 and winners[0].state is JobState.RUNNING
    assert winners[0].queue_wait_seconds is not None


def test_a_message_of_an_older_attempt_is_dropped(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)
    repo.release(job.job_id, 1, actor="w1")  # attempt 1 is over; attempt 2 is now due

    assert (
        repo.claim(job.job_id, 1, "w2", lease_seconds=30) is None
    )  # the stale duplicate of attempt 1
    assert repo.claim(job.job_id, 2, "w2", lease_seconds=30) is not None


def test_a_cancelled_or_finished_job_cannot_be_claimed(repo) -> None:
    cancelled = new_job(repo).job
    repo.request_cancel(cancelled.job_id, tenant_id=TENANT, actor="alice")
    done = new_job(repo, blob=None).job
    run_to_running(repo, done)
    repo.complete(done.job_id, 1, {"ok": True})

    assert repo.claim(cancelled.job_id, 1, "w", lease_seconds=30) is None
    assert repo.claim(done.job_id, 1, "w", lease_seconds=30) is None


def test_a_worker_can_claim_before_the_relay_confirms_the_publish(repo, database) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)  # state is still PENDING in the row the relay will look at

    [row] = repo_outbox(database)
    from ai_engineer_lab.jobs.repository import OutboxRow

    repo.mark_published(
        OutboxRow(
            row["id"],
            str(row["message_id"]),
            job.job_id,
            "jobs",
            "ingest.fast",
            row["body"],
            row["headers"],
            0,
        )
    )

    assert (
        repo.get_job(job.job_id).state is JobState.RUNNING
    )  # the relay's confirmation did not undo the claim


def repo_outbox(database):
    return sql(database, "SELECT * FROM async_outbox ORDER BY id")


def test_a_job_past_its_deadline_is_not_started_and_is_failed(repo, database) -> None:
    job = new_job(repo, deadline_seconds=0.001).job
    import time

    time.sleep(0.05)

    assert repo.claim(job.job_id, 1, "w", lease_seconds=30) is None
    assert repo.fail_expired() == 1
    failed = repo.get_job(job.job_id)
    assert failed.state is JobState.FAILED and failed.error["code"] == "deadline_exceeded"
    assert audit(database, grace_seconds=0) == []


# ── the state machine, enforced by the database itself ───────────────────────


@pytest.mark.parametrize(
    ("from_state", "to_state"),
    [
        ("COMPLETED", "RUNNING"),
        ("COMPLETED", "FAILED"),
        ("CANCELLED", "PENDING"),
        ("PENDING", "COMPLETED"),
        ("FAILED", "RUNNING"),
    ],
)
def test_an_illegal_transition_is_rejected_even_for_hand_written_sql(
    repo, database, from_state, to_state
) -> None:
    job = new_job(repo).job
    with database.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SET session_replication_role = replica"
        )  # skip the trigger only to build the starting state
        cur.execute("UPDATE async_jobs SET state = %s WHERE job_id = %s", (from_state, job.job_id))
        cur.execute("SET session_replication_role = origin")

    with pytest.raises(psycopg.errors.CheckViolation, match="invalid job transition"):
        sql(database, "UPDATE async_jobs SET state = %s WHERE job_id = %s", to_state, job.job_id)


# ── finishing, failing, retrying ─────────────────────────────────────────────


def test_completing_deletes_the_file_and_records_the_result(repo, database) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)

    assert repo.complete(job.job_id, 1, {"document_id": "d1"})

    done = repo.get_job(job.job_id)
    assert (
        done.state is JobState.COMPLETED
        and done.result == {"document_id": "d1"}
        and not done.has_blob
    )
    assert repo.blob(job.job_id) is None
    assert done.progress["percent"] == 100
    assert audit(database, grace_seconds=0) == []


def test_a_late_result_from_a_replaced_attempt_is_discarded(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job, worker="slow")
    sql_expire = "UPDATE async_jobs SET lease_expires_at = now() - interval '1 minute'"
    with repo._db.connection() as conn, conn.cursor() as cur:
        cur.execute(sql_expire)
    assert repo.expire_leases() == [(job.job_id, JobState.RETRY_WAIT)]

    assert (
        repo.complete(job.job_id, 1, {"late": True}) is False
    )  # the old attempt no longer owns the job
    assert repo.set_progress(job.job_id, 1, {"x": 1}) is False
    assert repo.get_job(job.job_id).state is JobState.RETRY_WAIT


def test_a_transient_failure_schedules_a_retry_with_a_delay(repo, database) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)

    state = repo.fail_or_retry(
        job.job_id, 1, TransientError("database_unavailable", "down"), delay_seconds=40
    )

    assert state is JobState.RETRY_WAIT
    retrying = repo.get_job(job.job_id)
    assert retrying.attempt == 2 and retrying.failures == 1 and retrying.next_run_at is not None
    [first, second] = repo_outbox(database)
    # the first message was never needed (the worker claimed the job before the relay sent it); the second is the retry
    assert first["last_error"] == "claimed before it was sent" and second["published_at"] is None
    assert second["body"]["attempt"] == 2
    delay = sql(
        database,
        "SELECT extract(epoch FROM (available_at - now())) AS s FROM async_outbox WHERE id = %s",
        second["id"],
    )[0]["s"]
    assert 30 < delay <= 40  # not due yet, so the relay will not send it early
    assert retrying.blob is None if hasattr(retrying, "blob") else True
    assert repo.blob(job.job_id) is not None  # still needed by the next attempt


def test_a_permanent_failure_ends_the_job_at_once_and_keeps_the_file_for_replay(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)

    state = repo.fail_or_retry(
        job.job_id, 1, PermanentError("document_unreadable", "Damaged."), delay_seconds=0
    )

    failed = repo.get_job(job.job_id)
    assert state is JobState.FAILED and failed.error["class"] == "permanent"
    assert (
        "Reference: req-1234567" in failed.error["message"]
    )  # the user gets something to quote, not internals
    assert repo.blob(job.job_id) is not None


def test_retries_stop_when_the_budget_is_spent(repo) -> None:
    job = new_job(repo, max_attempts=3).job
    states = []
    for _ in range(3):
        current = repo.get_job(job.job_id)
        run_to_running(repo, current)  # claim the attempt that is due now
        states.append(
            repo.fail_or_retry(
                job.job_id, current.attempt, TransientError("x", "y"), delay_seconds=0
            )
        )

    assert states == [JobState.RETRY_WAIT, JobState.RETRY_WAIT, JobState.FAILED]
    assert repo.get_job(job.job_id).failures == 3


def test_a_failure_that_is_not_counted_retries_without_touching_the_budget(repo) -> None:
    """A busy model (jobs/errors.py ``spends_attempt``): the job goes back to RETRY_WAIT with the next attempt scheduled,
    however often it happens, and the whole budget is still there for a real failure."""
    job = new_job(repo, max_attempts=2).job
    busy = TransientError("provider_busy", "busy", retry_after=5, spends_attempt=False)
    for _ in range(5):  # more retries than the budget allows
        current = repo.get_job(job.job_id)
        run_to_running(repo, current)
        state = repo.fail_or_retry(
            job.job_id, current.attempt, busy, delay_seconds=0, count_failure=False
        )
        assert state is JobState.RETRY_WAIT

    waited = repo.get_job(job.job_id)
    assert waited.failures == 0 and waited.attempt == 6
    assert waited.error["code"] == "provider_busy"  # what a person asking about the job is told

    run_to_running(repo, waited)
    counted = repo.fail_or_retry(
        job.job_id, waited.attempt, TransientError("x", "y"), delay_seconds=0
    )
    assert counted is JobState.RETRY_WAIT and repo.get_job(job.job_id).failures == 1


def test_a_clean_shutdown_hands_the_job_back_without_spending_a_retry(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)

    assert repo.release(job.job_id, 1, actor="w1")

    released = repo.get_job(job.job_id)
    assert (
        released.state is JobState.RETRY_WAIT and released.attempt == 2 and released.failures == 0
    )


# ── the relay's side ─────────────────────────────────────────────────────────


def test_two_relays_never_take_the_same_message(repo) -> None:
    for i in range(20):
        new_job(repo, idempotency_key=f"k{i}")
    barrier = threading.Barrier(2)

    def relay(_):
        barrier.wait()
        return [r.id for r in repo.claim_outbox(20, lock_seconds=30)]

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(relay, range(2))

    assert not set(first) & set(second)
    assert len(set(first) | set(second)) == 20


def test_publishing_moves_the_job_to_queued_and_records_it(repo, database) -> None:
    job = new_job(repo).job
    [row] = repo.claim_outbox(10)

    repo.mark_published(row)

    assert repo.get_job(job.job_id).state is JobState.QUEUED
    assert [e["event_type"] for e in repo.events(job.job_id)] == ["created", "queued"]
    assert repo.claim_outbox(10) == []  # a published message is never taken again


def test_a_failed_publish_is_retried_later_and_backpressure_is_not_a_fault(repo, database) -> None:
    new_job(repo)
    [row] = repo.claim_outbox(10)

    repo.outbox_failed(row, "queue full", delay_seconds=60, count=False)

    assert repo.claim_outbox(10) == []  # not due for a minute
    [stored] = repo_outbox(database)
    assert stored["attempts"] == 0 and stored["last_error"] == "queue full"
    repo.outbox_failed(row, "connection refused", delay_seconds=0, count=True)
    assert repo_outbox(database)[0]["attempts"] == 1


def test_a_crashed_relays_lock_expires_so_another_relay_takes_over(repo, database) -> None:
    new_job(repo)
    assert len(repo.claim_outbox(10, lock_seconds=30)) == 1
    assert repo.claim_outbox(10) == []  # locked by the first relay

    sql(database, "UPDATE async_outbox SET locked_until = now() - interval '1 second'")

    assert len(repo.claim_outbox(10)) == 1


# ── cancelling ───────────────────────────────────────────────────────────────


def test_cancelling_a_waiting_job_is_immediate_and_closes_its_message(repo, database) -> None:
    job = new_job(repo).job

    cancelled = repo.request_cancel(job.job_id, tenant_id=TENANT, actor="alice")

    assert cancelled.state is JobState.CANCELLED
    assert repo.blob(job.job_id) is None
    assert repo.claim_outbox(10) == []  # the relay will not send it
    assert audit(database, grace_seconds=0) == []


def test_cancelling_a_running_job_asks_it_to_stop_and_it_confirms(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job, worker="w1")

    asked = repo.request_cancel(job.job_id, tenant_id=TENANT, actor="alice")

    assert asked.state is JobState.RUNNING and asked.cancel_requested
    assert (
        repo.heartbeat("w1", lease_seconds=30, job_ids=[job.job_id])[job.job_id]["cancel_requested"]
        is True
    )
    assert repo.confirm_cancelled(job.job_id, 1, actor="w1")
    assert repo.get_job(job.job_id).state is JobState.CANCELLED


def test_a_job_that_finishes_before_it_sees_the_cancel_stays_completed(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)
    repo.request_cancel(job.job_id, tenant_id=TENANT, actor="alice")

    assert repo.complete(
        job.job_id, 1, {"ok": True}
    )  # the compare-and-set decides: it finished first
    assert (
        repo.request_cancel(job.job_id, tenant_id=TENANT, actor="alice").state is JobState.COMPLETED
    )
    assert repo.confirm_cancelled(job.job_id, 1) is False


def test_the_heartbeat_extends_only_this_workers_jobs(repo) -> None:
    mine, theirs = new_job(repo, idempotency_key="a").job, new_job(repo, idempotency_key="b").job
    run_to_running(repo, mine, worker="w1")
    run_to_running(repo, theirs, worker="w2")

    renewed = repo.heartbeat("w1", lease_seconds=60, job_ids=[mine.job_id, theirs.job_id])

    assert set(renewed) == {mine.job_id}, "naming another worker's job does not renew it"


def test_the_heartbeat_renews_only_the_jobs_it_is_told_the_worker_is_running(
    repo, database
) -> None:
    """A job whose handler quit without recording an outcome is still locked by its worker in the database. If the
    heartbeat renewed everything the worker has locked, that job would keep its lease for ever and never be rescued."""
    running, abandoned = (
        new_job(repo, idempotency_key="a").job,
        new_job(repo, idempotency_key="b").job,
    )
    run_to_running(repo, running, worker="w1")
    run_to_running(repo, abandoned, worker="w1")
    expire_lease(database)

    renewed = repo.heartbeat("w1", lease_seconds=60, job_ids=[running.job_id])

    assert set(renewed) == {running.job_id}
    assert repo.expire_leases() == [(abandoned.job_id, JobState.RETRY_WAIT)], (
        "the abandoned job is taken over"
    )
    assert repo.get_job(running.job_id).state is JobState.RUNNING


def test_a_heartbeat_with_nothing_to_renew_does_not_touch_the_database(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job, worker="w1")
    before = repo.get_job(job.job_id).lease_expires_at

    assert repo.heartbeat("w1", lease_seconds=60, job_ids=[]) == {}
    assert repo.get_job(job.job_id).lease_expires_at == before


def _blocked_behind(
    holder_sql: str, holder_params: tuple, operation, probe_sql: str, probe_params: tuple, database
):
    """Hold a row lock in one transaction, start ``operation`` in a thread so that it blocks on that row, then ask
    (without waiting) whether ``operation`` has *already* locked another row. Returns True if that row is free."""
    import time

    from psycopg import errors

    outcome: list[object] = []
    with database.connection() as holder, holder.cursor() as cur:
        cur.execute(holder_sql, holder_params)
        worker = threading.Thread(target=lambda: outcome.append(operation()))
        worker.start()
        time.sleep(1.0)  # long enough for it to reach the row it is blocked on
        assert worker.is_alive(), "the operation should be waiting for the lock this test holds"
        with database.connection() as probe, probe.cursor() as pcur:
            try:
                pcur.execute(probe_sql, probe_params)
                free = True
            except errors.LockNotAvailable:
                free = False
    worker.join(30)  # the holder's transaction ended, so it can finish
    assert not worker.is_alive()
    return free


def test_confirming_a_dispatch_takes_the_job_row_before_its_message_row(repo, database) -> None:
    """Every path locks a job's row first and its dispatch message second: a worker's claim updates the job and then
    closes the message. The relay's confirmation once did the opposite, so when both met on one job PostgreSQL
    aborted one of them with a deadlock, and when it was the relay, dispatch stopped for its whole back-off."""
    job = new_job(repo).job
    (row,) = repo.claim_outbox(10)

    message_row_is_free = _blocked_behind(
        "SELECT 1 FROM async_jobs WHERE job_id = %s FOR UPDATE",
        (job.job_id,),
        lambda: repo.mark_published(row),
        "SELECT 1 FROM async_outbox WHERE id = %s FOR UPDATE NOWAIT",
        (row.id,),
        database,
    )

    assert message_row_is_free, "mark_published locked the message row before the job row"


def test_a_claim_takes_the_job_row_before_the_message_row(repo, database) -> None:
    """The other half of the same ordering contract (see the test above)."""
    job = new_job(repo).job
    (row,) = repo.claim_outbox(10)

    job_row_is_free = _blocked_behind(
        "SELECT 1 FROM async_outbox WHERE id = %s FOR UPDATE",
        (row.id,),
        lambda: repo.claim(job.job_id, 1, "w1", lease_seconds=60, lane_limit=None),
        "SELECT 1 FROM async_jobs WHERE job_id = %s FOR UPDATE NOWAIT",
        (job.job_id,),
        database,
    )

    assert not job_row_is_free, "a claim must lock the job row first, then close the message"


# ── replay ───────────────────────────────────────────────────────────────────


def fail(repo, job):
    run_to_running(repo, job)
    repo.fail_or_retry(
        job.job_id, job.attempt, PermanentError("document_unreadable", "bad"), delay_seconds=0
    )


def test_an_admin_can_replay_a_failed_job_with_a_fresh_budget(repo) -> None:
    job = new_job(repo).job
    fail(repo, job)

    replayed = repo.replay(job.job_id, tenant_id=TENANT, actor="admin")

    assert replayed.state is JobState.PENDING and replayed.attempt == 2 and replayed.failures == 0
    assert replayed.error is None
    [message] = repo.claim_outbox(
        10
    )  # only the replay's message: the original one was closed when it was claimed
    assert message.body["attempt"] == 2
    assert repo.claim(job.job_id, 2, "w", lease_seconds=30) is not None


def test_only_failed_jobs_can_be_replayed(repo) -> None:
    job = new_job(repo).job

    assert repo.replay(job.job_id, tenant_id=TENANT, actor="admin") is None


def test_replay_needs_the_file_and_says_so_when_it_has_expired(repo, database) -> None:
    job = new_job(repo).job
    fail(repo, job)
    sql(database, "UPDATE async_jobs SET finished_at = now() - interval '30 days'")

    assert repo.purge(failed_blob_days=7, outbox_days=1)["blobs"] == 1

    with pytest.raises(BlobExpired):
        repo.replay(job.job_id, tenant_id=TENANT, actor="admin")


# ── reconciliation ───────────────────────────────────────────────────────────


def expire_lease(database):
    sql(
        database,
        "UPDATE async_jobs SET lease_expires_at = now() - interval '1 minute' WHERE state = 'RUNNING'",
    )


def test_a_job_whose_worker_died_is_retried_and_the_dead_workers_late_write_is_fenced(
    repo, database
) -> None:
    job = new_job(repo).job
    run_to_running(repo, job, worker="dead")
    expire_lease(database)

    assert repo.expire_leases() == [(job.job_id, JobState.RETRY_WAIT)]

    retried = repo.get_job(job.job_id)
    assert retried.attempt == 2 and retried.failures == 1 and retried.locked_by is None
    assert (
        repo.heartbeat("dead", lease_seconds=60, job_ids=[job.job_id]) == {}
    )  # it no longer owns anything
    assert audit(database, grace_seconds=0) == []


def test_a_job_that_keeps_killing_its_workers_eventually_fails(repo, database) -> None:
    job = new_job(repo, max_attempts=2).job
    for _ in range(2):
        current = repo.get_job(job.job_id)
        run_to_running(repo, current)
        expire_lease(database)
        repo.expire_leases()

    failed = repo.get_job(job.job_id)
    assert failed.state is JobState.FAILED and failed.error["code"] == "lease_expired"


def test_a_cancel_requested_job_whose_worker_died_is_cancelled(repo, database) -> None:
    job = new_job(repo).job
    run_to_running(repo, job)
    repo.request_cancel(job.job_id, tenant_id=TENANT, actor="alice")
    expire_lease(database)

    assert repo.expire_leases() == [(job.job_id, JobState.CANCELLED)]


def test_a_lease_that_is_still_valid_is_left_alone(repo) -> None:
    job = new_job(repo).job
    run_to_running(repo, job, lease=300)

    assert repo.expire_leases() == []
    assert repo.get_job(job.job_id).state is JobState.RUNNING


def test_a_lost_message_is_sent_again_but_not_while_one_is_on_its_way(repo, database) -> None:
    job = new_job(repo).job
    [row] = repo.claim_outbox(10)
    repo.mark_published(row)  # QUEUED, and the broker now loses the message
    sql(database, "UPDATE async_jobs SET queued_at = now() - interval '10 minutes'")

    assert repo.republish_stale(older_than_seconds=300) == 1
    assert (
        repo.republish_stale(older_than_seconds=300) == 0
    )  # a republished message is already pending
    [pending] = repo.claim_outbox(10)
    assert (
        pending.body["job_id"] == job.job_id and pending.body["attempt"] == 1
    )  # same attempt: duplicates are harmless


def test_a_recent_queue_wait_is_not_a_lost_message(repo, database) -> None:
    new_job(repo)
    [row] = repo.claim_outbox(10)
    repo.mark_published(row)

    assert repo.republish_stale(older_than_seconds=300) == 0


# ── dead letters ─────────────────────────────────────────────────────────────


def dead(repo, job_id, attempt, reason="delivery_limit"):
    return repo.record_dead_letter(
        job_id=job_id, attempt=attempt, reason=reason, queue="q.ingest.fast", routing_key="ingest.fast",
        headers={"x-death": [{"reason": reason}]}, body=b"{}",
    )  # fmt: skip


def test_a_dead_letter_fails_the_job_it_belongs_to(repo) -> None:
    job = new_job(repo).job
    [row] = repo.claim_outbox(10)
    repo.mark_published(row)

    assert dead(repo, job.job_id, 1) == "job_failed"

    failed = repo.get_job(job.job_id)
    assert (
        failed.state is JobState.FAILED and failed.error["code"] == "dead_lettered_delivery_limit"
    )


def test_a_stale_dead_letter_does_not_fail_a_job_that_was_replayed_since(repo) -> None:
    job = new_job(repo).job
    fail(repo, job)
    repo.replay(job.job_id, tenant_id=TENANT, actor="admin")  # now attempt 2, PENDING

    assert dead(repo, job.job_id, 1) == "job_already_moved_on"
    assert repo.get_job(job.job_id).state is JobState.PENDING


def test_a_dead_letter_for_a_finished_job_changes_nothing(repo) -> None:
    job = new_job(repo, blob=None).job
    run_to_running(repo, job)
    repo.complete(job.job_id, 1, {})

    assert dead(repo, job.job_id, 1) == "job_already_moved_on"
    assert repo.get_job(job.job_id).state is JobState.COMPLETED


def test_unparseable_dead_letters_are_kept_for_inspection(repo, database) -> None:
    assert dead(repo, None, None, reason="rejected") == "stored"
    assert dead(repo, "not-a-uuid", 3, reason="rejected") == "stored"

    assert sql(database, "SELECT count(*) AS n FROM async_dead_letters")[0]["n"] == 2


# ── observation ──────────────────────────────────────────────────────────────


def test_stats_report_states_the_outbox_and_stalls(repo, database) -> None:
    new_job(repo, idempotency_key="a")
    running = new_job(repo, idempotency_key="b").job
    run_to_running(repo, running)
    sql(
        database,
        "UPDATE async_jobs SET updated_at = now() - interval '1 hour' WHERE state = 'RUNNING'",
    )

    stats = repo.stats(stall_seconds=300)

    assert {(state, n) for state, _lane, n in stats["by_state"]} == {("PENDING", 1), ("RUNNING", 1)}
    # one message is still waiting; the running job's was closed when its worker claimed it
    assert stats["outbox_pending"] == 1 and stats["stalled"] == 1


def test_the_auditor_catches_a_job_that_was_lost(repo, database) -> None:
    job = new_job(repo).job
    sql(
        database, "UPDATE async_outbox SET published_at = now()"
    )  # the message vanished, the job stayed PENDING
    sql(database, "UPDATE async_jobs SET created_at = now() - interval '10 minutes'")

    problems = audit(database, grace_seconds=60)

    assert any(job.job_id in p and "lost job" in p for p in problems)
