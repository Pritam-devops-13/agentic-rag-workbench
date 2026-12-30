"""What exists in RabbitMQ: exchanges, queues, bindings and the policies that tune them.

Everything is declared the same way by every process (idempotently), so the broker heals itself after a
wipe or a restart without a manual step. Two rules keep that safe:

* Arguments that cannot change after a queue exists (type, dead-letter target, overflow behaviour) are set
  here, in code, and are identical everywhere. A different value would be refused by the broker (406).
* Everything an operator may want to tune later (delivery limit, TTL, length) is a **policy**, applied by
  ``scripts/broker_setup.py``, so it can change without deleting a queue.

Quorum queues are used for everything: they are replicated, persistent, and count redeliveries, which turns
a crash loop into a dead letter. On one node they give durability and poison handling, not high
availability; see docs/async_jobs.md.
"""

from __future__ import annotations

from typing import Any

from ai_engineer_lab.jobs.lanes import (
    ALL_LANES,
    DEAD_LETTER_EXCHANGE,
    DEAD_QUEUE,
    JOBS_EXCHANGE,
    queue_name,
)

WORK_QUEUE_PATTERN = r"^q\.(ingest|eval)\."
DEAD_QUEUE_PATTERN = r"^q\.dead$"

# Operator-tunable limits, applied as policies (see scripts/broker_setup.py).
WORK_POLICY: dict[str, Any] = {
    # Redeliveries of one message (worker crash loops) before it is dead-lettered. Needs an explicit consumer
    # prefetch to be enforced; every consumer sets one.
    "delivery-limit": 5,
    "max-length": 10_000,
    # Garbage collection of work nobody picked up for hours. The real deadline lives in PostgreSQL.
    "message-ttl": 6 * 60 * 60 * 1000,
}
DEAD_POLICY: dict[str, Any] = {
    "message-ttl": 14 * 24 * 60 * 60 * 1000,
    "max-length": 10_000,
    "overflow": "drop-head",
}


def work_queue_arguments() -> dict[str, Any]:
    return {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": DEAD_LETTER_EXCHANGE,
        # at-least-once dead-lettering: a message is not removed from its queue until the DLQ has it.
        "x-dead-letter-strategy": "at-least-once",
        # A full queue refuses new messages (the publisher is nacked and the outbox keeps the row), instead of
        # silently dropping the oldest work.
        "x-overflow": "reject-publish",
    }


def dead_queue_arguments() -> dict[str, Any]:
    return {"x-queue-type": "quorum"}


async def declare_topology(channel: Any) -> None:
    """Declare exchanges, queues and bindings. Safe to call from any process, any number of times."""
    import aio_pika

    dlx = await channel.declare_exchange(
        DEAD_LETTER_EXCHANGE, aio_pika.ExchangeType.DIRECT, durable=True
    )
    jobs = await channel.declare_exchange(JOBS_EXCHANGE, aio_pika.ExchangeType.DIRECT, durable=True)
    dead = await channel.declare_queue(DEAD_QUEUE, durable=True, arguments=dead_queue_arguments())
    for lane in ALL_LANES:
        queue = await channel.declare_queue(
            queue_name(lane), durable=True, arguments=work_queue_arguments()
        )
        await queue.bind(jobs, routing_key=lane.value)
        # a dead letter keeps its routing key, so one binding per lane collects them all in q.dead
        await dead.bind(dlx, routing_key=lane.value)


async def check_topology(channel: Any, queues: list[str] | None = None) -> None:
    """Fail if a queue is missing (passive declare). For consumers that are not allowed to create anything."""
    for name in queues or [queue_name(lane) for lane in ALL_LANES]:
        await channel.get_queue(name, ensure=True)
