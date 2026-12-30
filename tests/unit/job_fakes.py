"""In-memory stand-ins for the job repository, shared by the unit tests that exercise routes and handlers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from ai_engineer_lab.jobs.errors import BlobExpired
from ai_engineer_lab.jobs.repository import CreatedJob, Job
from ai_engineer_lab.jobs.states import ACTIVE_STATES, CLAIMABLE_STATES, JobState

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)


def make_job(**overrides: Any) -> Job:
    values: dict[str, Any] = {
        "job_id": str(uuid.uuid4()),
        "tenant_id": "org_a",
        "job_type": "test.echo",
        "lane": "ingest.fast",
        "state": JobState.QUEUED,
        "created_by": "alice",
        "payload": {},
        "attempt": 1,
        "failures": 0,
        "max_attempts": 4,
        "progress": {},
        "result": None,
        "error": None,
        "correlation_id": "req-1",
        "created_at": NOW,
        "queued_at": NOW,
        "started_at": None,
        "finished_at": None,
        "next_run_at": None,
        "deadline_at": None,
        "cancel_requested": False,
        "has_blob": False,
        "version": 1,
        "locked_by": "worker-secret-name",
        "idempotency_key": None,
    }
    values.update(overrides)
    return Job(**values)


class FakeRepository:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.created: list[dict[str, Any]] = []
        self.blobs: dict[str, bytes] = {}
        self.progress_calls: list[dict[str, Any]] = []
        self.blob_expired: set[str] = set()
        self.fail_with: Exception | None = None
        self._tick = 0

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    def add(self, **overrides: Any) -> Job:
        self._tick += 1
        job = make_job(created_at=NOW + timedelta(seconds=self._tick), **overrides)
        self.jobs[job.job_id] = job
        return job

    def _replace(self, job: Job, **changes: Any) -> Job:
        updated = Job(**{**job.__dict__, **changes, "version": job.version + 1})
        self.jobs[job.job_id] = updated
        return updated

    # the slice of JobRepository the routes use
    def count_active(self, tenant_id: str) -> int:
        self._maybe_fail()
        return sum(
            1 for j in self.jobs.values() if j.tenant_id == tenant_id and j.state in ACTIVE_STATES
        )

    def pending_blob_bytes(self) -> int:
        return 0

    def create_job(self, **kwargs: Any) -> CreatedJob:
        self._maybe_fail()
        self.created.append(kwargs)
        key = kwargs.get("idempotency_key")
        if key:
            for job in self.jobs.values():
                if (
                    job.tenant_id == kwargs["tenant_id"]
                    and job.created_by == kwargs["created_by"]
                    and job.idempotency_key == key
                    and job.state in ACTIVE_STATES
                ):
                    return CreatedJob(job, created=False)
        job = self.add(
            tenant_id=kwargs["tenant_id"],
            created_by=kwargs["created_by"],
            job_type=kwargs["job_type"],
            lane=kwargs["lane"],
            payload=kwargs["payload"],
            state=JobState.PENDING,
            idempotency_key=key,
            correlation_id=kwargs.get("correlation_id"),
            max_attempts=kwargs["max_attempts"],
        )
        if kwargs.get("blob") is not None:
            self.blobs[job.job_id] = kwargs["blob"]
        return CreatedJob(job, created=True)

    def blob(self, job_id: str) -> bytes | None:
        return self.blobs.get(job_id)

    def put_blob(self, job_id: str, attempt: int, content: bytes, sha256: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.attempt != attempt or job.state is not JobState.RUNNING:
            return False
        self.blobs[job_id] = content
        return True

    def set_progress(
        self, job_id: str, attempt: int, data: dict[str, Any], event: str | None = None
    ) -> bool:
        self.progress_calls.append({"job_id": job_id, "attempt": attempt, **data, "event": event})
        return True

    def get_job(self, job_id: str, *, tenant_id: str | None = None) -> Job | None:
        self._maybe_fail()
        job = self.jobs.get(job_id)
        if job is None or (tenant_id is not None and job.tenant_id != tenant_id):
            return None
        return job

    def list_jobs(
        self, *, tenant_id, created_by=None, active_only=False, states=None, job_type=None, limit=50
    ):
        self._maybe_fail()
        found = [j for j in self.jobs.values() if j.tenant_id == tenant_id]
        if created_by:
            found = [j for j in found if j.created_by == created_by]
        if active_only:
            found = [j for j in found if j.state in ACTIVE_STATES]
        if states:
            found = [j for j in found if j.state.value in states]
        if job_type:
            found = [j for j in found if j.job_type == job_type]
        return sorted(found, key=lambda j: j.created_at, reverse=True)[:limit]

    def collection_version(self, *, tenant_id: str, created_by: str | None) -> str:
        active = [
            j for j in self.jobs.values() if j.tenant_id == tenant_id and j.state in ACTIVE_STATES
        ]
        return f"{len(active)}-{sum(j.version for j in active)}"

    def events(self, job_id: str, *, after_seq: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        rows = [
            {"seq": 1, "ts": NOW, "event_type": "created", "from_state": None, "to_state": "PENDING",
             "attempt": 1, "actor": "alice", "detail": {"secret": "internal"}},
            {"seq": 2, "ts": NOW, "event_type": "started", "from_state": "QUEUED", "to_state": "RUNNING",
             "attempt": 1, "actor": "worker-secret-name", "detail": {"host": "internal"}},
        ]  # fmt: skip
        return [r for r in rows if r["seq"] > after_seq][:limit]

    def request_cancel(self, job_id: str, *, tenant_id: str, actor: str) -> Job | None:
        job = self.get_job(job_id, tenant_id=tenant_id)
        if job is None:
            return None
        if job.state in CLAIMABLE_STATES:
            return self._replace(
                job, state=JobState.CANCELLED, cancel_requested=True, finished_at=NOW
            )
        if job.state is JobState.RUNNING and not job.cancel_requested:
            return self._replace(job, cancel_requested=True)
        return job

    def replay(self, job_id: str, *, tenant_id: str, actor: str) -> Job | None:
        job = self.get_job(job_id, tenant_id=tenant_id)
        if job is None or job.state is not JobState.FAILED:
            return None
        if job_id in self.blob_expired:
            raise BlobExpired(job_id)
        return self._replace(job, state=JobState.PENDING, attempt=job.attempt + 1, error=None)
