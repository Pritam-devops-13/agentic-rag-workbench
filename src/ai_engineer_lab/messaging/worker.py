"""The worker: takes jobs from RabbitMQ queues and runs their handlers.

How a message becomes a result, and why each step is the way it is:

* **Pull, not push.** Each of the worker's slots asks for one message only when it is free (``basic.get``).
  Nothing is prefetched, so a busy worker never holds a job hostage in memory while another worker sits idle.
* **Acknowledge on claim.** The message is only a wake-up call. The worker first claims the job in PostgreSQL
  (a compare-and-set that names the attempt), and acknowledges the message only then. From that moment the
  database lease, renewed by a heartbeat, is the guarantee, so a job that runs for an hour is not redelivered
  when the broker's 30-minute consumer timeout passes. A crash between claim and acknowledgement only causes a
  redelivery that the next claim refuses.
* **Fenced results.** Every write names the attempt. A worker whose lease was taken over cannot overwrite the
  replacement's result; it just discards its own.
* **Classified failures.** A transient error schedules a retry with backoff; a permanent one ends the job with
  a message that is safe to show.
* **Self-healing process.** A watchdog exits the process if the event loop stalls, so Docker restarts it, and a
  heartbeat file backs the container health check.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
from pathlib import Path
from typing import Any

from aio_pika.exceptions import AMQPError

from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.core.log_context import bind_log_fields, unbind_log_fields
from ai_engineer_lab.jobs.backoff import retry_delay
from ai_engineer_lab.jobs.context import JobContext, ShutdownRequested
from ai_engineer_lab.jobs.envelope import MalformedMessage, UnsupportedSchema, parse_dispatch
from ai_engineer_lab.jobs.errors import (
    JobCancelled,
    LeaseLost,
    PermanentError,
    classify,
    spends_attempt,
)
from ai_engineer_lab.jobs.registry import get_handler, load_handlers
from ai_engineer_lab.jobs.repository import Job, JobRepository, LaneBusy, PooledDatabase
from ai_engineer_lab.jobs.states import JobState
from ai_engineer_lab.messaging import metrics
from ai_engineer_lab.messaging.connection import connect_with_backoff, wait_or_stop
from ai_engineer_lab.messaging.liveness import STALLED_EXIT_CODE, Liveness
from ai_engineer_lab.messaging.topology import check_topology

logger = logging.getLogger(__name__)

HEALTH_FILE = Path(os.getenv("WORKER_HEALTH_FILE", "/run/worker/worker.alive"))
POLL_MIN = 0.1
LANE_LIMITS = {
    "eval.judge": 1
}  # lanes that must not run in parallel: the judge shares the one model


class Worker:
    def __init__(
        self,
        settings: Settings,
        repository: JobRepository,
        *,
        queues: list[str],
        concurrency: int,
        name: str | None = None,
        poll_max: float = 1.0,
        shutdown_grace: float = 45.0,
        watchdog_seconds: float = 90.0,
    ) -> None:
        self._settings = settings
        self._repo = repository
        self._queues = queues
        self._concurrency = concurrency
        self.name = name or f"{socket.gethostname()}-{os.getpid()}"
        self._poll_max = poll_max
        self._grace = shutdown_grace
        self._stop = asyncio.Event()
        self._running: dict[str, JobContext] = {}
        self._background: list[asyncio.Task[None]] = []
        self._db_down_until = 0.0
        self._liveness = Liveness(HEALTH_FILE, stall_seconds=watchdog_seconds)
        self.processed = 0

    # ── lifecycle ───────────────────────────────────────────────────────────

    def stop(self) -> None:
        """Begin a graceful shutdown: no new jobs; running handlers are asked to stop at their next checkpoint."""
        self._stop.set()
        for ctx in self._running.values():
            ctx.shutdown.set()

    async def run(self) -> None:
        load_handlers(self._settings)
        connection = await connect_with_backoff(self._settings, self._stop)
        if connection is None:
            return
        logger.info(
            "worker %s up: queues=%s concurrency=%d", self.name, self._queues, self._concurrency
        )
        background = [
            asyncio.create_task(self._heartbeat_loop(), name="heartbeat"),
            asyncio.create_task(self._tick_loop(), name="tick"),
        ]
        self._background = background  # heartbeat first: tests stop it to simulate a hung process
        for task in background:
            task.add_done_callback(self._on_background_done)
        self._liveness.start()
        slots = [
            asyncio.create_task(self._slot(connection, i), name=f"slot-{i}")
            for i in range(self._concurrency)
        ]
        try:
            await self._stop.wait()
        finally:
            self._liveness.stop()
            await self._drain(slots)
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            with contextlib.suppress(Exception):
                await connection.close()

    async def _drain(self, slots: list[asyncio.Task[None]]) -> None:
        """Let running handlers finish or reach a checkpoint; hand back whatever is still running after the grace."""
        deadline = time.monotonic() + self._grace
        while any(not slot.done() for slot in slots) and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        for slot in slots:
            if not slot.done():
                slot.cancel()
        await asyncio.gather(*slots, return_exceptions=True)
        running_items = list(self._running.items())
        for job_id, ctx in running_items:
            with contextlib.suppress(Exception):
                released = await asyncio.to_thread(
                    self._repo.release, job_id, ctx.attempt, actor=self.name
                )
                if released:
                    metrics.JOBS_PROCESSED.labels(
                        job_type=ctx.job.job_type, outcome="released"
                    ).inc()

    # ── liveness ────────────────────────────────────────────────────────────

    def _on_background_done(self, task: asyncio.Task[None]) -> None:
        """The heartbeat and the tick run for ever. One that ends with an error leaves a worker that keeps claiming
        jobs it can no longer keep (each loses its lease and burns an attempt), so end the process and let Docker
        start a healthy one. A task cancelled on purpose (shutdown) is not a failure."""
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.critical(
                "background task %s died (%s: %s); exiting so that the container restarts",
                task.get_name(),
                type(error).__name__,
                error,
            )
            os._exit(STALLED_EXIT_CODE)

    async def _tick_loop(self) -> None:
        while True:
            self._liveness.beat()
            metrics.WORKER_LAST_LOOP.labels(worker=self.name).set(time.time())
            await asyncio.sleep(1.0)

    async def _heartbeat_loop(self) -> None:
        interval = self._settings.jobs_heartbeat_seconds
        while True:
            await asyncio.sleep(interval)
            # The jobs running *now*. They are judged against the answer to a query that starts after this line, so
            # a job claimed while the query is in flight (and therefore absent from its answer) is not mistaken
            # for one that was taken away.
            running = dict(self._running)
            if not running:
                continue
            try:
                owned = await asyncio.to_thread(
                    self._repo.heartbeat,
                    self.name,
                    lease_seconds=self._settings.jobs_lease_seconds,
                    job_ids=list(running),
                )
            except Exception as exc:
                logger.warning(
                    "heartbeat failed (%s); leases may expire if this continues", type(exc).__name__
                )
                continue
            for job_id, ctx in running.items():
                info = owned.get(job_id)
                if info is None or info["attempt"] != ctx.attempt:
                    ctx.lost.set()  # the job was taken from us
                elif info["cancel_requested"]:
                    ctx.cancel.set()

    # ── the slot loop ───────────────────────────────────────────────────────

    async def _next_message(self, channel: Any) -> tuple[Any, str | None]:
        for queue_name in self._queues:  # in priority order
            if self._lane_full(queue_name):
                continue
            queue = await channel.get_queue(queue_name, ensure=True)
            message = await queue.get(no_ack=False, fail=False, timeout=5)
            if message is not None:
                return message, queue_name
        return None, None

    async def _slot(self, connection: Any, index: int) -> None:
        channel = None
        idle = POLL_MIN
        while not self._stop.is_set():
            if time.monotonic() < self._db_down_until:
                await self._sleep(1.0)
                continue
            try:
                if channel is None or channel.is_closed:
                    channel = await connection.channel()
                    await channel.set_qos(prefetch_count=1)
                    await check_topology(channel, self._queues)
                message, selected_queue = await self._next_message(channel)
                if message is None:
                    await self._sleep(idle)
                    idle = min(self._poll_max, idle * 2)
                    continue
                idle = POLL_MIN
                await self._process(message, queue_name=selected_queue)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # connection trouble is routine and just retried; anything else is a bug and needs its traceback
                routine = isinstance(exc, (AMQPError, ConnectionError, OSError))
                logger.warning(
                    "slot %d: %s; reopening the channel",
                    index,
                    type(exc).__name__,
                    exc_info=not routine,
                )
                channel = None
                await self._sleep(2.0)

    def _lane_full(self, queue_name: str) -> bool:
        """Cheap pre-check so that a lane at its cap is not even asked for messages (the claim enforces it hard)."""
        lane = queue_name.removeprefix("q.")
        limit = LANE_LIMITS.get(lane)
        return (
            limit is not None
            and sum(1 for c in self._running.values() if c.job.lane == lane) >= limit
        )

    async def _sleep(self, seconds: float) -> None:
        await wait_or_stop(self._stop, seconds)

    # ── one message ─────────────────────────────────────────────────────────

    async def _process(self, message: Any, *, queue_name: str | None = None) -> None:
        try:
            envelope = parse_dispatch(message.body)
        except (MalformedMessage, UnsupportedSchema) as exc:
            logger.exception(
                "unreadable dispatch message (%s): rejecting to the dead-letter queue", exc
            )
            await message.reject(requeue=False)
            return

        lane = queue_name.removeprefix("q.") if queue_name else self._lane_of(message)
        try:
            job = await asyncio.to_thread(
                self._repo.claim,
                envelope.job_id,
                envelope.attempt,
                self.name,
                lease_seconds=self._settings.jobs_lease_seconds,
                lane_limit=LANE_LIMITS.get(lane),
            )
        except LaneBusy:
            await message.nack(requeue=True)  # rare race: another worker took the last slot first
            await self._sleep(1.0)
            return
        except Exception as exc:
            # Postgres is unreachable: put the message back and stop asking until it answers again.
            logger.warning(
                "cannot claim %s (%s); pausing consumption", envelope.job_id, type(exc).__name__
            )
            await message.nack(requeue=True)
            await self._wait_for_database()
            return

        if job is None:
            # A duplicate, an older attempt's message, a cancelled or finished job: nothing to do.
            await message.ack()
            return
        with contextlib.suppress(Exception):
            await message.ack()  # if this fails the redelivery is refused by the next claim
        # The job is ours now: nothing after this point may stop the handler from running and its outcome from
        # being recorded, least of all a bookkeeping problem.
        with contextlib.suppress(Exception):
            metrics.JOB_QUEUE_WAIT.labels(lane=job.lane).observe(
                float(job.queue_wait_seconds or 0.0)
            )
        await self._run(job)

    @staticmethod
    def _lane_of(message: Any) -> str:
        return str(message.routing_key or "")

    async def _wait_for_database(self) -> None:
        delay = 1.0
        self._db_down_until = (
            time.monotonic() + delay
        )  # every slot stops asking for messages at once
        while not self._stop.is_set():
            self._db_down_until = time.monotonic() + delay
            try:
                await asyncio.to_thread(self._repo.ping)
                self._db_down_until = 0.0
                return
            except Exception:
                await self._sleep(delay)
                delay = min(30.0, delay * 2)

    # ── running the handler and recording how it went ───────────────────────

    async def _handle_run_exception(self, job: Job, exc: Exception) -> str:
        error = classify(exc)
        logger.warning(
            "job %s (%s) attempt %d failed: %s %s", job.job_id, job.job_type, job.attempt, error.code, error.detail[:200],
            exc_info=error.code == "unexpected",
        )  # fmt: skip
        if error.code == "unexpected":
            from ai_engineer_lab.core.sentry import capture_exception

            capture_exception(exc, error_code=error.code, job_type=job.job_type)
        delay = retry_delay(
            job.failures + 1,
            base=self._settings.jobs_retry_base_seconds,
            cap=self._settings.jobs_retry_cap_seconds,
            retry_after=error.retry_after,
        )
        new_state = await self._record(
            self._repo.fail_or_retry,
            job.job_id,
            job.attempt,
            error,
            delay_seconds=delay,
            # A busy model does not spend an attempt (jobs/errors.py ``spends_attempt``).
            count_failure=spends_attempt(
                error,
                attempt=job.attempt,
                failures=job.failures,
                free_retries=self._settings.jobs_busy_retries,
            ),
            actor=self.name,
        )
        if new_state is None:
            return "fenced"
        if new_state is JobState.RETRY_WAIT:
            metrics.JOB_RETRIES.labels(
                job_type=job.job_type, error_class=error.error_class.value
            ).inc()
            return "retried"
        return "failed"

    async def _run(self, job: Job) -> None:
        ctx = JobContext(job, self._repo)
        if self._stop.is_set():
            ctx.shutdown.set()
        self._running[job.job_id] = ctx
        log_token = bind_log_fields(
            job_id=job.job_id,
            job_type=job.job_type,
            attempt=job.attempt,
            correlation_id=job.correlation_id,
            worker=self.name,
        )
        metrics.WORKER_SLOTS_BUSY.labels(worker=self.name).set(len(self._running))
        started = time.monotonic()
        outcome = "completed"
        try:
            handler = get_handler(job.job_type)
            if handler is None:
                raise PermanentError(
                    "unknown_job_type", "This kind of job is not supported by the workers."
                )
            result = await asyncio.to_thread(handler, ctx)
            ctx.checkpoint()
            if not await self._record(self._repo.complete, job.job_id, job.attempt, result):
                outcome = "fenced"
                logger.warning(
                    "job %s attempt %d finished but no longer owns the job; result discarded",
                    job.job_id,
                    job.attempt,
                )
        except JobCancelled:
            await self._record(
                self._repo.confirm_cancelled, job.job_id, job.attempt, actor=self.name
            )
            outcome = "cancelled"
        except ShutdownRequested:
            await self._record(self._repo.release, job.job_id, job.attempt, actor=self.name)
            outcome = "released"
        except LeaseLost:
            outcome = "fenced"
            logger.warning(
                "job %s attempt %d lost its lease; stopping without recording",
                job.job_id,
                job.attempt,
            )
        except asyncio.CancelledError:
            # The shutdown grace ran out: hand the job back now, shielded so that a second cancel cannot skip it.
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    asyncio.to_thread(self._repo.release, job.job_id, job.attempt, actor=self.name)
                )
            outcome = "released"
            raise
        except Exception as exc:
            outcome = await self._handle_run_exception(job, exc)
        finally:
            unbind_log_fields(log_token)
            self._running.pop(job.job_id, None)
            metrics.WORKER_SLOTS_BUSY.labels(worker=self.name).set(len(self._running))
            metrics.JOBS_PROCESSED.labels(job_type=job.job_type, outcome=outcome).inc()
            metrics.JOB_DURATION.labels(job_type=job.job_type).observe(time.monotonic() - started)
            self.processed += 1

    async def _record(self, function: Any, *args: Any, **kwargs: Any) -> Any:
        """Write an outcome, riding out a short database outage. If it never comes back the lease expires and
        the reconciler retries the job; handlers are idempotent, so that is safe."""
        delay = 0.5
        deadline = time.monotonic() + self._settings.jobs_lease_seconds
        while True:
            try:
                return await asyncio.to_thread(function, *args, **kwargs)
            except Exception as exc:
                if time.monotonic() > deadline:
                    logger.exception(
                        "could not record the outcome of a job (%s); leaving it to the reconciler",
                        type(exc).__name__,
                    )
                    return None
                await asyncio.sleep(delay)
                delay = min(10.0, delay * 2)


def main() -> None:
    import argparse

    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    from ai_engineer_lab.core.logging_config import configure_service_logging

    parser = argparse.ArgumentParser(description="Run an async-jobs worker.")
    parser.add_argument(
        "--queues", required=True, help="comma-separated queue names, highest priority first"
    )
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--name", default=None)
    parser.add_argument(
        "--poll-max", type=float, default=1.0, help="longest idle wait between polls, in seconds"
    )
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")

    configure_service_logging()
    settings = get_settings()
    from ai_engineer_lab.core.sentry import init_sentry

    init_sentry(settings, service=args.name or "worker")
    with ConnectionPool(
        settings.postgres_tracking_uri,
        min_size=1,
        max_size=args.concurrency + 3,
        kwargs={"row_factory": dict_row},
        open=True,
    ) as pool:
        worker = Worker(
            settings,
            JobRepository(PooledDatabase(pool)),
            queues=[q.strip() for q in args.queues.split(",") if q.strip()],
            concurrency=args.concurrency,
            name=args.name,
            poll_max=args.poll_max,
        )
        metrics.serve(int(os.getenv("METRICS_PORT", "9464")))

        async def runner() -> None:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, worker.stop)
            await worker.run()

        asyncio.run(runner())


if __name__ == "__main__":
    main()
