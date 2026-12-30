"""Synchronous entry points to the seam, for sync routes, scripts and workers.

Most API routes are plain ``def`` handlers running in FastAPI's threadpool, and job
handlers run in worker threads, so neither can ``await authorize(...)``. These wrappers
run the same async functions:

* inside a FastAPI/AnyIO worker thread they hop back onto the event loop;
* anywhere else (scripts, a job worker) they run a short private loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import anyio.from_thread

from ai_engineer_lab.authz import seam as _seam
from ai_engineer_lab.authz.actions import Action
from ai_engineer_lab.authz.models import AuthenticatedUser, AuthzContext, Resource

T = TypeVar("T")


def run_sync(func: Callable[..., Awaitable[T]], /, *args: Any, **kwargs: Any) -> T:
    outcome: list[tuple[bool, Any]] = []

    async def _call() -> None:
        # Capture instead of raising so a RuntimeError raised *by func* can
        # never be mistaken for "not inside an AnyIO worker thread" below.
        try:
            outcome.append((True, await func(*args, **kwargs)))
        except BaseException as exc:
            outcome.append((False, exc))
            raise

    try:
        anyio.from_thread.run(_call)
    except RuntimeError:
        if outcome:
            raise
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(_call())
        else:
            raise RuntimeError(
                "Cannot use the sync authz helpers from a running event loop; await the async function."
            ) from None

    ok, value = outcome[0]
    if ok:
        return value  # type: ignore[no-any-return]
    raise value


def authorize_sync(
    user: AuthenticatedUser,
    action: Action | str,
    resource: Resource | None = None,
    context: AuthzContext | None = None,
) -> None:
    run_sync(_seam.authorize, user, action, resource, context)


def can_sync(
    user: AuthenticatedUser,
    action: Action | str,
    resource: Resource | None = None,
    context: AuthzContext | None = None,
) -> bool:
    return run_sync(_seam.can, user, action, resource, context)


def grant_sync(resource: Resource, subject_id: str, relation: str = "owner") -> None:
    run_sync(_seam.grant, resource, subject_id, relation)


def revoke_sync(resource: Resource, subject_id: str | None = None) -> None:
    run_sync(_seam.revoke, resource, subject_id)
