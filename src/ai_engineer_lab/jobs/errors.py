"""What can go wrong in a job, and what to do about it.

A handler raises (or lets escape) any exception. ``classify`` turns it into a ``JobError`` that says
whether trying again can help. A permanent error fails the job at once with a message that is safe to
show the user (never the raw exception: it can contain paths, hosts and SQL); everything else is
retried with backoff until the job's attempt budget is spent.

Two transient errors are not charged to that budget: a model that is *busy* (the provider's own 429, or this
application's per-minute figures for it), and a model that is being left alone because it kept failing (its breaker is
open, so it was not even called). Neither says anything about the job, only about the minute it ran in, so a
job that meets it waits the time it was told to and tries again without losing an attempt (``spends_attempt``).
A busy model that stays busy is bounded anyway: see ``spends_attempt`` below.
"""

from __future__ import annotations

from enum import StrEnum


class ErrorClass(StrEnum):
    TRANSIENT = "transient"
    PERMANENT = "permanent"


class JobError(Exception):
    error_class = ErrorClass.TRANSIENT

    def __init__(
        self,
        code: str,
        safe_message: str,
        *,
        retry_after: float | None = None,
        detail: str = "",
        spends_attempt: bool = True,
    ) -> None:
        super().__init__(f"{code}: {detail or safe_message}")
        self.code = code
        self.safe_message = safe_message
        self.retry_after = retry_after
        self.detail = detail  # for the server log only, never sent to a client
        # False: retry, but do not count this against the job's attempts (see ``spends_attempt`` below).
        self.spends_attempt = spends_attempt


class TransientError(JobError):
    error_class = ErrorClass.TRANSIENT


class PermanentError(JobError):
    error_class = ErrorClass.PERMANENT


class JobCancelled(Exception):
    """Raised inside a handler when the job was cancelled; the worker records CANCELLED."""


class LeaseLost(Exception):
    """This worker no longer owns the job (it was reassigned). Its result must be discarded."""


class BlobExpired(Exception):
    """A replay needs the uploaded file, but the retention period has passed."""


def classify(exc: BaseException) -> JobError:
    """Map any exception to a ``JobError``. Unknown exceptions are treated as transient."""
    if isinstance(exc, JobError):
        return exc

    import psycopg

    from ai_engineer_lab.clients.provider_limits import describe_provider_error

    # A model that is busy or not answering (clients/provider_limits.py). Checked before the generic network errors so
    # that the provider's own ``Retry-After`` is kept. The messages are the job's, shown to the person who started it.
    problem = describe_provider_error(exc)
    if problem is not None:
        if problem.status == 429:
            return TransientError(
                "provider_busy",
                "The model is busy. The job will try again shortly.",
                retry_after=problem.retry_after,
                detail=repr(exc),
                spends_attempt=False,
            )
        return TransientError(
            "provider_unavailable",
            "The model is not answering. The job will try again shortly.",
            retry_after=problem.retry_after,
            detail=repr(exc),
            # A model whose breaker is open was not called at all (clients/provider_health.py): like a busy one, that says
            # nothing about the job. A model that was called and did not answer does cost an attempt.
            spends_attempt=problem.kind != "circuit_open",
        )

    if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
        return TransientError(
            "database_unavailable", "The database was unavailable.", detail=repr(exc)
        )
    if isinstance(exc, TimeoutError):
        return TransientError("timeout", "An operation timed out.", detail=repr(exc))
    if isinstance(exc, (ConnectionError, OSError)):
        return TransientError("io_error", "A network or file operation failed.", detail=repr(exc))

    from ai_engineer_lab.rag.documents import DocumentExtractionError
    from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError

    if isinstance(exc, DocumentExtractionError):
        return PermanentError("document_unreadable", str(exc) or "The document could not be read.")
    if isinstance(exc, ExperimentUnavailableError):
        # Fail closed: a deleted experiment is an operator decision. Replay after restoring it.
        return PermanentError(
            "experiment_unavailable",
            "Experiment tracking is unavailable for this organization.",
            detail=str(exc),
        )
    if isinstance(exc, ValueError):
        return PermanentError("invalid_input", "The job input is not valid.", detail=str(exc))

    return TransientError("unexpected", "The job failed unexpectedly.", detail=repr(exc))


def spends_attempt(error: JobError, *, attempt: int, failures: int, free_retries: int) -> bool:
    """Does this failure count against the job's attempts (``failures`` against ``max_attempts``)?

    Almost always yes. An error that says it should not (a busy model) is let off up to ``free_retries`` times per job,
    and counted like any other after that: a model that has been busy through that many waits is not a blip, and a
    provider whose 429 never ends (an account out of credit answers 429 too) must still end the job instead of
    keeping it waiting until its deadline. ``attempt`` starts at 1 and grows with every retry, ``failures`` only with
    the counted ones, so the difference is how many retries were free (a clean worker shutdown is free too, and is
    included).
    """
    if error.spends_attempt:
        return True
    return attempt - 1 - failures >= free_retries
