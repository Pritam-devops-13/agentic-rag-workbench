"""Admission control: refuse new jobs early and politely when the system is full.

Both limits are soft. They are checked just before the insert, not in the same transaction, so a burst of
simultaneous requests can overshoot by a few. That is the intent: they exist to stop one tenant, or one
runaway client, from filling the queue or the database, not to be exact quotas.
"""

from __future__ import annotations

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.repository import JobRepository


class AdmissionRefused(Exception):
    def __init__(self, code: str, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


def admit(
    repository: JobRepository, settings: Settings, *, tenant_id: str, blob_bytes: int = 0
) -> None:
    """Raise ``AdmissionRefused`` if this tenant already has too many unfinished jobs, or if the files waiting for
    a worker already fill the space reserved for them."""
    if repository.count_active(tenant_id) >= settings.jobs_max_active_per_tenant:
        raise AdmissionRefused(
            "too_many_active_jobs",
            f"You already have {settings.jobs_max_active_per_tenant} unfinished jobs. "
            "Wait for some to finish or cancel them.",
            retry_after=30,
        )
    if (
        blob_bytes
        and repository.pending_blob_bytes() + blob_bytes > settings.jobs_max_pending_blob_bytes
    ):
        raise AdmissionRefused(
            "job_storage_full",
            "Too many uploads are waiting to be processed. Try again in a minute.",
            retry_after=60,
        )
