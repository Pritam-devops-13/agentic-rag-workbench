"""Every read and write of async job state, in one place.

Rules that make the system safe to run with several workers, relays and API replicas:

* **Compare-and-set.** Every state change is one ``UPDATE ... WHERE state = <expected> AND attempt = <n>``. If
  it matches no row somebody else already moved the job, and the caller drops its result. Nothing here reads a
  state, decides in Python, and then writes.
* **One transaction per change.** The state change, its ``async_job_events`` row and any ``async_outbox`` row
  commit together, so a job can never be queued without its message, or have a message without its job.
* **Database time.** Leases and delays use ``now()`` of the database, never a worker's clock.
* **The job row is the truth.** Messages only wake workers up.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ai_engineer_lab.jobs.backoff import retry_delay
from ai_engineer_lab.jobs.envelope import dispatch_body
from ai_engineer_lab.jobs.errors import BlobExpired, JobError, TransientError
from ai_engineer_lab.jobs.lanes import JOBS_EXCHANGE
from ai_engineer_lab.jobs.states import ACTIVE_STATES, CLAIMABLE_STATES, JobState, sql_list

_CLAIMABLE = sql_list(CLAIMABLE_STATES)
_ACTIVE = sql_list(list(ACTIVE_STATES))
_DELETE_JOB_BLOB = "DELETE FROM async_job_blobs WHERE job_id = %s"
_OUTBOX_JOB_FAILED = "job failed"
_OUTBOX_JOB_CANCELLED = "job cancelled"


class LaneBusy(Exception):
    """The lane is already running as many jobs as it is allowed to. The message must stay in the queue."""


class Database(Protocol):
    def connection(self) -> Any:  # a context manager yielding a psycopg connection (dict rows)
        ...


class ConnectingDatabase:
    """A fresh connection per use: what the API does everywhere else in this project."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with psycopg.connect(self._conninfo, row_factory=dict_row) as conn:
            yield conn


class PooledDatabase:
    """A small pool, for the long-running workers and relay (``psycopg_pool.ConnectionPool``)."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self._pool.connection() as conn:
            yield conn


@dataclass(frozen=True)
class Job:
    job_id: str
    tenant_id: str
    job_type: str
    lane: str
    state: JobState
    created_by: str
    payload: dict[str, Any]
    attempt: int
    failures: int
    max_attempts: int
    progress: dict[str, Any]
    result: dict[str, Any] | None
    error: dict[str, Any] | None
    correlation_id: str | None
    created_at: datetime
    queued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    next_run_at: datetime | None
    deadline_at: datetime | None
    cancel_requested: bool
    has_blob: bool
    version: int
    locked_by: str | None = None
    lease_expires_at: datetime | None = None
    idempotency_key: str | None = None
    queue_wait_seconds: float | None = field(default=None, compare=False)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Job:
        data: dict[str, Any] = {name: row.get(name) for name in cls.__dataclass_fields__}
        data["job_id"] = str(row["job_id"])
        data["state"] = JobState(row["state"])
        if row.get("queue_wait_seconds") is not None:
            data["queue_wait_seconds"] = float(
                row["queue_wait_seconds"]
            )  # PostgreSQL numeric arrives as Decimal
        return cls(**data)

    def public(self) -> dict[str, Any]:
        """What a client may see: no worker names, leases or internal ids."""
        return {
            "job_id": self.job_id,
            "type": self.job_type,
            "title": str(self.payload["title"])[:200] if self.payload.get("title") else None,
            "state": self.state.value,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "progress": self.progress,
            "result": self.result,
            "error": {
                k: v for k, v in (self.error or {}).items() if k in {"code", "message", "class"}
            }
            or None,
            "cancel_requested": self.cancel_requested,
            "created_at": self.created_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "next_run_at": self.next_run_at.isoformat() if self.next_run_at else None,
            "version": self.version,
        }


@dataclass(frozen=True)
class CreatedJob:
    job: Job
    created: bool  # False: an identical job was already in flight and is returned instead


@dataclass(frozen=True)
class OutboxRow:
    id: int
    message_id: str
    job_id: str | None
    exchange: str
    routing_key: str
    body: dict[str, Any]
    headers: dict[str, Any]
    attempts: int


def _event(
    cur: psycopg.Cursor,
    job_id: Any,
    event_type: str,
    *,
    from_state: str | None = None,
    to_state: str | None = None,
    attempt: int | None = None,
    actor: str | None = None,
    correlation_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    cur.execute(
        """
        INSERT INTO async_job_events (job_id, event_type, from_state, to_state, attempt, actor, correlation_id, detail)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            job_id,
            event_type,
            from_state,
            to_state,
            attempt,
            actor,
            correlation_id,
            Jsonb(detail or {}),
        ),
    )


def _outbox(
    cur: psycopg.Cursor,
    *,
    job_id: Any,
    job_type: str,
    lane: str,
    attempt: int,
    correlation_id: str | None,
    delay_seconds: float = 0.0,
) -> str:
    message_id = str(uuid.uuid4())
    body = dispatch_body(
        job_id=str(job_id),
        job_type=job_type,
        attempt=attempt,
        correlation_id=correlation_id,
        message_id=message_id,
    )
    cur.execute(
        """
        INSERT INTO async_outbox (message_id, job_id, exchange, routing_key, body, headers, available_at)
        VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s))
        """,
        (
            message_id,
            job_id,
            JOBS_EXCHANGE,
            lane,
            Jsonb(body),
            Jsonb({"correlation_id": correlation_id, "schema_version": body["schema_version"]}),
            delay_seconds,
        ),
    )
    return message_id


def _close_outbox(
    cur: psycopg.Cursor, job_id: Any, reason: str, *, attempt: int | None = None
) -> None:
    """Mark the job's not-yet-sent dispatches as handled, so the relay never sends a message nobody needs.
    With ``attempt``, only that attempt's messages."""
    cur.execute(
        """
        UPDATE async_outbox SET published_at = now(), locked_until = NULL, last_error = %s
        WHERE job_id = %s AND published_at IS NULL AND (%s::int IS NULL OR (body->>'attempt')::int = %s::int)
        """,
        (reason, job_id, attempt, attempt),
    )


def _error_json(error: JobError, *, reference: str | None) -> dict[str, Any]:
    message = error.safe_message
    if reference:
        message = f"{message} Reference: {reference}"
    return {"code": error.code, "message": message, "class": error.error_class.value}


class JobRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    # ── creating ────────────────────────────────────────────────────────────

    def create_job(
        self,
        *,
        tenant_id: str,
        job_type: str,
        lane: str,
        created_by: str,
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 4,
        blob: bytes | None = None,
        blob_sha256: str | None = None,
        correlation_id: str | None = None,
        deadline_seconds: float | None = None,
    ) -> CreatedJob:
        """Write the job, its file, its first event and its dispatch message in ONE transaction."""
        job_id = uuid.uuid4()
        for _ in range(3):
            with self._db.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO async_jobs (job_id, tenant_id, job_type, lane, state, created_by, idempotency_key,
                                            payload, max_attempts, correlation_id, has_blob, deadline_at)
                    VALUES (%s, %s, %s, %s, 'PENDING', %s, %s, %s, %s, %s, %s,
                            CASE WHEN %s::float8 IS NULL THEN NULL ELSE now() + make_interval(secs => %s::float8) END)
                    ON CONFLICT (tenant_id, created_by, idempotency_key)
                        WHERE idempotency_key IS NOT NULL AND state IN ({_ACTIVE})
                    DO NOTHING
                    RETURNING *
                    """,
                    (
                        job_id,
                        tenant_id,
                        job_type,
                        lane,
                        created_by,
                        idempotency_key,
                        Jsonb(payload or {}),
                        max_attempts,
                        correlation_id,
                        blob is not None,
                        deadline_seconds,
                        deadline_seconds,
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    # An identical job is in flight: return it. If it finished between the insert and this
                    # select, nothing is found and the loop inserts again.
                    cur.execute(
                        f"""
                        SELECT * FROM async_jobs
                        WHERE tenant_id = %s AND created_by = %s AND idempotency_key = %s AND state IN ({_ACTIVE})
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        (tenant_id, created_by, idempotency_key),
                    )
                    existing = cur.fetchone()
                    if existing is not None:
                        return CreatedJob(Job.from_row(existing), created=False)
                    continue
                if blob is not None:
                    cur.execute(
                        "INSERT INTO async_job_blobs (job_id, content, sha256, size_bytes) VALUES (%s, %s, %s, %s)",
                        (job_id, blob, blob_sha256 or "", len(blob)),
                    )
                _event(
                    cur,
                    job_id,
                    "created",
                    to_state="PENDING",
                    attempt=1,
                    actor=created_by,
                    correlation_id=correlation_id,
                    detail={"type": job_type, "lane": lane},
                )
                _outbox(
                    cur,
                    job_id=job_id,
                    job_type=job_type,
                    lane=lane,
                    attempt=1,
                    correlation_id=correlation_id,
                )
                return CreatedJob(Job.from_row(row), created=True)
        raise RuntimeError("could not create the job: the idempotency key kept changing state")

    # ── reading ─────────────────────────────────────────────────────────────

    def get_job(self, job_id: str, *, tenant_id: str | None = None) -> Job | None:
        """``tenant_id`` is required for anything reachable from the API: a job of another organization is
        reported as missing. Workers pass no tenant because the message only names the job."""
        query = "SELECT * FROM async_jobs WHERE job_id = %s"
        params: list[Any] = [job_id]
        if tenant_id is not None:
            query += " AND tenant_id = %s"
            params.append(tenant_id)
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(query, params)
            row = cur.fetchone()
        return Job.from_row(row) if row else None

    def list_jobs(
        self,
        *,
        tenant_id: str,
        created_by: str | None = None,
        active_only: bool = False,
        states: list[str] | None = None,
        job_type: str | None = None,
        limit: int = 50,
    ) -> list[Job]:
        clauses: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if created_by is not None:
            clauses.append("created_by = %s")
            params.append(created_by)
        if active_only:
            clauses.append(f"state IN ({_ACTIVE})")
        if states:
            clauses.append("state = ANY(%s)")
            params.append(states)
        if job_type:
            clauses.append("job_type = %s")
            params.append(job_type)
        params.append(max(1, min(limit, 200)))
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT * FROM async_jobs WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT %s",
                params,
            )
            return [Job.from_row(row) for row in cur.fetchall()]

    def collection_version(self, *, tenant_id: str, created_by: str | None) -> str:
        """A cheap fingerprint of the caller's active jobs, for ETag/304 when polling."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT count(*) AS n, coalesce(sum(version), 0) AS v, coalesce(max(updated_at)::text, '') AS t
                FROM async_jobs
                WHERE tenant_id = %s AND (%s::text IS NULL OR created_by = %s) AND state IN ({_ACTIVE})
                """,
                (tenant_id, created_by, created_by),
            )
            row = cur.fetchone()
        return f"{row['n']}-{row['v']}-{row['t']}"

    def events(
        self,
        job_id: str,
        *,
        after_seq: int = 0,
        limit: int = 200,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT e.seq, e.ts, e.event_type, e.from_state, e.to_state, e.attempt, e.actor, e.detail "
            "FROM async_job_events e"
        )
        params: list[Any] = []
        if tenant_id is not None:
            query += " JOIN async_jobs j USING (job_id) WHERE e.job_id = %s AND j.tenant_id = %s AND e.seq > %s"
            params.extend((job_id, tenant_id, after_seq))
        else:
            query += " WHERE e.job_id = %s AND e.seq > %s"
            params.extend((job_id, after_seq))
        query += " ORDER BY e.seq LIMIT %s"
        params.append(limit)
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(query, params)
            return [{**row, "ts": row["ts"].isoformat()} for row in cur.fetchall()]

    def blob(self, job_id: str, *, tenant_id: str | None = None) -> bytes | None:
        query = "SELECT b.content FROM async_job_blobs b"
        params: list[Any] = [job_id]
        if tenant_id is not None:
            query += " JOIN async_jobs j USING (job_id) WHERE b.job_id = %s AND j.tenant_id = %s"
            params.append(tenant_id)
        else:
            query += " WHERE b.job_id = %s"
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(query, params)
            row = cur.fetchone()
        return bytes(row["content"]) if row else None

    def put_blob(self, job_id: str, attempt: int, content: bytes, sha256: str) -> bool:
        """Store or replace the job's file from inside the running job (a handler's own snapshot, such as the set of
        samples it is judging). Only the attempt that owns the job may write it; False means it no longer does.

        Kept while the job is unfinished or failed (so a retry or a replay resumes from it) and deleted with the
        job's completion or cancellation, like an uploaded file."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_jobs SET has_blob = true, blob_purged_at = NULL, version = version + 1, updated_at = now()
                WHERE job_id = %s AND attempt = %s AND state = 'RUNNING' RETURNING job_id
                """,
                (job_id, attempt),
            )
            if cur.fetchone() is None:
                return False
            cur.execute(
                """
                INSERT INTO async_job_blobs (job_id, content, sha256, size_bytes) VALUES (%s, %s, %s, %s)
                ON CONFLICT (job_id) DO UPDATE SET content = EXCLUDED.content, sha256 = EXCLUDED.sha256,
                    size_bytes = EXCLUDED.size_bytes
                """,
                (job_id, content, sha256, len(content)),
            )
            return True

    def count_active(self, tenant_id: str) -> int:
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT count(*) AS n FROM async_jobs WHERE tenant_id = %s AND state IN ({_ACTIVE})",
                (tenant_id,),
            )
            return int(cur.fetchone()["n"])

    def pending_blob_bytes(self) -> int:
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT coalesce(sum(size_bytes), 0) AS n FROM async_job_blobs")
            return int(cur.fetchone()["n"])

    # ── running a job (workers) ─────────────────────────────────────────────

    def ping(self) -> None:
        """Raise if the database cannot be reached (used to pause consuming during an outage)."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")

    def running_in_lane(self, lane: str) -> int:
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM async_jobs WHERE lane = %s AND state = 'RUNNING'",
                (lane,),
            )
            return int(cur.fetchone()["n"])

    def claim(
        self,
        job_id: str,
        attempt: int,
        worker_id: str,
        *,
        lease_seconds: float,
        lane_limit: int | None = None,
    ) -> Job | None:
        """PENDING/QUEUED/RETRY_WAIT -> RUNNING for exactly this attempt. None means: somebody else has it, it
        was cancelled or finished, this is an older attempt's message, or its deadline passed. The caller
        drops the message. ``LaneBusy`` means the job is fine but its lane is at its concurrency cap: the
        message must stay in the queue."""
        with self._db.connection() as conn, conn.cursor() as cur:
            if lane_limit is not None:
                # A hard cap for lanes that must not run in parallel (the judge hits the same model). The
                # advisory lock makes check-then-claim atomic across every worker process.
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('async_lane:' || lane)) FROM async_jobs WHERE job_id = %s",
                    (job_id,),
                )
                cur.execute(
                    "SELECT count(*) AS n FROM async_jobs "
                    "WHERE state = 'RUNNING' AND lane = (SELECT lane FROM async_jobs WHERE job_id = %s)",
                    (job_id,),
                )
                if cur.fetchone()["n"] >= lane_limit:
                    # only a *runnable* job is busy-blocked; a stale message must still be dropped
                    cur.execute(
                        f"SELECT 1 FROM async_jobs WHERE job_id = %s AND attempt = %s AND state IN ({_CLAIMABLE})",
                        (job_id, attempt),
                    )
                    if cur.fetchone():
                        raise LaneBusy(job_id)
            cur.execute(
                f"""
                UPDATE async_jobs SET
                    state = 'RUNNING', locked_by = %s, heartbeat_at = now(),
                    lease_expires_at = now() + make_interval(secs => %s),
                    started_at = coalesce(started_at, now()), next_run_at = NULL,
                    version = version + 1, updated_at = now()
                WHERE job_id = %s AND attempt = %s AND state IN ({_CLAIMABLE})
                  AND NOT cancel_requested AND (deadline_at IS NULL OR deadline_at > now())
                RETURNING *, extract(epoch FROM (now() - coalesce(queued_at, created_at))) AS queue_wait_seconds
                """,
                (worker_id, lease_seconds, job_id, attempt),
            )
            row = cur.fetchone()
            if row is None:
                return None
            _close_outbox(cur, job_id, "claimed before it was sent", attempt=attempt)
            _event(
                cur,
                job_id,
                "started",
                to_state="RUNNING",
                attempt=attempt,
                actor=worker_id,
                correlation_id=row["correlation_id"],
                detail={"queue_wait_seconds": round(float(row["queue_wait_seconds"] or 0), 3)},
            )
            return Job.from_row(row)

    def heartbeat(
        self, worker_id: str, *, lease_seconds: float, job_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        """Extend the leases of ``job_ids`` (the jobs this worker is *running right now*), in one statement.
        Returns, per job it still owns, the attempt and whether a cancel was requested; a job missing from the
        answer was taken from this worker.

        Only the listed jobs are renewed, never "everything locked by this worker": a job whose handler stopped
        without recording an outcome must not keep a lease that the heartbeat renews for ever. Its lease runs
        out and the reconciler retries it."""
        if not job_ids:
            return {}
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_jobs SET heartbeat_at = now(), lease_expires_at = now() + make_interval(secs => %s)
                WHERE locked_by = %s AND state = 'RUNNING' AND job_id = ANY(%s::uuid[])
                RETURNING job_id, attempt, cancel_requested
                """,
                (lease_seconds, worker_id, list(job_ids)),
            )
            return {
                str(r["job_id"]): {
                    "attempt": r["attempt"],
                    "cancel_requested": r["cancel_requested"],
                }
                for r in cur.fetchall()
            }

    def set_progress(
        self, job_id: str, attempt: int, progress: dict[str, Any], *, event: str | None = None
    ) -> bool:
        """Record progress. False means this attempt no longer owns the job (stop working)."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_jobs SET progress = %s, version = version + 1, updated_at = now()
                WHERE job_id = %s AND attempt = %s AND state = 'RUNNING' RETURNING correlation_id
                """,
                (Jsonb(progress), job_id, attempt),
            )
            row = cur.fetchone()
            if row is None:
                return False
            if event:
                _event(
                    cur,
                    job_id,
                    event,
                    attempt=attempt,
                    correlation_id=row["correlation_id"],
                    detail=progress,
                )
            return True

    def complete(self, job_id: str, attempt: int, result: dict[str, Any]) -> bool:
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_jobs SET state = 'COMPLETED', result = %s, error = NULL, finished_at = now(),
                    locked_by = NULL, lease_expires_at = NULL, has_blob = false, cancel_requested = false,
                    progress = progress || '{"percent": 100}'::jsonb, version = version + 1, updated_at = now()
                WHERE job_id = %s AND attempt = %s AND state = 'RUNNING' RETURNING correlation_id
                """,
                (Jsonb(result), job_id, attempt),
            )
            row = cur.fetchone()
            if row is None:
                return False
            cur.execute(_DELETE_JOB_BLOB, (job_id,))
            _close_outbox(cur, job_id, "job completed")
            _event(
                cur,
                job_id,
                "completed",
                from_state="RUNNING",
                to_state="COMPLETED",
                attempt=attempt,
                correlation_id=row["correlation_id"],
                detail=result,
            )
            return True

    def fail_or_retry(
        self,
        job_id: str,
        attempt: int,
        error: JobError,
        *,
        delay_seconds: float,
        count_failure: bool = True,
        actor: str | None = None,
    ) -> JobState | None:
        """The attempt failed. Permanent error or spent budget: FAILED. Otherwise: RETRY_WAIT with a new dispatch
        scheduled ``delay_seconds`` from now. Returns the new state, or None if this attempt no longer owns the
        job."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM async_jobs WHERE job_id = %s AND attempt = %s AND state = 'RUNNING' FOR UPDATE",
                (job_id, attempt),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return self._fail_or_retry_locked(
                cur,
                row,
                error,
                delay_seconds=delay_seconds,
                count_failure=count_failure,
                actor=actor,
            )

    def _fail_or_retry_locked(
        self,
        cur: psycopg.Cursor,
        row: dict[str, Any],
        error: JobError,
        *,
        delay_seconds: float,
        count_failure: bool,
        actor: str | None,
    ) -> JobState:
        job_id, attempt = row["job_id"], row["attempt"]
        failures = row["failures"] + (1 if count_failure else 0)
        permanent = error.error_class.value == "permanent"
        error_json = _error_json(error, reference=row["correlation_id"])
        if permanent or failures >= row["max_attempts"]:
            cur.execute(
                """
                UPDATE async_jobs SET state = 'FAILED', failures = %s, error = %s, finished_at = now(),
                    locked_by = NULL, lease_expires_at = NULL, version = version + 1, updated_at = now()
                WHERE job_id = %s
                """,
                (failures, Jsonb(error_json), job_id),
            )
            _close_outbox(cur, job_id, _OUTBOX_JOB_FAILED)
            _event(
                cur,
                job_id,
                "failed",
                from_state="RUNNING",
                to_state="FAILED",
                attempt=attempt,
                actor=actor,
                correlation_id=row["correlation_id"],
                detail={**error_json, "failures": failures, "log_detail": error.detail[:300]},
            )
            return JobState.FAILED
        cur.execute(
            """
            UPDATE async_jobs SET state = 'RETRY_WAIT', attempt = attempt + 1, failures = %s, error = %s,
                locked_by = NULL, lease_expires_at = NULL, next_run_at = now() + make_interval(secs => %s),
                version = version + 1, updated_at = now()
            WHERE job_id = %s
            """,
            (failures, Jsonb(error_json), delay_seconds, job_id),
        )
        _event(
            cur,
            job_id,
            "retry_scheduled",
            from_state="RUNNING",
            to_state="RETRY_WAIT",
            attempt=attempt,
            actor=actor,
            correlation_id=row["correlation_id"],
            detail={
                **error_json,
                "failures": failures,
                "retry_in_seconds": round(delay_seconds, 1),
            },
        )
        _outbox(
            cur,
            job_id=job_id,
            job_type=row["job_type"],
            lane=row["lane"],
            attempt=attempt + 1,
            correlation_id=row["correlation_id"],
            delay_seconds=delay_seconds,
        )
        return JobState.RETRY_WAIT

    def release(self, job_id: str, attempt: int, *, actor: str | None = None) -> bool:
        """A worker is shutting down cleanly: hand the job back at once, without spending its retry budget."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM async_jobs WHERE job_id = %s AND attempt = %s AND state = 'RUNNING' FOR UPDATE",
                (job_id, attempt),
            )
            row = cur.fetchone()
            if row is None:
                return False
            cur.execute(
                """
                UPDATE async_jobs SET state = 'RETRY_WAIT', attempt = attempt + 1, locked_by = NULL,
                    lease_expires_at = NULL, next_run_at = now(), version = version + 1, updated_at = now()
                WHERE job_id = %s
                """,
                (job_id,),
            )
            _event(
                cur,
                job_id,
                "released",
                from_state="RUNNING",
                to_state="RETRY_WAIT",
                attempt=attempt,
                actor=actor,
                correlation_id=row["correlation_id"],
                detail={"reason": "worker shutting down"},
            )
            _outbox(
                cur,
                job_id=job_id,
                job_type=row["job_type"],
                lane=row["lane"],
                attempt=attempt + 1,
                correlation_id=row["correlation_id"],
            )
            return True

    def confirm_cancelled(self, job_id: str, attempt: int, *, actor: str | None = None) -> bool:
        """The handler noticed the cancel request and stopped: RUNNING -> CANCELLED."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_jobs SET state = 'CANCELLED', finished_at = now(), locked_by = NULL,
                    lease_expires_at = NULL, has_blob = false, version = version + 1, updated_at = now()
                WHERE job_id = %s AND attempt = %s AND state = 'RUNNING' RETURNING correlation_id
                """,
                (job_id, attempt),
            )
            row = cur.fetchone()
            if row is None:
                return False
            cur.execute(_DELETE_JOB_BLOB, (job_id,))
            _close_outbox(cur, job_id, _OUTBOX_JOB_CANCELLED)
            _event(
                cur,
                job_id,
                "cancelled",
                from_state="RUNNING",
                to_state="CANCELLED",
                attempt=attempt,
                actor=actor,
                correlation_id=row["correlation_id"],
            )
            return True

    # ── user and admin actions ──────────────────────────────────────────────

    def request_cancel(self, job_id: str, *, tenant_id: str, actor: str) -> Job | None:
        """Waiting jobs are cancelled at once. A running job is asked to stop and stops at its next checkpoint.
        A finished job is returned unchanged: who wins a cancel-versus-complete race is decided by the CAS."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM async_jobs WHERE job_id = %s AND tenant_id = %s FOR UPDATE",
                (job_id, tenant_id),
            )
            row = cur.fetchone()
            if row is None:
                return None
            state = JobState(row["state"])
            if state in CLAIMABLE_STATES:
                cur.execute(
                    """
                    UPDATE async_jobs SET state = 'CANCELLED', cancel_requested = true, finished_at = now(),
                        has_blob = false, version = version + 1, updated_at = now()
                    WHERE job_id = %s RETURNING *
                    """,
                    (job_id,),
                )
                updated = cur.fetchone()
                cur.execute(_DELETE_JOB_BLOB, (job_id,))
                # The dispatch message may already be in the broker: the worker's claim will find CANCELLED and
                # drop it. Rows not yet published are closed so the relay never sends them.
                _close_outbox(cur, job_id, _OUTBOX_JOB_CANCELLED)
                _event(
                    cur,
                    job_id,
                    "cancelled",
                    from_state=state.value,
                    to_state="CANCELLED",
                    attempt=row["attempt"],
                    actor=actor,
                    correlation_id=row["correlation_id"],
                )
                return Job.from_row(updated)
            if state is JobState.RUNNING and not row["cancel_requested"]:
                cur.execute(
                    "UPDATE async_jobs SET cancel_requested = true, version = version + 1, updated_at = now() "
                    "WHERE job_id = %s RETURNING *",
                    (job_id,),
                )
                updated = cur.fetchone()
                _event(
                    cur,
                    job_id,
                    "cancel_requested",
                    from_state="RUNNING",
                    attempt=row["attempt"],
                    actor=actor,
                    correlation_id=row["correlation_id"],
                )
                return Job.from_row(updated)
            return Job.from_row(row)

    def replay(self, job_id: str, *, tenant_id: str, actor: str) -> Job | None:
        """An admin re-runs a FAILED job with a fresh retry budget. Needs the stored file if the job had one."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM async_jobs WHERE job_id = %s AND tenant_id = %s FOR UPDATE",
                (job_id, tenant_id),
            )
            row = cur.fetchone()
            if row is None or row["state"] != JobState.FAILED.value:
                return None
            if row["blob_purged_at"] is not None:
                raise BlobExpired(job_id)
            if row["has_blob"]:
                cur.execute("SELECT 1 FROM async_job_blobs WHERE job_id = %s", (job_id,))
                if cur.fetchone() is None:
                    raise BlobExpired(job_id)
            cur.execute(
                """
                UPDATE async_jobs SET state = 'PENDING', attempt = attempt + 1, failures = 0, error = NULL,
                    finished_at = NULL, cancel_requested = false, locked_by = NULL, lease_expires_at = NULL,
                    next_run_at = NULL, queued_at = NULL, version = version + 1, updated_at = now()
                WHERE job_id = %s RETURNING *
                """,
                (job_id,),
            )
            updated = cur.fetchone()
            _event(
                cur,
                job_id,
                "replayed",
                from_state="FAILED",
                to_state="PENDING",
                attempt=updated["attempt"],
                actor=actor,
                correlation_id=row["correlation_id"],
            )
            _outbox(
                cur,
                job_id=job_id,
                job_type=row["job_type"],
                lane=row["lane"],
                attempt=updated["attempt"],
                correlation_id=row["correlation_id"],
            )
            return Job.from_row(updated)

    # ── outbox (relay) ──────────────────────────────────────────────────────

    def claim_outbox(self, limit: int, *, lock_seconds: float = 30.0) -> list[OutboxRow]:
        """Take a batch of due messages for ``lock_seconds``. The lock only covers this short statement: the
        publish happens afterwards, outside any transaction, so a broker outage never holds a database lock."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_outbox SET locked_until = now() + make_interval(secs => %s)
                WHERE id IN (
                    SELECT id FROM async_outbox
                    WHERE published_at IS NULL AND available_at <= now()
                      AND (locked_until IS NULL OR locked_until < now())
                    ORDER BY available_at, id LIMIT %s FOR UPDATE SKIP LOCKED
                )
                RETURNING id, message_id, job_id, exchange, routing_key, body, headers, attempts
                """,
                (lock_seconds, limit),
            )
            return [
                OutboxRow(
                    id=r["id"],
                    message_id=str(r["message_id"]),
                    job_id=str(r["job_id"]) if r["job_id"] else None,
                    exchange=r["exchange"],
                    routing_key=r["routing_key"],
                    body=r["body"],
                    headers=r["headers"],
                    attempts=r["attempts"],
                )
                for r in cur.fetchall()
            ]

    def mark_published(self, row: OutboxRow) -> None:
        """The broker confirmed the message: record it and move the job to QUEUED. If a worker already claimed
        the job the CAS simply matches nothing.

        Lock order matters: every path locks a job's row first and its message row second (a claim updates the job,
        then closes the message). This one used to take the message first, and when it met a claim on the same job
        PostgreSQL aborted one of them with a deadlock, stalling dispatch."""
        with self._db.connection() as conn, conn.cursor() as cur:
            if row.job_id is not None:
                attempt = int(row.body["attempt"])
                cur.execute(
                    """
                    UPDATE async_jobs SET state = 'QUEUED', queued_at = now(), next_run_at = NULL,
                        version = version + 1, updated_at = now()
                    WHERE job_id = %s AND attempt = %s AND state IN ('PENDING', 'RETRY_WAIT')
                    RETURNING state, correlation_id
                    """,
                    (row.job_id, attempt),
                )
                if cur.fetchone():
                    _event(
                        cur,
                        row.job_id,
                        "queued",
                        to_state="QUEUED",
                        attempt=attempt,
                        correlation_id=row.headers.get("correlation_id"),
                    )
            cur.execute(
                "UPDATE async_outbox SET published_at = now(), locked_until = NULL WHERE id = %s",
                (row.id,),
            )

    def outbox_failed(
        self, row: OutboxRow, error: str, *, delay_seconds: float, count: bool = True
    ) -> None:
        """Publishing did not work. ``count=False`` is for backpressure (a full queue), which is not a fault."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE async_outbox SET locked_until = NULL, last_error = %s,
                    attempts = attempts + %s, available_at = now() + make_interval(secs => %s)
                WHERE id = %s
                """,
                (error[:300], 1 if count else 0, delay_seconds, row.id),
            )

    # ── reconciliation (relay singleton) ────────────────────────────────────

    def expire_leases(self, *, limit: int = 100) -> list[tuple[str, JobState]]:
        """RUNNING jobs whose lease ran out (the worker died or stalled): retry them or give up. Decided with the
        database clock, and the lease only counts if the heartbeat did not renew it."""
        outcome: list[tuple[str, JobState]] = []
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM async_jobs WHERE state = 'RUNNING' AND lease_expires_at < now()
                ORDER BY lease_expires_at LIMIT %s FOR UPDATE SKIP LOCKED
                """,
                (limit,),
            )
            for row in cur.fetchall():
                if row["cancel_requested"]:
                    cur.execute(
                        "UPDATE async_jobs SET state = 'CANCELLED', finished_at = now(), locked_by = NULL, "
                        "lease_expires_at = NULL, has_blob = false, version = version + 1, updated_at = now() "
                        "WHERE job_id = %s",
                        (row["job_id"],),
                    )
                    cur.execute(_DELETE_JOB_BLOB, (row["job_id"],))
                    _close_outbox(cur, row["job_id"], _OUTBOX_JOB_CANCELLED)
                    _event(
                        cur,
                        row["job_id"],
                        "cancelled",
                        from_state="RUNNING",
                        to_state="CANCELLED",
                        attempt=row["attempt"],
                        actor="reconciler",
                        correlation_id=row["correlation_id"],
                    )
                    outcome.append((str(row["job_id"]), JobState.CANCELLED))
                    continue
                state = self._fail_or_retry_locked(
                    cur,
                    row,
                    TransientError(
                        "lease_expired", "The worker running this job stopped responding."
                    ),
                    delay_seconds=retry_delay(row["failures"] + 1),
                    count_failure=True,
                    actor="reconciler",
                )
                outcome.append((str(row["job_id"]), state))
        return outcome

    def republish_stale(self, *, older_than_seconds: float, limit: int = 100) -> int:
        """QUEUED (or PENDING) jobs that nobody started for too long, with no message waiting in the outbox: the
        broker lost the message (restart, wipe, dead letter during a database outage). Send it again; the claim
        CAS makes a duplicate harmless."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT j.* FROM async_jobs j
                WHERE j.state IN ('PENDING', 'QUEUED')
                  AND coalesce(j.queued_at, j.created_at) < now() - make_interval(secs => %s)
                  AND NOT EXISTS (SELECT 1 FROM async_outbox o WHERE o.job_id = j.job_id AND o.published_at IS NULL)
                ORDER BY coalesce(j.queued_at, j.created_at) LIMIT %s FOR UPDATE OF j SKIP LOCKED
                """,
                (older_than_seconds, limit),
            )
            rows = cur.fetchall()
            for row in rows:
                cur.execute(
                    "UPDATE async_jobs SET queued_at = now(), updated_at = now() WHERE job_id = %s",
                    (row["job_id"],),
                )
                _outbox(
                    cur,
                    job_id=row["job_id"],
                    job_type=row["job_type"],
                    lane=row["lane"],
                    attempt=row["attempt"],
                    correlation_id=row["correlation_id"],
                )
                _event(
                    cur,
                    row["job_id"],
                    "republished",
                    attempt=row["attempt"],
                    actor="reconciler",
                    correlation_id=row["correlation_id"],
                    detail={"reason": "no worker started it in time"},
                )
            return len(rows)

    def fail_expired(self, *, limit: int = 100) -> int:
        """Jobs whose deadline passed before any worker started them."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE async_jobs SET state = 'FAILED', finished_at = now(), version = version + 1, updated_at = now(),
                    error = '{{"code": "deadline_exceeded", "message": "The job was not started in time.", "class": "permanent"}}'::jsonb
                WHERE job_id IN (
                    SELECT job_id FROM async_jobs WHERE state IN ({_CLAIMABLE}) AND deadline_at < now()
                    ORDER BY deadline_at LIMIT %s FOR UPDATE SKIP LOCKED
                ) RETURNING job_id, attempt, correlation_id
                """,
                (limit,),
            )
            rows = cur.fetchall()
            for row in rows:
                _event(
                    cur,
                    row["job_id"],
                    "failed",
                    to_state="FAILED",
                    attempt=row["attempt"],
                    actor="reconciler",
                    correlation_id=row["correlation_id"],
                    detail={"code": "deadline_exceeded"},
                )
                _close_outbox(cur, row["job_id"], _OUTBOX_JOB_FAILED)
            return len(rows)

    def purge(self, *, failed_blob_days: float, outbox_days: float) -> dict[str, int]:
        """Retention: the file of a FAILED job (kept so it can be replayed) and old published outbox rows."""
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                WITH old AS (
                    SELECT j.job_id FROM async_jobs j
                    WHERE j.state = 'FAILED' AND j.has_blob AND j.finished_at < now() - (%s * interval '1 day')
                    FOR UPDATE OF j SKIP LOCKED
                ), gone AS (DELETE FROM async_job_blobs b USING old WHERE b.job_id = old.job_id RETURNING b.job_id)
                UPDATE async_jobs SET has_blob = false, blob_purged_at = now(), updated_at = now()
                WHERE job_id IN (SELECT job_id FROM gone) RETURNING job_id
                """,
                (failed_blob_days,),
            )
            blobs = len(cur.fetchall())
            cur.execute(
                "DELETE FROM async_outbox WHERE published_at IS NOT NULL AND published_at < now() - (%s * interval '1 day')",
                (outbox_days,),
            )
            return {"blobs": blobs, "outbox": cur.rowcount}

    # ── dead letters ────────────────────────────────────────────────────────

    def record_dead_letter(
        self,
        *,
        job_id: str | None,
        attempt: int | None,
        reason: str,
        queue: str | None,
        routing_key: str | None,
        headers: dict[str, Any],
        body: bytes | str,
    ) -> str:
        """Keep every dead letter, and fail the job it belongs to unless that job has moved on since (finished, or
        a newer attempt was already scheduled). Returns what was done."""
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        action = "stored"
        with self._db.connection() as conn, conn.cursor() as cur:
            if job_id is not None and attempt is not None:
                try:
                    uuid.UUID(job_id)
                except ValueError:
                    job_id = None
            if job_id is not None and attempt is not None:
                cur.execute(
                    f"""
                    UPDATE async_jobs SET state = 'FAILED', finished_at = now(), locked_by = NULL, lease_expires_at = NULL,
                        error = %s, version = version + 1, updated_at = now()
                    WHERE job_id = %s AND attempt = %s AND state IN ({_CLAIMABLE}) RETURNING correlation_id
                    """,
                    (
                        Jsonb(
                            {
                                "code": f"dead_lettered_{reason}",
                                "message": "The job could not be delivered to a worker.",
                                "class": "permanent",
                            }
                        ),
                        job_id,
                        attempt,
                    ),
                )
                row = cur.fetchone()
                if row is not None:
                    action = "job_failed"
                    _event(
                        cur,
                        job_id,
                        "dead_lettered",
                        to_state="FAILED",
                        attempt=attempt,
                        actor="dlq-recorder",
                        correlation_id=row["correlation_id"],
                        detail={"reason": reason, "queue": queue},
                    )
                    _close_outbox(cur, job_id, _OUTBOX_JOB_FAILED)
                else:
                    action = "job_already_moved_on"
            cur.execute(
                """
                INSERT INTO async_dead_letters (job_id, attempt, reason, queue, routing_key, headers, body, action)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    job_id,
                    attempt,
                    reason,
                    queue,
                    routing_key,
                    Jsonb(json.loads(json.dumps(headers, default=str))),
                    text[:4000],
                    action,
                ),
            )
        return action

    # ── metrics ─────────────────────────────────────────────────────────────

    def stats(self, *, stall_seconds: float = 300.0) -> dict[str, Any]:
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT state, lane, count(*) AS n FROM async_jobs GROUP BY state, lane")
            by_state = [(r["state"], r["lane"], r["n"]) for r in cur.fetchall()]
            cur.execute(
                """
                SELECT count(*) AS pending,
                       coalesce(extract(epoch FROM (now() - min(created_at))), 0) AS oldest_age
                FROM async_outbox WHERE published_at IS NULL
                """
            )
            outbox = cur.fetchone()
            cur.execute(
                "SELECT count(*) AS n FROM async_jobs WHERE state = 'RUNNING' AND updated_at < now() - make_interval(secs => %s)",
                (stall_seconds,),
            )
            stalled = cur.fetchone()["n"]
            cur.execute("SELECT count(*) AS n FROM async_dead_letters")
            dead = cur.fetchone()["n"]
        return {
            "by_state": by_state,
            "outbox_pending": outbox["pending"],
            "outbox_oldest_age_seconds": float(outbox["oldest_age"]),
            "stalled": stalled,
            "dead_letters": dead,
        }
