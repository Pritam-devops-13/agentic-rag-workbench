"""The relay: moves the transactional outbox into RabbitMQ and keeps the job tables healthy.

Three duties, one process (run several for availability; only one of them reconciles):

1. **Outbox -> broker.** Claim due rows with a short lock, publish them with confirms *outside* any
   transaction, then record the result. A crash between publish and record sends the message twice, which the
   worker's compare-and-set claim makes harmless.
2. **Dead letters.** Consume ``q.dead`` and fail the jobs whose messages the broker gave up on.
3. **Reconciliation** (only on the instance holding the advisory lock): recover jobs whose worker died, send
   again messages that were lost, fail jobs past their deadline, apply retention, end the time travel of approval
   threads that ran out of days (graphs/hitl_retention.py), and export the database gauges.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from aio_pika.exceptions import AMQPError

from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.graphs.hitl_retention import ExpiryReport, housekeeping
from ai_engineer_lab.jobs.backoff import retry_delay
from ai_engineer_lab.jobs.migrations import RECONCILER_LOCK_ID, apply_migrations
from ai_engineer_lab.jobs.repository import (
    JobRepository,
    OutboxRow,
    PooledDatabase,
)
from ai_engineer_lab.messaging import metrics
from ai_engineer_lab.messaging.connection import connect_with_backoff, wait_or_stop
from ai_engineer_lab.messaging.dlq import DeadLetterRecorder
from ai_engineer_lab.messaging.liveness import Liveness
from ai_engineer_lab.messaging.publisher import JobPublisher, PublishOutcome
from ai_engineer_lab.messaging.topology import declare_topology

logger = logging.getLogger(__name__)

BATCH = 50
IDLE_POLL = 1.0
BUSY_POLL = 0.05
RECONCILE_EVERY = 15.0
PURGE_EVERY = 3600.0
HEALTH_FILE = Path(os.getenv("RELAY_HEALTH_FILE", "/run/relay/relay.alive"))


class Relay:
    def __init__(
        self,
        settings: Settings,
        repository: JobRepository,
        *,
        name: str | None = None,
        dsn: str | None = None,
        reconcile_every: float = RECONCILE_EVERY,
        idle_poll: float = IDLE_POLL,
        watchdog_seconds: float | None = None,
        hitl_housekeeping: Callable[[], ExpiryReport] | None = None,
        prompt_eval_scheduler: Callable[[], int] | None = None,
    ) -> None:
        self._hitl_housekeeping = hitl_housekeeping
        self._prompt_eval_scheduler = prompt_eval_scheduler
        self._last_hitl: float | None = None
        self._last_prompt_eval: float | None = None
        self._reconcile_every = reconcile_every
        self._idle_poll = idle_poll
        self._settings = settings
        self._dsn = dsn or settings.postgres_tracking_uri
        self._repo = repository
        self._name = name or f"relay-{os.getpid()}"
        self._stop = asyncio.Event()
        self._lock_conn: psycopg.Connection | None = None
        self._last_purge: float | None = None
        self._first_reconcile_after: float = 0.0
        self._liveness = Liveness(HEALTH_FILE, stall_seconds=watchdog_seconds)
        self.published = 0

    def stop(self) -> None:
        self._stop.set()

    # ── reconciler leadership ───────────────────────────────────────────────

    def _close_lock_conn(self) -> None:
        conn, self._lock_conn = self._lock_conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    def _try_lead(self) -> bool:
        """Hold the singleton lock on a dedicated connection. The lock vanishes with the connection, so a
        crashed leader is replaced by the next instance within one reconcile interval."""
        conn: psycopg.Connection | None = None
        try:
            if self._lock_conn is not None and not self._lock_conn.closed:
                self._lock_conn.execute("SELECT 1")
                return True
            self._close_lock_conn()
            conn = psycopg.connect(self._dsn, autocommit=True, connect_timeout=5)
            row = conn.execute("SELECT pg_try_advisory_lock(%s)", (RECONCILER_LOCK_ID,)).fetchone()
            if row is not None and row[0]:
                self._lock_conn = conn
                conn = None
                # After our own database outage, workers could not renew their leases either: give them one
                # lease period to recover before treating a stale lease as a dead worker.
                self._first_reconcile_after = time.monotonic() + self._settings.jobs_lease_seconds
                return True
        except psycopg.Error:
            self._close_lock_conn()
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()
        return False

    def reconcile(self) -> dict[str, int]:
        """One pass of recovery work (blocking; runs in a thread). Returns what it did, for tests and logs."""
        if time.monotonic() < self._first_reconcile_after:
            return {}
        s = self._settings
        done: dict[str, int] = {}
        # Each step stands alone: one that fails (a bad row, a deadlock) must not stop the others.
        steps = {
            "lease_expired": lambda: len(self._repo.expire_leases()),
            "republished": lambda: self._repo.republish_stale(
                older_than_seconds=s.jobs_stale_queued_seconds
            ),
            "deadline_failed": self._repo.fail_expired,
        }
        for action, step in steps.items():
            try:
                count = step()
            except psycopg.Error as exc:
                logger.warning("reconciler step %s failed: %s", action, exc, exc_info=True)
                continue
            done[action] = count
            if count:
                metrics.RECONCILED.labels(action=action).inc(count)
                logger.warning("reconciler: %s x%d", action, count)
        if self._last_purge is None or time.monotonic() - self._last_purge > PURGE_EVERY:
            self._last_purge = (
                time.monotonic()
            )  # whatever happens, try again in an hour, not on every pass
            try:
                purged = self._repo.purge(
                    failed_blob_days=s.jobs_failed_blob_retention_days,
                    outbox_days=s.jobs_outbox_retention_days,
                )
                if any(purged.values()):
                    logger.info("retention purge: %s", purged)
            except psycopg.Error as exc:
                logger.warning("retention purge failed: %s", exc, exc_info=True)
        self._end_hitl_time_travel(done)
        self._schedule_prompt_evals(done)
        try:
            self._export_gauges()
        except psycopg.Error as exc:
            logger.warning("could not export gauges: %s", exc)
        return done

    def _end_hitl_time_travel(self, done: dict[str, int]) -> None:
        """Delete the checkpoints of approval threads whose time-travel window is over (graphs/hitl_retention.py).

        On its own timer (``HITL_PURGE_EVERY_SECONDS``), not every pass. It is upkeep, not recovery: its count is its own
        metric and is not part of ``reconciler_actions_total``, which alerts on recoveries.
        """
        if self._hitl_housekeeping is None:
            return
        now = time.monotonic()
        if (
            self._last_hitl is not None
            and now - self._last_hitl < self._settings.hitl_purge_every_seconds
        ):
            return
        self._last_hitl = now  # whatever happens, the next try is one interval away
        try:
            report = self._hitl_housekeeping()
        except Exception:  # LangGraph, psycopg, anything: one failing step never stops the others
            logger.warning("hitl time-travel expiry failed", exc_info=True)
            return
        if report.expired:
            done["hitl_expired"] = report.expired
            metrics.HITL_EXPIRED.inc(report.expired)

    def _schedule_prompt_evals(self, done: dict[str, int]) -> None:
        """Enqueue due tenant-scheduled ``eval.prompt`` jobs (leader only, once per minute)."""
        if self._prompt_eval_scheduler is None:
            return
        now = time.monotonic()
        if self._last_prompt_eval is not None and now - self._last_prompt_eval < 60.0:
            return
        self._last_prompt_eval = now
        try:
            queued = self._prompt_eval_scheduler()
        except Exception:
            logger.warning("scheduled prompt eval dispatch failed", exc_info=True)
            return
        if queued:
            done["prompt_evals_queued"] = queued
            logger.info("scheduled %d prompt evaluation job(s)", queued)

    def _stop_reporting(self) -> None:
        """A relay that is not (or no longer) the reconciler must not keep exporting the database's numbers: its
        last values would sit next to the new leader's and a sum across relays would count everything twice."""
        metrics.JOBS_IN_STATE.clear()
        metrics.JOBS_STALLED.set(0)
        metrics.OUTBOX_PENDING.set(0)
        metrics.OUTBOX_OLDEST_AGE.set(0)

    def _export_gauges(self) -> None:
        stats = self._repo.stats()
        metrics.JOBS_IN_STATE.clear()
        for state, lane, count in stats["by_state"]:
            metrics.JOBS_IN_STATE.labels(state=state, lane=lane).set(count)
        metrics.JOBS_STALLED.set(stats["stalled"])
        metrics.OUTBOX_PENDING.set(stats["outbox_pending"])
        metrics.OUTBOX_OLDEST_AGE.set(stats["outbox_oldest_age_seconds"])

    # ── outbox pump ─────────────────────────────────────────────────────────

    async def pump_once(self, publisher: JobPublisher) -> int:
        """Publish one batch. Returns how many rows were handled (0 means the outbox is quiet)."""
        rows: list[OutboxRow] = await asyncio.to_thread(self._repo.claim_outbox, BATCH)
        for row in rows:
            outcome = await publisher.publish(row)
            if outcome is PublishOutcome.CONFIRMED:
                await asyncio.to_thread(self._repo.mark_published, row)
                metrics.RELAY_PUBLISHED.inc()
                self.published += 1
                continue
            metrics.RELAY_PUBLISH_FAILURES.labels(cause=outcome.value).inc()
            # Backpressure is not a fault: wait a little and do not count it against the row.
            delay = (
                2.0
                if outcome is PublishOutcome.BACKPRESSURE
                else retry_delay(row.attempts + 1, base=1.0, cap=60.0)
            )
            await asyncio.to_thread(
                self._repo.outbox_failed, row, outcome.value, delay_seconds=delay,
                count=outcome is not PublishOutcome.BACKPRESSURE,
            )  # fmt: skip
            if outcome is PublishOutcome.UNROUTABLE:
                logger.error(
                    "no queue is bound for routing key %r: topology missing, redeclaring",
                    row.routing_key,
                )
                if publisher.channel is not None:
                    try:
                        await declare_topology(publisher.channel)
                    except (AMQPError, OSError):
                        logger.warning("redeclaring topology failed", exc_info=True)
        return len(rows)

    # ── main loop ───────────────────────────────────────────────────────────

    async def _open_broker_session(
        self, connection: Any
    ) -> tuple[JobPublisher, asyncio.Task[None]]:
        setup_channel = await connection.channel()
        try:
            await declare_topology(setup_channel)  # heals a wiped broker
        finally:
            with contextlib.suppress(Exception):
                await setup_channel.close()
        publisher = JobPublisher(connection)
        dlq_channel = await connection.channel()
        recorder = DeadLetterRecorder(self._repo)
        dlq_task = asyncio.create_task(recorder.run(dlq_channel, self._stop))
        logger.info("relay %s connected to RabbitMQ", self._name)
        return publisher, dlq_task

    async def _maybe_reconcile(self, reconcile_at: float) -> float:
        if time.monotonic() < reconcile_at:
            return reconcile_at
        next_at = time.monotonic() + self._reconcile_every
        try:
            if await asyncio.to_thread(self._try_lead):
                await asyncio.to_thread(self.reconcile)
            else:
                self._stop_reporting()
        except psycopg.Error as exc:
            logger.warning("reconcile failed: %s", exc, exc_info=True)
        return next_at

    async def _pump_session(self, connection: Any, publisher: JobPublisher, reconcile_at: float) -> float:
        while not self._stop.is_set() and not connection.is_closed:
            handled = 0
            try:
                handled = await self.pump_once(publisher)
            except psycopg.Error as exc:
                first_line = str(exc).splitlines()[0][:200] if str(exc) else ""
                logger.warning(
                    "outbox pump: database error (%s: %s); backing off",
                    type(exc).__name__,
                    first_line,
                )
                await self._sleep(5.0)
            reconcile_at = await self._maybe_reconcile(reconcile_at)
            await self._sleep(BUSY_POLL if handled else self._idle_poll)
        return reconcile_at

    @staticmethod
    async def _close_broker_session(
        dlq_task: asyncio.Task[None] | None,
        publisher: JobPublisher | None,
        connection: Any,
    ) -> None:
        if dlq_task is not None:
            dlq_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await dlq_task
        if publisher is not None:
            with contextlib.suppress(Exception):
                await publisher.close()
        with contextlib.suppress(Exception):
            await connection.close()

    async def run(self) -> None:
        await asyncio.to_thread(apply_migrations, self._dsn)
        reconcile_at = 0.0
        self._liveness.start()
        ticker = asyncio.create_task(self._tick_loop(), name="tick")
        while not self._stop.is_set():
            connection = await connect_with_backoff(self._settings, self._stop)
            if connection is None:
                break
            publisher: JobPublisher | None = None
            dlq_task: asyncio.Task[None] | None = None
            try:
                publisher, dlq_task = await self._open_broker_session(connection)
                reconcile_at = await self._pump_session(connection, publisher, reconcile_at)
            except Exception:
                logger.exception("relay lost its broker session; reconnecting")
                await self._sleep(2.0)
            finally:
                await self._close_broker_session(dlq_task, publisher, connection)
        ticker.cancel()
        self._liveness.stop()
        self._close_lock_conn()

    async def _tick_loop(self) -> None:
        """Proves the event loop is turning, even while it waits for a broker that is down."""
        while True:
            self._liveness.beat()
            await asyncio.sleep(1.0)

    async def _sleep(self, seconds: float) -> None:
        await wait_or_stop(self._stop, seconds)


def enqueue_due_prompt_evals(settings: Settings, repository: JobRepository) -> int:
    """Atomically claim due tenant eval policies and enqueue ``eval.prompt`` jobs."""
    from datetime import UTC, datetime

    from ai_engineer_lab.jobs.lanes import Lane
    from ai_engineer_lab.jobs.specs import AGENT_EVAL_DEADLINE_SECONDS
    from ai_engineer_lab.persistence.eval_policy_store import postgres_eval_policy_store

    queued = 0
    window = datetime.now(UTC).strftime("%Y%m%d%H")
    with postgres_eval_policy_store(None, settings) as store:
        due = store.claim_due_policies()
    for policy in due:
        payload = {
            "title": f"Scheduled eval: {policy.prompt_name} on {policy.dataset_name}",
            "prompt_name": policy.prompt_name,
            "dataset_name": policy.dataset_name,
            "dataset_id": policy.dataset_id,
            **({"model": policy.model} if policy.model else {}),
        }
        try:
            repository.create_job(
                tenant_id=policy.tenant_id,
                job_type="eval.prompt",
                lane=Lane.EVAL_JUDGE.value,
                created_by="system:scheduler",
                payload=payload,
                idempotency_key=f"eval.prompt:{policy.prompt_name}:{window}",
                deadline_seconds=AGENT_EVAL_DEADLINE_SECONDS,
            )
            queued += 1
        except Exception:
            logger.exception(
                "could not enqueue scheduled eval.prompt for tenant=%s prompt=%s",
                policy.tenant_id,
                policy.prompt_name,
            )
    return queued


def main() -> None:
    from ai_engineer_lab.core.logging_config import configure_service_logging

    configure_service_logging()
    settings = get_settings()
    from ai_engineer_lab.core.sentry import init_sentry

    init_sentry(settings, service="job-relay")
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    with ConnectionPool(
        settings.postgres_tracking_uri,
        min_size=1,
        max_size=4,
        kwargs={"row_factory": dict_row},
        open=True,
    ) as pool:
        repository = JobRepository(PooledDatabase(pool))
        relay = Relay(
            settings,
            repository,
            watchdog_seconds=90.0,
            hitl_housekeeping=lambda: housekeeping(settings),
            prompt_eval_scheduler=lambda: enqueue_due_prompt_evals(settings, repository),
        )
        metrics.serve(int(os.getenv("METRICS_PORT", "9465")))

        async def runner() -> None:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, relay.stop)
            await relay.run()

        asyncio.run(runner())


if __name__ == "__main__":
    main()
