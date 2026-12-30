"""Check the invariants that must hold at any quiet moment, however much went wrong before.

Used by the integration tests, by the chaos tests (which end every scenario with it) and by
``scripts/audit_jobs.py`` as an operator tool. It reads only, and returns one line per violation: an empty
list means the system is consistent.
"""

from __future__ import annotations

from typing import Any

from ai_engineer_lab.jobs.repository import Database
from ai_engineer_lab.jobs.states import TRANSITIONS, JobState

_LEGAL = {(old.value, new.value) for old, targets in TRANSITIONS.items() for new in targets}


_SIMPLE_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "SELECT job_id, state FROM async_jobs WHERE state = 'RUNNING' AND (locked_by IS NULL OR lease_expires_at IS NULL)",
        "{job_id}: RUNNING without a lease holder",
    ),
    (
        "SELECT job_id, state FROM async_jobs WHERE state <> 'RUNNING' AND (locked_by IS NOT NULL OR lease_expires_at IS NOT NULL)",
        "{job_id}: {state} still holds a lease",
    ),
    (
        "SELECT job_id, state FROM async_jobs WHERE state IN ('COMPLETED','FAILED','CANCELLED') AND finished_at IS NULL",
        "{job_id}: {state} without a finish time",
    ),
    (
        "SELECT job_id, state FROM async_jobs WHERE state IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT') AND finished_at IS NOT NULL",
        "{job_id}: {state} but marked finished",
    ),
    # a file is kept only for jobs that can still use it
    (
        "SELECT b.job_id, j.state FROM async_job_blobs b JOIN async_jobs j USING (job_id) "
        "WHERE j.state IN ('COMPLETED','CANCELLED') OR NOT j.has_blob",
        "{job_id}: a stored file outlived its job ({state})",
    ),
    (
        "SELECT j.job_id FROM async_jobs j LEFT JOIN async_job_blobs b USING (job_id) "
        "WHERE j.has_blob AND b.job_id IS NULL AND j.state IN ('PENDING','QUEUED','RUNNING','RETRY_WAIT')",
        "{job_id}: an active job lost its file",
    ),
    (
        """
            SELECT o.id, j.job_id, j.state FROM async_outbox o JOIN async_jobs j USING (job_id)
            WHERE o.published_at IS NULL AND j.state IN ('COMPLETED','CANCELLED','FAILED')
            """,
        "{job_id}: {state} still has an unpublished dispatch (outbox row {id})",
    ),
)


def _audit_event_history(rows_fn: Any, problems: list[str]) -> None:
    previous: dict[str, str | None] = {}
    for r in rows_fn(
        "SELECT job_id, from_state, to_state, event_type, seq FROM async_job_events ORDER BY job_id, seq"
    ):
        job = str(r["job_id"])
        if r["to_state"] is None:
            continue
        if r["from_state"] is not None and (r["from_state"], r["to_state"]) not in _LEGAL:
            problems.append(
                f"{job}: illegal recorded move {r['from_state']} -> {r['to_state']} (event {r['seq']})"
            )
        last = previous.get(job)
        if r["from_state"] is not None and last is not None and r["from_state"] != last:
            problems.append(
                f"{job}: history jumps from {last} to {r['from_state']} (event {r['seq']})"
            )
        previous[job] = r["to_state"]
    for r in rows_fn("SELECT job_id, state FROM async_jobs"):
        last = previous.get(str(r["job_id"]))
        if last is not None and last != r["state"]:
            problems.append(
                f"{r['job_id']}: last recorded state {last} differs from the job's state {r['state']}"
            )


def audit(database: Database, *, grace_seconds: float = 120.0) -> list[str]:
    """``grace_seconds`` is how old an in-flight inconsistency must be before it counts: a job is legitimately
    between two states for a moment while the relay or a worker is mid-way through its transaction."""
    problems: list[str] = []
    with database.connection() as conn, conn.cursor() as cur:

        def rows(sql: str, *params: Any) -> list[dict[str, Any]]:
            cur.execute(sql, params)
            return list(cur.fetchall())

        for sql, template in _SIMPLE_CHECKS:
            problems.extend(template.format(**r) for r in rows(sql))

        # a job waiting for a worker must have a message on its way
        for r in rows(
            """
            SELECT j.job_id, j.state FROM async_jobs j
            WHERE j.state IN ('PENDING','RETRY_WAIT') AND coalesce(j.queued_at, j.created_at) < now() - make_interval(secs => %s)
              AND NOT EXISTS (SELECT 1 FROM async_outbox o WHERE o.job_id = j.job_id AND o.published_at IS NULL)
            """,
            grace_seconds,
        ):
            problems.append(f"{r['job_id']}: {r['state']} with no pending dispatch (lost job)")

        # the recorded history must be a legal path
        _audit_event_history(rows, problems)
    return problems


def summary(database: Database) -> dict[str, int]:
    with database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT state, count(*) AS n FROM async_jobs GROUP BY state")
        counts = {s.value: 0 for s in JobState}
        counts.update({r["state"]: r["n"] for r in cur.fetchall()})
        return counts
