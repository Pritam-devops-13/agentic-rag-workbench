"""The messaging runtime with fakes in place of RabbitMQ and PostgreSQL: decisions, not plumbing."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace
from typing import Any

import aio_pika
import pytest
from aio_pika.exceptions import AMQPConnectionError, DeliveryError, PublishError
from pydantic import SecretStr

from ai_engineer_lab.clients.provider_limits import ProviderBusy
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.graphs.hitl_retention import ExpiryReport
from ai_engineer_lab.jobs.context import JobContext, ShutdownRequested
from ai_engineer_lab.jobs.envelope import dispatch_body
from ai_engineer_lab.jobs.errors import (
    JobCancelled,
    LeaseLost,
    PermanentError,
    TransientError,
)
from ai_engineer_lab.jobs.registry import _HANDLERS, register
from ai_engineer_lab.jobs.repository import Job, LaneBusy, OutboxRow
from ai_engineer_lab.jobs.states import JobState
from ai_engineer_lab.messaging import topology
from ai_engineer_lab.messaging.connection import connection_options
from ai_engineer_lab.messaging.dlq import DeadLetterRecorder, death_reason, describe
from ai_engineer_lab.messaging.publisher import JobPublisher, PublishOutcome
from ai_engineer_lab.messaging.relay import Relay
from ai_engineer_lab.messaging.worker import Worker

pytestmark = pytest.mark.unit

JOB_ID = "11111111-1111-1111-1111-111111111111"


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, auth_enabled=False, **overrides)


def run(coro):
    return asyncio.run(coro)


# ── topology ─────────────────────────────────────────────────────────────────


def test_every_work_queue_is_a_quorum_queue_that_dead_letters_with_backpressure() -> None:
    args = topology.work_queue_arguments()

    assert args["x-queue-type"] == "quorum"
    assert args["x-dead-letter-exchange"] == "jobs.dlx"
    assert args["x-dead-letter-strategy"] == "at-least-once"
    assert args["x-overflow"] == "reject-publish"


def test_tunable_limits_are_policies_not_queue_arguments() -> None:
    # An argument cannot change once the queue exists; a policy can. Only fixed behaviour is an argument.
    args = topology.work_queue_arguments()

    for tunable in ("x-delivery-limit", "x-message-ttl", "x-max-length"):
        assert tunable not in args
    assert {"delivery-limit", "message-ttl", "max-length"} <= set(topology.WORK_POLICY)


def test_the_dead_letter_queue_keeps_messages_for_a_while_and_never_blocks() -> None:
    assert topology.DEAD_POLICY["overflow"] == "drop-head"
    assert topology.DEAD_POLICY["message-ttl"] > topology.WORK_POLICY["message-ttl"]
    assert "x-dead-letter-exchange" not in topology.dead_queue_arguments()  # no loop


# ── connection settings ──────────────────────────────────────────────────────


def test_connection_options_use_the_roles_credentials_and_vhost() -> None:
    options = connection_options(
        settings(
            rabbitmq_host="rabbitmq", rabbitmq_user="worker", rabbitmq_password=SecretStr("s3cret")
        )
    )

    assert (options["host"], options["login"], options["password"]) == (
        "rabbitmq",
        "worker",
        "s3cret",
    )
    assert options["virtualhost"] == "/ai-lab" and "ssl" not in options
    assert options["heartbeat"] == 30


def test_tls_is_switched_on_by_configuration() -> None:
    options = connection_options(settings(rabbitmq_user="w", rabbitmq_tls=True))

    assert options["ssl"] is True and options["ssl_context"].check_hostname is True


def test_the_password_never_appears_in_the_settings_repr() -> None:
    assert "s3cret" not in repr(settings(rabbitmq_password=SecretStr("s3cret")))


# ── dead letters ─────────────────────────────────────────────────────────────


def test_the_reason_comes_from_the_brokers_death_headers() -> None:
    assert death_reason({"x-first-death-reason": "delivery_limit"}) == "delivery_limit"
    assert death_reason({"x-death": [{"reason": "expired"}]}) == "expired"
    assert death_reason({}) == "unknown"


def test_a_dead_message_is_identified_even_when_it_is_odd() -> None:
    good = json.dumps(
        dispatch_body(job_id=JOB_ID, job_type="t", attempt=3, correlation_id=None)
    ).encode()
    future = json.dumps({"job_id": JOB_ID, "attempt": 2, "schema_version": 9}).encode()

    assert describe(good)[:2] == (JOB_ID, 3)
    assert describe(future) == (JOB_ID, 2, "unsupported_schema")
    assert describe(b"garbage") == (None, None, "malformed")


class RecordingRepo:
    """Stands in for JobRepository: records calls, can be told to fail."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.fail_with: Exception | None = None
        self.claim_result: Job | None = None
        self.claim_raises: Exception | None = None
        self.outcome_state: Any = True

    def __getattr__(self, name: str):
        def method(*args: Any, **kwargs: Any):
            self.calls.append((name, args, kwargs))
            if name == "claim":
                if self.claim_raises:
                    raise self.claim_raises
                return self.claim_result
            if name == "ping":
                if self.fail_with:
                    raise self.fail_with
                return None
            if name == "record_dead_letter":
                return "job_failed"
            if name in {"complete", "confirm_cancelled", "release", "fail_or_retry"}:
                return self.outcome_state
            if name == "heartbeat":
                return {}
            return None

        return method

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


def message(body: bytes, *, routing_key: str = "ingest.fast", headers: dict | None = None) -> Any:
    calls: list[str] = []

    async def record(name: str, **kwargs: Any) -> None:
        calls.append(name if not kwargs else f"{name}:{kwargs}")

    return SimpleNamespace(
        body=body,
        routing_key=routing_key,
        headers=headers or {},
        calls=calls,
        ack=lambda: record("ack"),
        reject=lambda requeue=False: record("reject", requeue=requeue),
        nack=lambda requeue=True: record("nack", requeue=requeue),
    )


def test_a_dead_letter_is_recorded_before_it_is_acknowledged_and_counted() -> None:
    repo = RecordingRepo()
    body = json.dumps(
        dispatch_body(job_id=JOB_ID, job_type="t", attempt=2, correlation_id="c")
    ).encode()
    dead = message(
        body,
        headers={"x-first-death-reason": "delivery_limit", "x-first-death-queue": "q.ingest.fast"},
    )

    action = run(DeadLetterRecorder(repo).handle(dead))

    assert action == "job_failed"
    [(name, _, kwargs)] = repo.calls
    assert name == "record_dead_letter"
    assert (kwargs["job_id"], kwargs["attempt"], kwargs["reason"], kwargs["queue"]) == (
        JOB_ID,
        2,
        "delivery_limit",
        "q.ingest.fast",
    )


# ── publishing ───────────────────────────────────────────────────────────────


class FakeExchange:
    def __init__(self, raises: Exception | None = None) -> None:
        self.raises, self.published = raises, []

    async def publish(self, msg: Any, routing_key: str, mandatory: bool, timeout: float) -> None:
        if self.raises:
            raise self.raises
        self.published.append((msg, routing_key, mandatory))


def outbox_row() -> OutboxRow:
    body = dispatch_body(
        job_id=JOB_ID, job_type="ingest.document", attempt=1, correlation_id="req-1"
    )
    return OutboxRow(
        7,
        body["message_id"],
        JOB_ID,
        "jobs",
        "ingest.fast",
        body,
        {"correlation_id": "req-1", "schema_version": 1},
        0,
    )


def publisher_with(exchange: FakeExchange) -> JobPublisher:
    publisher = JobPublisher(SimpleNamespace())
    publisher._channel = SimpleNamespace(is_closed=False)
    publisher._exchange = exchange  # type: ignore[assignment]
    return publisher


def test_a_confirmed_publish_is_persistent_mandatory_and_carries_the_correlation_id() -> None:
    exchange = FakeExchange()

    assert run(publisher_with(exchange).publish(outbox_row())) is PublishOutcome.CONFIRMED

    [(msg, routing_key, mandatory)] = exchange.published
    assert routing_key == "ingest.fast" and mandatory is True
    assert msg.delivery_mode == aio_pika.DeliveryMode.PERSISTENT and msg.correlation_id == "req-1"
    assert json.loads(msg.body)["job_id"] == JOB_ID


def returned(reply_text: str) -> PublishError:
    from pamqp.commands import Basic

    delivery = Basic.Return(
        reply_code=312, reply_text=reply_text, exchange="jobs", routing_key="nobody"
    )
    return PublishError(SimpleNamespace(delivery=delivery), None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (DeliveryError(None, None), PublishOutcome.BACKPRESSURE),  # the broker nacked: queue full
        (returned("NO_ROUTE"), PublishOutcome.UNROUTABLE),  # a returned message is not a nack
        (TimeoutError(), PublishOutcome.UNKNOWN),
        (AMQPConnectionError("down"), PublishOutcome.UNKNOWN),
        (ConnectionResetError(), PublishOutcome.UNKNOWN),
    ],
)
def test_each_way_a_publish_can_end_gets_its_own_outcome(raised, expected) -> None:
    assert run(publisher_with(FakeExchange(raised)).publish(outbox_row())) is expected


# ── the relay ────────────────────────────────────────────────────────────────


class ScriptedPublisher:
    def __init__(self, outcomes: list[PublishOutcome]) -> None:
        self.outcomes, self.channel = list(outcomes), None

    async def publish(self, row: OutboxRow) -> PublishOutcome:
        return self.outcomes.pop(0)


class RelayRepo(RecordingRepo):
    def __init__(self, rows: list[OutboxRow]) -> None:
        super().__init__()
        self.rows = rows

    def claim_outbox(self, limit: int, **_: Any) -> list[OutboxRow]:
        self.calls.append(("claim_outbox", (limit,), {}))
        rows, self.rows = self.rows, []
        return rows

    def mark_published(self, row: OutboxRow) -> None:
        self.calls.append(("mark_published", (row.id,), {}))

    def outbox_failed(self, row: OutboxRow, error: str, **kwargs: Any) -> None:
        self.calls.append(("outbox_failed", (row.id, error), kwargs))


def test_the_relay_records_only_what_the_broker_confirmed() -> None:
    repo = RelayRepo([outbox_row(), outbox_row(), outbox_row()])
    relay = Relay(settings(), repo, dsn="postgresql://unused")  # type: ignore[arg-type]
    publisher = ScriptedPublisher(
        [PublishOutcome.CONFIRMED, PublishOutcome.BACKPRESSURE, PublishOutcome.UNKNOWN]
    )

    handled = run(relay.pump_once(publisher))  # type: ignore[arg-type]

    assert handled == 3
    published = [c for c in repo.calls if c[0] == "mark_published"]
    failed = [c for c in repo.calls if c[0] == "outbox_failed"]
    assert len(published) == 1 and len(failed) == 2
    # a full queue is waited out without counting a fault; an unknown outcome is retried and counted
    assert failed[0][2]["count"] is False and failed[1][2]["count"] is True
    assert failed[0][2]["delay_seconds"] > 0


def test_a_quiet_outbox_does_nothing() -> None:
    relay = Relay(settings(), RelayRepo([]), dsn="postgresql://unused")  # type: ignore[arg-type]

    assert run(relay.pump_once(ScriptedPublisher([]))) == 0  # type: ignore[arg-type]


def test_reconciliation_waits_a_lease_period_after_the_relay_itself_lost_the_database() -> None:
    repo = RecordingRepo()
    relay = Relay(settings(), repo, dsn="postgresql://unused")  # type: ignore[arg-type]
    relay._first_reconcile_after = 10**12  # just reconnected: workers could not renew leases either

    assert relay.reconcile() == {} and repo.calls == []


# ── the relay ends the time travel of approval threads ───────────────────────


class QuietRepo(RecordingRepo):
    """A database with nothing to recover, so a reconcile pass runs end to end."""

    def expire_leases(self) -> list:
        return []

    def republish_stale(self, **_: Any) -> int:
        return 0

    def fail_expired(self) -> int:
        return 0

    def purge(self, **_: Any) -> dict[str, int]:
        return {}

    def stats(self) -> dict[str, Any]:
        return {
            "by_state": [], "stalled": 0, "outbox_pending": 0, "outbox_oldest_age_seconds": 0,
        }  # fmt: skip


class Housekeeper:
    def __init__(self, *expired: int | Exception) -> None:
        self.outcomes, self.calls = list(expired), 0

    def __call__(self) -> ExpiryReport:
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else 0
        if isinstance(outcome, Exception):
            raise outcome
        return ExpiryReport(7.0, expired=outcome)


def relay_with(housekeeper: Housekeeper | None, **overrides: Any) -> Relay:
    return Relay(
        settings(hitl_purge_every_seconds=600.0, **overrides), QuietRepo(),
        dsn="postgresql://unused", hitl_housekeeping=housekeeper,
    )  # type: ignore[arg-type]  # fmt: skip


def test_the_reconciler_ends_time_travel_on_its_own_timer_not_on_every_pass() -> None:
    housekeeper = Housekeeper(2, 0, 0)
    relay = relay_with(housekeeper)

    first, second = relay.reconcile(), relay.reconcile()

    assert housekeeper.calls == 1, "passes come every 15 s; time travel is checked every 10 minutes"
    assert first["hitl_expired"] == 2 and "hitl_expired" not in second
    relay._last_hitl = time.monotonic() - 601  # the interval has passed
    relay.reconcile()
    assert housekeeper.calls == 2


def test_expired_threads_are_counted_apart_from_recoveries() -> None:
    from ai_engineer_lab.messaging import metrics

    before_expired = metrics.HITL_EXPIRED._value.get()
    before_recovered = sum(c._value.get() for c in metrics.RECONCILED._metrics.values())

    relay_with(Housekeeper(3)).reconcile()

    assert metrics.HITL_EXPIRED._value.get() == before_expired + 3
    assert sum(c._value.get() for c in metrics.RECONCILED._metrics.values()) == before_recovered, (
        "routine upkeep must not trip JobRecoveryHappening"
    )


def test_a_failing_expiry_neither_stops_the_reconciler_nor_is_retried_at_once() -> None:
    housekeeper = Housekeeper(RuntimeError("deadlock detected"))
    relay = relay_with(housekeeper)

    assert relay.reconcile() == {"lease_expired": 0, "republished": 0, "deadline_failed": 0}
    relay.reconcile()

    assert housekeeper.calls == 1, (
        "it waits for the next interval instead of hammering a sick database"
    )


def test_a_relay_without_the_housekeeping_does_not_touch_approval_threads() -> None:
    assert "hitl_expired" not in relay_with(None).reconcile()


def test_a_relay_that_just_reconnected_waits_before_expiring_anything() -> None:
    housekeeper = Housekeeper(1)
    relay = relay_with(housekeeper)
    relay._first_reconcile_after = 10**12

    assert relay.reconcile() == {} and housekeeper.calls == 0


# ── the job context ──────────────────────────────────────────────────────────


def job(**overrides: Any) -> Job:
    base = dict(
        job_id=JOB_ID, tenant_id="org_A", job_type="t", lane="ingest.fast", state=JobState.RUNNING,
        created_by="alice", payload={}, attempt=1, failures=0, max_attempts=4, progress={}, result=None,
        error=None, correlation_id="req-1", created_at=None, queued_at=None, started_at=None,
        finished_at=None, next_run_at=None, deadline_at=None, cancel_requested=False, has_blob=False, version=1,
    )  # fmt: skip
    base.update(overrides)
    return Job(**base)


class ProgressRepo:
    def __init__(self, ok: bool = True) -> None:
        self.ok, self.writes = ok, []

    def set_progress(self, job_id: str, attempt: int, data: dict, event: str | None = None) -> bool:
        self.writes.append((data, event))
        return self.ok


def test_checkpoints_raise_for_each_reason_to_stop() -> None:
    for flag, exception in (
        ("cancel", JobCancelled),
        ("lost", LeaseLost),
        ("shutdown", ShutdownRequested),
    ):
        ctx = JobContext(job(), ProgressRepo())  # type: ignore[arg-type]
        ctx.checkpoint()  # nothing wrong: returns
        getattr(ctx, flag).set()
        with pytest.raises(exception):
            ctx.checkpoint()


def test_losing_the_lease_wins_over_a_cancel_request() -> None:
    ctx = JobContext(job(), ProgressRepo())  # type: ignore[arg-type]
    ctx.cancel.set()
    ctx.lost.set()

    with pytest.raises(LeaseLost):
        ctx.checkpoint()


def test_progress_writes_are_throttled_but_a_new_stage_is_always_recorded() -> None:
    repo = ProgressRepo()
    ctx = JobContext(job(), repo, min_progress_interval=3600)  # type: ignore[arg-type]

    ctx.progress("extracting", 1, 10)
    ctx.progress("extracting", 2, 10)  # same stage inside the interval: skipped
    ctx.progress("indexing", 0, 10)  # new stage: written, and recorded as an event

    assert [(w[0]["stage"], w[1]) for w in repo.writes] == [
        ("extracting", "stage"),
        ("indexing", "stage"),
    ]


def test_progress_never_reports_a_hundred_percent_before_the_job_completes() -> None:
    repo = ProgressRepo()
    JobContext(job(), repo).progress("indexing", 10, 10)  # type: ignore[arg-type]

    assert repo.writes[0][0]["percent"] == 99


def test_a_write_the_database_refuses_means_the_lease_is_gone() -> None:
    ctx = JobContext(job(), ProgressRepo(ok=False))  # type: ignore[arg-type]

    with pytest.raises(LeaseLost):
        ctx.progress("indexing", 1, 2)
    assert ctx.lost.is_set()


# ── the worker's handling of one message ─────────────────────────────────────


@pytest.fixture
def handlers():
    saved = dict(_HANDLERS)
    _HANDLERS.clear()
    yield _HANDLERS
    _HANDLERS.clear()
    _HANDLERS.update(saved)


def worker_for(repo: RecordingRepo, **kw: Any) -> Worker:
    return Worker(
        settings(jobs_retry_base_seconds=0.0),
        repo,
        queues=["q.ingest.fast"],
        concurrency=1,
        name="w-test",
        **kw,  # type: ignore[arg-type]
    )


def dispatch(attempt: int = 1) -> bytes:
    return json.dumps(
        dispatch_body(job_id=JOB_ID, job_type="t", attempt=attempt, correlation_id="c")
    ).encode()


def test_an_unreadable_message_goes_to_the_dead_letter_queue_unrequeued() -> None:
    repo = RecordingRepo()
    bad = message(b"{not json")

    run(worker_for(repo)._process(bad))

    assert bad.calls == ["reject:{'requeue': False}"] and repo.names() == []


def test_a_message_for_a_job_that_is_not_claimable_is_acknowledged_and_dropped() -> None:
    repo = RecordingRepo()  # claim returns None: a duplicate, an older attempt, a finished job
    duplicate = message(dispatch())

    run(worker_for(repo)._process(duplicate))

    assert duplicate.calls == ["ack"] and repo.names() == ["claim"]


def test_a_full_lane_leaves_the_message_in_the_queue() -> None:
    repo = RecordingRepo()
    repo.claim_raises = LaneBusy(JOB_ID)
    busy = message(dispatch(), routing_key="eval.judge")

    worker = worker_for(repo)
    worker._stop.set()  # skip the short wait
    run(worker._process(busy))

    assert busy.calls == ["nack:{'requeue': True}"]


def test_a_database_outage_puts_the_message_back_and_pauses_consumption() -> None:
    from psycopg import OperationalError

    repo = RecordingRepo()
    repo.claim_raises = OperationalError("down")
    repo.fail_with = OperationalError("still down")
    msg = message(dispatch())
    worker = worker_for(repo)
    worker._stop.set()  # leave the recovery wait loop at once

    run(worker._process(msg))

    assert msg.calls == ["nack:{'requeue': True}"]
    assert worker._db_down_until > 0  # the slot will not ask for more messages meanwhile


def run_claimed(repo: RecordingRepo, msg: Any, worker: Worker) -> None:
    repo.claim_result = job()
    run(worker._process(msg))


def test_the_message_is_acknowledged_when_the_job_is_claimed_before_the_handler_runs(
    handlers,
) -> None:
    order: list[str] = []
    repo = RecordingRepo()
    msg = message(dispatch())
    original_ack = msg.ack

    async def ack() -> None:
        order.append("ack")
        await original_ack()

    msg.ack = ack

    @register("t")
    def handler(ctx: JobContext) -> dict:
        order.append("handler")
        return {"ok": True}

    run_claimed(repo, msg, worker_for(repo))

    assert order == ["ack", "handler"]  # a long job must not wait for the broker's consumer timeout
    assert repo.names() == ["claim", "complete"]
    assert repo.calls[1][1][2] == {"ok": True}


def test_a_transient_failure_schedules_a_retry(handlers) -> None:
    repo = RecordingRepo()
    repo.outcome_state = JobState.RETRY_WAIT

    @register("t")
    def handler(ctx: JobContext) -> dict:
        raise TransientError("database_unavailable", "down", retry_after=None)

    run_claimed(repo, message(dispatch()), worker_for(repo))

    name, args, kwargs = repo.calls[1]
    assert name == "fail_or_retry" and args[2].code == "database_unavailable"
    assert kwargs["delay_seconds"] >= 0
    assert kwargs["count_failure"] is True  # an ordinary transient error spends an attempt


def test_a_busy_model_retries_after_the_time_it_asked_without_spending_an_attempt(
    handlers,
) -> None:
    repo = RecordingRepo()
    repo.outcome_state = JobState.RETRY_WAIT

    @register("t")
    def handler(ctx: JobContext) -> dict:
        raise ProviderBusy("Haiku_model", "rpm", 17)

    run_claimed(repo, message(dispatch()), worker_for(repo))

    name, args, kwargs = repo.calls[1]
    assert name == "fail_or_retry" and args[2].code == "provider_busy"
    assert kwargs["count_failure"] is False
    assert kwargs["delay_seconds"] >= 17  # the backoff is 0 here: this is its Retry-After
    assert "Haiku_model" not in args[2].safe_message  # what the person sees names no model


@pytest.mark.parametrize(
    ("attempt", "failures", "free_retries", "counted"),
    [
        (1, 0, 2, False),  # the first meeting with a busy model is free
        (2, 0, 2, False),  # one free retry used, one left
        (3, 0, 2, True),  # both used: a model that stays busy now costs attempts like any failure
        (3, 1, 2, False),  # one earlier retry was a counted failure: one free retry is left
        (1, 0, 0, True),  # JOBS_BUSY_RETRIES=0 switches it off
    ],
)
def test_a_model_that_stays_busy_starts_costing_attempts_after_the_free_retries(
    handlers, attempt, failures, free_retries, counted
) -> None:
    repo = RecordingRepo()
    repo.outcome_state = JobState.RETRY_WAIT

    @register("t")
    def handler(ctx: JobContext) -> dict:
        raise ProviderBusy("Haiku_model", "rpm", 5)

    worker = Worker(
        settings(jobs_retry_base_seconds=0.0, jobs_busy_retries=free_retries),
        repo,  # type: ignore[arg-type]
        queues=["q.ingest.fast"],
        concurrency=1,
        name="w-test",
    )
    repo.claim_result = job(attempt=attempt, failures=failures)
    run(worker._process(message(dispatch(attempt))))

    assert repo.calls[1][2]["count_failure"] is counted


def test_a_permanent_failure_and_an_unknown_job_type_both_end_the_job(handlers) -> None:
    repo = RecordingRepo()

    @register("t")
    def handler(ctx: JobContext) -> dict:
        raise PermanentError("document_unreadable", "bad file")

    run_claimed(repo, message(dispatch()), worker_for(repo))
    assert repo.calls[1][1][2].error_class.value == "permanent"

    repo2 = RecordingRepo()
    _HANDLERS.clear()
    run_claimed(repo2, message(dispatch()), worker_for(repo2))
    assert repo2.calls[1][1][2].code == "unknown_job_type"


def test_cancel_shutdown_and_lost_lease_are_each_recorded_correctly(handlers) -> None:
    for raised, expected in (
        (JobCancelled(), "confirm_cancelled"),
        (ShutdownRequested(), "release"),
        (LeaseLost(), None),
    ):
        repo = RecordingRepo()

        @register("t")
        def handler(ctx: JobContext, raised: Exception = raised) -> dict:
            raise raised

        run_claimed(repo, message(dispatch()), worker_for(repo))

        assert repo.names() == (
            ["claim", expected] if expected else ["claim"]
        )  # a fenced worker writes nothing


def test_a_result_the_database_refuses_is_discarded_not_retried(handlers) -> None:
    repo = RecordingRepo()
    repo.outcome_state = False  # complete() matched no row: this attempt no longer owns the job

    @register("t")
    def handler(ctx: JobContext) -> dict:
        return {"late": True}

    run_claimed(repo, message(dispatch()), worker_for(repo))

    assert repo.names() == ["claim", "complete"]


def test_a_stopping_worker_asks_its_running_handlers_to_stop() -> None:
    worker = worker_for(RecordingRepo())
    ctx = JobContext(job(), ProgressRepo())  # type: ignore[arg-type]
    worker._running[JOB_ID] = ctx

    worker.stop()

    assert ctx.shutdown.is_set() and worker._stop.is_set()


# ── liveness: heartbeat file and the watchdog ────────────────────────────────


def test_a_beat_leaves_a_fresh_timestamp_for_the_container_healthcheck(tmp_path) -> None:
    import time

    from ai_engineer_lab.messaging.liveness import Liveness

    path = tmp_path / "alive"
    Liveness(path, stall_seconds=None).beat()

    assert abs(float(path.read_text()) - time.time()) < 5


def test_without_a_stall_limit_no_watchdog_thread_is_started(tmp_path) -> None:
    import threading

    from ai_engineer_lab.messaging.liveness import Liveness

    before = {t.name for t in threading.enumerate()}
    Liveness(tmp_path / "alive", stall_seconds=None).start()

    assert {t.name for t in threading.enumerate()} == before


def test_a_stalled_loop_ends_the_process_and_a_beating_one_does_not(tmp_path, monkeypatch) -> None:
    import threading
    import time

    from ai_engineer_lab.messaging import liveness

    exits: list[int] = []
    died = threading.Event()
    monkeypatch.setattr(liveness.os, "_exit", lambda code: (exits.append(code), died.set()))

    healthy = liveness.Liveness(tmp_path / "a", stall_seconds=0.3, check_every=0.02)
    healthy.start()
    for _ in range(15):  # 0.45 s of regular beats: longer than the limit, never idle for that long
        healthy.beat()
        time.sleep(0.03)
    assert not exits

    assert died.wait(2.0), "a loop that stopped beating must end the process"
    assert exits[0] == liveness.STALLED_EXIT_CODE
    healthy.stop()


def test_stopping_the_watchdog_means_a_clean_shutdown_is_not_mistaken_for_a_stall(
    tmp_path, monkeypatch
) -> None:
    import time

    from ai_engineer_lab.messaging import liveness

    exits: list[int] = []
    monkeypatch.setattr(liveness.os, "_exit", exits.append)
    watchdog = liveness.Liveness(tmp_path / "a", stall_seconds=0.1, check_every=0.02)
    watchdog.start()
    watchdog.stop()

    time.sleep(0.4)

    assert not exits


# ── the heartbeat: who it renews, and who it may declare lost ────────────────


def heartbeat_worker(repo: RecordingRepo) -> Worker:
    worker = worker_for(repo)
    # a fast tick for the test (the real minimum is one second, validated only when settings are first built)
    worker._settings = worker._settings.model_copy(update={"jobs_heartbeat_seconds": 0.01})
    return worker


async def beat_for(worker: Worker, seconds: float = 0.15) -> None:
    task = asyncio.create_task(worker._heartbeat_loop())
    await asyncio.sleep(seconds)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def test_a_job_claimed_while_a_heartbeat_was_in_flight_is_not_declared_lost() -> None:
    """The race behind jobs that stayed RUNNING for ever. One job is running, so the heartbeat asks the database
    which jobs the worker holds; while that query runs a second job is claimed and registered. The answer, computed
    before that, cannot mention the second job, and used as a verdict on the live set it declared it lost."""
    other = "33333333-3333-3333-3333-333333333333"
    repo = RecordingRepo()
    worker = heartbeat_worker(repo)
    running = JobContext(job(), repo)  # type: ignore[arg-type]
    newcomer = JobContext(job(job_id=other), repo)  # type: ignore[arg-type]
    worker._running[JOB_ID] = running
    calls = 0

    def heartbeat(name: str, *, lease_seconds: float, job_ids: list[str]) -> dict:
        nonlocal calls
        calls += 1
        if calls == 1:
            worker._running[other] = newcomer  # claimed and registered during the query...
        # An honest database: it reports every job it was asked about. The first answer was computed before the
        # newcomer was registered, so it cannot mention it; later ones are asked about it and do.
        return {i: {"attempt": 1, "cancel_requested": False} for i in job_ids}

    repo.heartbeat = heartbeat  # type: ignore[method-assign]

    run(beat_for(worker, 0.05))

    assert calls >= 1
    assert not newcomer.lost.is_set(), (
        "a job that was not yet running when the query began is not 'taken away'"
    )
    assert not running.lost.is_set()


def test_only_the_jobs_the_worker_is_running_are_renewed_and_nothing_is_asked_when_idle() -> None:
    repo = RecordingRepo()
    worker = heartbeat_worker(repo)

    run(beat_for(worker))
    assert "heartbeat" not in repo.names(), (
        "an idle worker has nothing to renew and does not ask the database"
    )

    worker._running[JOB_ID] = JobContext(job(), repo)  # type: ignore[arg-type]
    run(beat_for(worker))
    asked = [kwargs for name, _, kwargs in repo.calls if name == "heartbeat"]
    assert asked and all(kwargs["job_ids"] == [JOB_ID] for kwargs in asked)


def test_a_job_the_database_no_longer_gives_the_worker_is_declared_lost_and_a_cancel_is_passed_on() -> (
    None
):
    repo = RecordingRepo()
    worker = heartbeat_worker(repo)
    taken = JobContext(job(), repo)  # type: ignore[arg-type]
    cancelled = JobContext(job(job_id="22222222-2222-2222-2222-222222222222"), repo)  # type: ignore[arg-type]
    worker._running[JOB_ID] = taken
    worker._running[cancelled.job.job_id] = cancelled
    repo.heartbeat = lambda name, *, lease_seconds, job_ids: {  # type: ignore[method-assign]
        cancelled.job.job_id: {"attempt": 1, "cancel_requested": True}
    }

    run(beat_for(worker))

    assert taken.lost.is_set() and not taken.cancel.is_set()
    assert cancelled.cancel.is_set() and not cancelled.lost.is_set()


def test_a_job_the_heartbeat_names_for_a_different_attempt_is_lost() -> None:
    repo = RecordingRepo()
    worker = heartbeat_worker(repo)
    ctx = JobContext(job(attempt=1), repo)  # type: ignore[arg-type]
    worker._running[JOB_ID] = ctx
    repo.heartbeat = lambda name, *, lease_seconds, job_ids: {  # type: ignore[method-assign]
        JOB_ID: {"attempt": 2, "cancel_requested": False}
    }

    run(beat_for(worker))

    assert ctx.lost.is_set()


def test_a_background_task_that_dies_with_an_error_ends_the_process_so_docker_restarts_it(
    monkeypatch,
) -> None:
    """A worker without its heartbeat would keep claiming jobs it cannot keep: each loses its lease and burns an
    attempt. Better to end the process than to run on as that."""
    from ai_engineer_lab.messaging import worker as worker_module

    exits: list[int] = []
    monkeypatch.setattr(worker_module.os, "_exit", exits.append)
    w = worker_for(RecordingRepo())

    async def scenario() -> None:
        async def dies() -> None:
            raise RuntimeError("the heartbeat task blew up")

        async def is_cancelled() -> None:
            await asyncio.sleep(10)

        broken = asyncio.create_task(dies())
        quiet = asyncio.create_task(is_cancelled())
        await asyncio.sleep(0.01)
        quiet.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await quiet
        w._on_background_done(quiet)  # cancelling a task on purpose is not a failure
        assert exits == []
        w._on_background_done(broken)

    run(scenario())

    assert exits == [70]
