"""FastAPI adapter for the authorization seam.

Routes declare their policy with ``Depends(require(Action.X))`` (tenant-level
actions) or ``Depends(require(Action.X, resource=loader))`` (actions on one
object, where ``loader`` is a dependency returning the ``Resource``). A test
walks ``app.routes`` and fails if a route has neither, so a new endpoint cannot
ship without a policy.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from starlette.responses import JSONResponse

from ai_engineer_lab.authz import (
    ACTION_RESOURCE_TYPE,
    Action,
    AuthenticatedUser,
    AuthenticationRequired,
    AuthorizationError,
    AuthzContext,
    Resource,
    authorize,
)
from ai_engineer_lab.authz.principal import resolve_user
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.logging_config import configure_logging

AUTHZ_ACTION_ATTR = "__authz_action__"

_NO_STORE = {"Cache-Control": "no-store"}


def current_user(request: Request) -> AuthenticatedUser:
    """The one place a request becomes an ``AuthenticatedUser``."""
    settings = get_settings()
    return resolve_user(
        getattr(request.state, "auth_user", None),
        getattr(request.state, "workos_session_id", None),
        auth_enabled=settings.auth_enabled,
        environment=settings.environment,
    )


def _context(request: Request) -> AuthzContext:
    return AuthzContext(request_id=getattr(request.state, "request_id", None))


def require(action: Action, *, resource: Callable[..., Any] | None = None) -> Callable[..., Any]:
    """Build a route dependency that authorizes ``action`` before the handler runs.

    The dependency returns the ``AuthenticatedUser`` so a handler that needs the
    caller can take it as a parameter instead of re-deriving identity.
    """
    scoped = action in ACTION_RESOURCE_TYPE
    if scoped and resource is None:
        raise ValueError(f"{action.value} acts on one object; pass resource=<loader dependency>")
    if not scoped and resource is not None:
        raise ValueError(f"{action.value} is tenant-level; it takes no resource loader")

    dependency: Callable[..., Any]
    if resource is None:
        # Depends() in defaults (not Annotated) is deliberate: the loader below is a
        # closure variable, which FastAPI cannot resolve from a stringified annotation.
        async def tenant_dependency(
            request: Request,
            user: AuthenticatedUser = Depends(current_user),  # noqa: B008
        ) -> AuthenticatedUser:
            await authorize(user, action, None, _context(request))
            return user

        dependency = tenant_dependency

    else:

        async def resource_dependency(
            request: Request,
            user: AuthenticatedUser = Depends(current_user),  # noqa: B008
            target: Resource = Depends(resource),  # noqa: B008
        ) -> AuthenticatedUser:
            await authorize(user, action, target, _context(request))
            return user

        dependency = resource_dependency

    setattr(dependency, AUTHZ_ACTION_ATTR, action)
    return dependency


# Kept async so Starlette runs it on the event loop instead of queuing on the worker thread pool.
async def _on_authorization_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AuthorizationError)
    if exc.conceal:
        return JSONResponse({"detail": "Not found."}, status_code=404, headers=_NO_STORE)
    return JSONResponse(
        {"detail": "You do not have permission to perform this action."},
        status_code=403,
        headers=_NO_STORE,
    )


# Kept async so Starlette runs it on the event loop instead of queuing on the worker thread pool.
async def _on_authentication_required(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"detail": "Authentication is required."},
        status_code=401,
        headers={**_NO_STORE, "WWW-Authenticate": "Bearer"},
    )


def _share_request_log_handlers() -> None:
    """Send authz decision records through the same JSON handlers as request logs."""
    request_logger = configure_logging()
    authz_logger = logging.getLogger("ai_engineer_lab.authz")
    for handler in request_logger.handlers:
        if handler not in authz_logger.handlers:
            authz_logger.addHandler(handler)
    authz_logger.setLevel(logging.INFO)
    authz_logger.propagate = False


def install_authz(app: FastAPI) -> None:
    """Register the 401/403/404 mappings and the audit log handlers."""
    app.add_exception_handler(AuthorizationError, _on_authorization_error)
    app.add_exception_handler(AuthenticationRequired, _on_authentication_required)
    _share_request_log_handlers()
