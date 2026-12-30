"""Shared exception handlers.

An experiment that exists but is deleted is refused (see ``ExperimentUnavailableError``). For any
route that is a server-side condition for an operator to fix, not something the caller did, so it
answers 503 with a reference to look up in the log, never the internal reason.
"""

from __future__ import annotations

import logging

from fastapi import Request
from fastapi.responses import JSONResponse

from ai_engineer_lab.clients.provider_limits import provider_problem
from ai_engineer_lab.core.sentry import capture_exception
from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError

logger = logging.getLogger(__name__)


# Kept async so Starlette runs it on the event loop instead of queuing on the worker thread pool.
async def experiment_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    logger.error("experiment unavailable: %s (request %s)", exc, request_id)
    capture_exception(exc, request_id=str(request_id), handler="experiment_unavailable")
    return JSONResponse(
        status_code=503,
        content={"detail": f"Experiment tracking is unavailable. Reference: {request_id}"},
    )


# Kept async so Starlette runs it on the event loop instead of queuing on the worker thread pool.
async def provider_problem_handler(request: Request, exc: Exception) -> JSONResponse:
    """A model that is busy (429) or not answering (503), whether the provider said so or a limit here did: told in words a
    person can act on, with ``Retry-After``, never as a 500. Registered for the exception classes
    ``clients.provider_limits.describe_provider_error`` knows."""
    request_id = getattr(request.state, "request_id", "unknown")
    problem = provider_problem(exc)
    if problem is None:  # registered for a class it does not recognise: still an error, with a reference
        logger.error("model call failed: %r (request %s)", exc, request_id)
        capture_exception(exc, request_id=str(request_id), handler="provider_problem")
        return JSONResponse(
            status_code=500, content={"detail": f"The model could not answer. Reference: {request_id}"}
        )
    logger.warning(
        "model %s (request %s): %s", problem.kind, request_id, type(exc).__name__
    )
    return JSONResponse(
        status_code=problem.status,
        content={
            "detail": problem.message,
            "scope": "provider",
            "retry_after_seconds": problem.retry_after,
        },
        headers={"Retry-After": str(problem.retry_after)},
    )


__all__ = [
    "ExperimentUnavailableError",
    "experiment_unavailable_handler",
    "provider_problem_handler",
]
