"""Lanes: which queue a job goes to, so slow or low-priority work cannot block quick work.

A lane is both the routing key on the ``jobs`` exchange and (with a ``q.`` prefix) the queue name.
"""

from __future__ import annotations

from enum import StrEnum

JOBS_EXCHANGE = "jobs"
DEAD_LETTER_EXCHANGE = "jobs.dlx"
DEAD_QUEUE = "q.dead"


class Lane(StrEnum):
    INGEST_FAST = "ingest.fast"  # small documents: interactive, someone is waiting for them
    INGEST_BULK = "ingest.bulk"  # large documents: normal priority
    EVAL_JUDGE = "eval.judge"  # long, low priority, one at a time


def queue_name(lane: Lane | str) -> str:
    return f"q.{Lane(lane).value}"


ALL_LANES: tuple[Lane, ...] = tuple(Lane)


def ingest_lane(size_bytes: int, fast_max_bytes: int) -> Lane:
    return Lane.INGEST_FAST if size_bytes <= fast_max_bytes else Lane.INGEST_BULK
