"""Small helpers shared by the job routes and the resource loader."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar

import anyio.to_thread
import psycopg
from fastapi import HTTPException

logger = logging.getLogger(__name__)

T = TypeVar("T")

# The database being down, or the job tables not existing yet (the relay creates them), means the job service
# is unavailable; anything else is a bug and should surface as a 500.
_UNAVAILABLE = (psycopg.OperationalError, psycopg.InterfaceError, psycopg.errors.UndefinedTable)


async def db_call(function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a blocking repository call off the event loop; a database outage becomes a 503, not a 500."""
    try:
        return await anyio.to_thread.run_sync(partial(function, *args, **kwargs))
    except _UNAVAILABLE as exc:
        logger.exception("job database unavailable: %s", type(exc).__name__)
        raise HTTPException(
            503,
            "The job service is temporarily unavailable. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc
