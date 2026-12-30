"""Recording dead letters: what the broker gave up on, and what that means for the job.

A message ends up in ``q.dead`` when a worker kept crashing on it (delivery limit), it sat in a queue longer
than the queue's TTL, or a consumer rejected it as unreadable. Every dead letter is stored for inspection,
and the job it names is failed, unless that job has moved on since (finished, or a newer attempt exists).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.jobs.envelope import MalformedMessage, UnsupportedSchema, parse_dispatch
from ai_engineer_lab.jobs.lanes import DEAD_QUEUE
from ai_engineer_lab.jobs.repository import JobRepository
from ai_engineer_lab.messaging import metrics
from ai_engineer_lab.messaging.connection import wait_or_stop

logger = logging.getLogger(__name__)

KNOWN_REASONS = frozenset(
    {
        "delivery_limit",
        "expired",
        "rejected",
        "maxlen",
        "malformed",
        "unsupported_schema",
        "unknown",
    }
)


def _metric_reason(reason: str) -> str:
    base = reason.split(":")[0] or "unknown"
    return base if base in KNOWN_REASONS else "unknown"


def death_reason(headers: dict[str, Any]) -> str:
    """Why the broker dead-lettered the message: delivery_limit, expired, rejected, maxlen."""
    if headers.get("x-first-death-reason"):
        return str(headers["x-first-death-reason"])
    deaths = headers.get("x-death") or []
    if deaths and isinstance(deaths, list) and isinstance(deaths[0], dict):
        return str(deaths[0].get("reason", "unknown"))
    return "unknown"


def describe(body: bytes) -> tuple[str | None, int | None, str]:
    """(job_id, attempt, reason_suffix) from a dead message, tolerating anything."""
    try:
        message = parse_dispatch(body)
    except UnsupportedSchema:
        try:
            data = json.loads(body)
            raw_job_id = data.get("job_id")
            raw_attempt = data.get("attempt")
            job_id = raw_job_id if isinstance(raw_job_id, str) and raw_job_id else None
            attempt = raw_attempt if is_real_int(raw_attempt) else None
            return job_id, attempt, "unsupported_schema"
        except (ValueError, TypeError, AttributeError):
            return None, None, "unsupported_schema"
    except MalformedMessage:
        return None, None, "malformed"
    return message.job_id, message.attempt, ""


class DeadLetterRecorder:
    def __init__(self, repository: JobRepository) -> None:
        self._repo = repository

    async def handle(self, message: Any) -> str:
        headers = dict(message.headers or {})
        reason = death_reason(headers)
        job_id, attempt, suffix = describe(message.body)
        if suffix:
            reason = f"{reason}:{suffix}" if reason != "unknown" else suffix
        base_reason = _metric_reason(reason)
        action = await asyncio.to_thread(
            self._repo.record_dead_letter,
            job_id=job_id,
            attempt=attempt,
            reason=base_reason,
            queue=headers.get("x-first-death-queue"),
            routing_key=message.routing_key,
            headers=headers,
            body=message.body,
        )
        metrics.DEAD_LETTERS.labels(reason=base_reason).inc()
        logger.warning(
            "dead letter recorded: reason=%s job=%s attempt=%s action=%s",
            reason,
            job_id,
            attempt,
            action,
        )
        return action

    async def run(self, channel: Any, stop: asyncio.Event) -> None:
        """Consume ``q.dead`` until stopped. The message is acknowledged only after it is stored."""
        await channel.set_qos(prefetch_count=10)
        queue = await channel.get_queue(DEAD_QUEUE, ensure=True)
        backoff = 1.0
        async with queue.iterator() as messages:
            async for message in messages:
                try:
                    await self.handle(message)
                except Exception:
                    # The database is probably down. Put the message back and wait: it is not lost, and the
                    # reconciler republishes any job whose message was dead-lettered while we could not record it.
                    logger.exception("could not record a dead letter; will retry")
                    await message.nack(requeue=True)
                    await wait_or_stop(stop, backoff)
                    backoff = min(30.0, backoff * 2)
                else:
                    backoff = 1.0
                    await message.ack()
                if stop.is_set():
                    break
