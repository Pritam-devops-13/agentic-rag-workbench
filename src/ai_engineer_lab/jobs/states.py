"""Job states and the only transitions between them.

The same table is enforced three times: here (``can_transition``, used by tests and the API), in
every repository UPDATE (compare-and-set on the expected state), and in a database trigger created
from this table by the migration, so a manual UPDATE cannot create an impossible history either.
"""

from __future__ import annotations

from enum import StrEnum


class JobState(StrEnum):
    PENDING = "PENDING"  # row written (with its outbox message), not yet confirmed by the broker
    QUEUED = "QUEUED"  # the broker holds the dispatch message
    RUNNING = "RUNNING"  # a worker holds the lease
    RETRY_WAIT = "RETRY_WAIT"  # failed transiently; a new dispatch is scheduled for next_run_at
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    # A worker may claim straight from PENDING or RETRY_WAIT: it can win the race against the relay's
    # own PENDING -> QUEUED confirmation, and that must not lose the job.
    JobState.PENDING: frozenset(
        {JobState.QUEUED, JobState.RUNNING, JobState.CANCELLED, JobState.FAILED}
    ),
    JobState.QUEUED: frozenset({JobState.RUNNING, JobState.CANCELLED, JobState.FAILED}),
    JobState.RUNNING: frozenset(
        {JobState.COMPLETED, JobState.RETRY_WAIT, JobState.FAILED, JobState.CANCELLED}
    ),
    JobState.RETRY_WAIT: frozenset(
        {JobState.QUEUED, JobState.RUNNING, JobState.CANCELLED, JobState.FAILED}
    ),
    # Only an explicit admin replay leaves FAILED.
    JobState.FAILED: frozenset({JobState.PENDING}),
    JobState.COMPLETED: frozenset(),
    JobState.CANCELLED: frozenset(),
}

# A job in one of these states is waiting for, or being given to, a worker.
CLAIMABLE_STATES: tuple[JobState, ...] = (JobState.PENDING, JobState.QUEUED, JobState.RETRY_WAIT)
ACTIVE_STATES: tuple[JobState, ...] = (*CLAIMABLE_STATES, JobState.RUNNING)
TERMINAL_STATES: tuple[JobState, ...] = (
    JobState.COMPLETED,
    JobState.CANCELLED,
)  # FAILED can be replayed


def can_transition(current: JobState | str, new: JobState | str) -> bool:
    return JobState(new) in TRANSITIONS[JobState(current)]


def sql_list(states: tuple[JobState, ...] | list[JobState]) -> str:
    """``'PENDING','QUEUED'`` for use inside an SQL ``IN (...)`` (the values are our own constants)."""
    return ",".join(f"'{state.value}'" for state in states)
