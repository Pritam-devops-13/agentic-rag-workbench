"""What a job handler is given: the job, its file, and a way to report progress and notice a stop request.

Handlers are plain synchronous functions run in a worker thread. They must call ``checkpoint()`` (directly, or
through ``progress()``) between units of work. That is how a cancel request, a lost lease or a worker
shutdown reaches them: Python cannot interrupt a running thread, so work between checkpoints is not
interruptible, and a handler must keep each step short.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from typing import Any

from ai_engineer_lab.jobs.errors import JobCancelled, LeaseLost
from ai_engineer_lab.jobs.repository import Job, JobRepository


class ShutdownRequested(Exception):
    """The worker is shutting down: stop at this checkpoint so the job can be handed back."""


class JobContext:
    def __init__(
        self, job: Job, repository: JobRepository, *, min_progress_interval: float = 1.0
    ) -> None:
        self.job = job
        self._repo = repository
        self.cancel = threading.Event()
        self.lost = threading.Event()
        self.shutdown = threading.Event()
        self._min_interval = min_progress_interval
        self._last_write = 0.0
        self._stage: str | None = None

    @property
    def database(self) -> Any:
        """The database the job runs against (handlers that need extra SQL use this, not a global setting)."""
        return self._repo.database

    @property
    def attempt(self) -> int:
        return self.job.attempt

    @property
    def payload(self) -> dict[str, Any]:
        return self.job.payload

    def blob(self) -> bytes | None:
        return self._repo.blob(self.job.job_id)

    def save_blob(self, content: bytes) -> None:
        """Keep ``content`` with the job so that a retry, or an administrator's replay, can pick up from it."""
        if not self._repo.put_blob(
            self.job.job_id, self.job.attempt, content, hashlib.sha256(content).hexdigest()
        ):
            self.lost.set()
            raise LeaseLost(self.job.job_id)

    def checkpoint(self) -> None:
        """Raise if this attempt must stop: the lease was lost, the job was cancelled, or the worker is stopping."""
        if self.lost.is_set():
            raise LeaseLost(self.job.job_id)
        if self.cancel.is_set():
            raise JobCancelled(self.job.job_id)
        if self.shutdown.is_set():
            raise ShutdownRequested(self.job.job_id)

    def progress(
        self, stage: str, done: int | None = None, total: int | None = None, *, detail: str = ""
    ) -> None:
        """Report where the job is. Writes at most once a second, except when the stage changes. Also a checkpoint."""
        self.checkpoint()
        now = time.monotonic()
        changed = stage != self._stage
        if not changed and now - self._last_write < self._min_interval:
            return
        percent = int(100 * done / total) if done is not None and total else None
        data: dict[str, Any] = {"stage": stage}
        if done is not None:
            data["done"] = done
        if total is not None:
            data["total"] = total
        if percent is not None:
            data["percent"] = max(0, min(99, percent))  # 100 is reserved for COMPLETED
        if detail:
            data["detail"] = detail
        if not self._repo.set_progress(
            self.job.job_id, self.job.attempt, data, event="stage" if changed else None
        ):
            self.lost.set()
            raise LeaseLost(self.job.job_id)
        self._stage, self._last_write = stage, now


Handler = Callable[[JobContext], dict[str, Any]]
