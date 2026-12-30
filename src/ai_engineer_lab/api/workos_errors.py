"""Uniform error translation for WorkOS/access calls across API routes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar

from fastapi import HTTPException

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


def call_workos(
    call: Callable[[], _T],
    detail: str,
    *,
    log_prefix: str = "access call",
) -> _T:
    """Execute a WorkOS call, mapping failures to 503 with ``Retry-After: 5`` and no response body leaked.

    Logs only the exception type and optional HTTP status code (never the payload).
    """
    try:
        return call()
    except HTTPException:
        raise
    except Exception as exc:
        status = getattr(exc, "status", None)
        logger.warning(
            "%s failed: %s%s",
            log_prefix,
            type(exc).__name__,
            f" (WorkOS status {status})" if status else "",
        )
        raise HTTPException(503, detail, headers={"Retry-After": "5"}) from exc
