"""Throwaway handlers for the integration and chaos tests. Loaded only when JOBS_ENABLE_TEST_HANDLERS=true."""

from __future__ import annotations

import os
import time
from typing import Any

from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import LeaseLost, PermanentError, TransientError
from ai_engineer_lab.jobs.registry import register


@register("test.echo")
def echo(ctx: JobContext) -> dict[str, Any]:
    ctx.progress("echoing", 1, 1)
    return {"echo": ctx.payload, "attempt": ctx.attempt}


@register("test.sleep")
def sleep(ctx: JobContext) -> dict[str, Any]:
    """Runs for payload['seconds'] in tenths of a second, checking for cancel and shutdown each time."""
    total = int(float(ctx.payload.get("seconds", 1)) * 10)
    for i in range(total):
        time.sleep(0.1)
        ctx.progress("sleeping", i + 1, total)
    return {"slept": total / 10}


@register("test.fail")
def fail(ctx: JobContext) -> dict[str, Any]:
    """Fails transiently until payload['succeed_on_attempt'], or permanently if payload['permanent']."""
    if ctx.payload.get("permanent"):
        raise PermanentError("document_unreadable", "This test job is meant to fail.")
    if ctx.attempt < int(ctx.payload.get("succeed_on_attempt", 10_000)):
        raise TransientError("database_unavailable", "This test job fails until its attempt number is high enough.",
                             retry_after=ctx.payload.get("retry_after"))  # fmt: skip
    return {"succeeded_on_attempt": ctx.attempt}


@register("test.crash")
def crash(ctx: JobContext) -> dict[str, Any]:
    """Kills the whole worker process (as an out-of-memory kill would) until payload['crash_until_attempt']."""
    if ctx.attempt < int(ctx.payload.get("crash_until_attempt", 2)):
        os._exit(137)
    return {"survived_attempt": ctx.attempt}


@register("test.lose_lease")
def lose_lease(ctx: JobContext) -> dict[str, Any]:
    """Behaves as a worker that wrongly believes it has lost the job: it stops without recording any outcome, so the
    row stays RUNNING in the database. Until payload['succeed_on_attempt'] (default 2), then it succeeds."""
    if ctx.attempt < int(ctx.payload.get("succeed_on_attempt", 2)):
        raise LeaseLost(ctx.job.job_id)
    return {"survived_attempt": ctx.attempt}


@register("test.effect")
def effect(ctx: JobContext) -> dict[str, Any]:
    """A business side effect that must happen once however often the job is delivered: one row per job.

    ``runs`` counts how many times the handler body executed, so tests can tell duplicate deliveries (runs > 1
    is allowed, rows > 1 is not) apart.
    """
    with ctx.database.connection() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS async_test_effects (job_id uuid PRIMARY KEY, runs integer NOT NULL)"
        )
        conn.execute(
            "INSERT INTO async_test_effects (job_id, runs) VALUES (%s, 1) "
            "ON CONFLICT (job_id) DO UPDATE SET runs = async_test_effects.runs + 1",
            (ctx.job.job_id,),
        )
    time.sleep(float(ctx.payload.get("seconds", 0)))
    return {"done": True}
