"""Durable background jobs: PostgreSQL holds the truth, RabbitMQ wakes the workers (see docs/async_jobs.md).

Modules:
- ``states``, ``lanes``, ``backoff``, ``envelope``, ``errors``: state machine, queues, retries, wire format, errors.
- ``repository``, ``migrations``, ``audit``: PostgreSQL persistence, forward-only schema, invariant checker.
- ``admission``, ``ingest_submission``, ``specs``: admission control, shared ingestion submission, ``POST /jobs`` specs.
- ``context``, ``registry``, ``handlers/``: handler execution context, registration, and concrete job handlers.
"""

from ai_engineer_lab.jobs.errors import (
    BlobExpired,
    ErrorClass,
    JobCancelled,
    JobError,
    LeaseLost,
    PermanentError,
    TransientError,
    classify,
)
from ai_engineer_lab.jobs.lanes import Lane
from ai_engineer_lab.jobs.states import JobState

__all__ = [
    "BlobExpired",
    "ErrorClass",
    "JobCancelled",
    "JobError",
    "JobState",
    "Lane",
    "LeaseLost",
    "PermanentError",
    "TransientError",
    "classify",
]
