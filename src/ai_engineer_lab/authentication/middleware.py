"""Bearer-first authentication, with cookie sessions for the browser UI."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import jwt
import psycopg
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, RedirectResponse, Response
from workos.exceptions import BaseRequestException

from ai_engineer_lab.authentication.repository import token_hash
from ai_engineer_lab.authentication.service import SESSION_COOKIE, AccessDenied, AuthService
from ai_engineer_lab.authentication.types import AuthUserRecord
from ai_engineer_lab.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# WorkOS answers a valid sign-in with one of these when the person belongs to no organization that may use the app.
NO_ACCESS_CODES = frozenset({"organization_selection_required", "organization_authentication_required"})
PUBLIC_PATHS = frozenset({"/health", "/livez", "/metrics", "/auth/login", "/auth/callback"})
TOKEN_AUTH_POST_PATHS = frozenset({"/platform/drift/ci-gate"})


def login_redirect_url(settings: Settings) -> str:
    """Canonical login URL on the configured API host so host-only cookies survive the callback."""
    return f"{settings.auth_api_url.rstrip('/')}/auth/login"


@contextmanager
def auth_errors() -> Iterator[None]:
    """Never expose upstream messages containing tokens or DB credentials."""
    try:
        yield
    except BaseRequestException as exc:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
        if status in {400, 404, 422}:
            denied = AccessDenied if getattr(exc, "code", None) in NO_ACCESS_CODES else HTTPException
            raise denied(403, "Access denied. Contact your administrator.") from None
        raise HTTPException(503, "Authentication provider unavailable.") from None
    except (httpx.HTTPError, psycopg.Error, OSError):
        raise HTTPException(503, "Authentication service unavailable. Please try again.") from None
    except (jwt.InvalidTokenError, InvalidToken) as exc:
        # PyJWT's validation messages identify a configuration/clock problem
        # (issuer, audience, signature, expiry) and never include the token.
        logger.warning("WorkOS access-token validation failed: %s", exc)
        raise HTTPException(
            401, "Invalid or expired credentials.", headers={"WWW-Authenticate": "Bearer"}
        ) from None


def service(request: Request) -> AuthService:
    auth = getattr(request.app.state, "auth", None)
    if auth is None:
        raise HTTPException(503, "WorkOS authentication is not enabled.")
    return auth


def _is_bypassed(request: Request) -> bool:
    return request.url.path in PUBLIC_PATHS or (
        request.url.path in TOKEN_AUTH_POST_PATHS and request.method == "POST"
    )


async def _authenticate_request(request: Request) -> tuple[AuthUserRecord, str]:
    auth = service(request)
    authorization = request.headers.get("Authorization")
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or " " in token:
            raise HTTPException(401, "A Bearer token is required.")
        # Invalid explicit credentials must never fall back to cookies.
        return await auth.authenticate_bearer(token)
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token or len(token) > 128:
        raise HTTPException(401, "A Bearer token or login session is required.")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        csrf = request.headers.get("X-CSRF-Token", "")
        if not secrets.compare_digest(csrf, token_hash(token)):
            raise HTTPException(403, "Invalid CSRF token")
    return await auth.authenticate_session(token)


class AuthenticationMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        settings = get_settings()
        if not settings.auth_enabled:
            return await call_next(request)
        if request.url.path == "/" and request.method in {"GET", "HEAD"}:
            # Browser entry point uses the configured host before login sets
            # cookies, even when the user opens the API through a loopback alias.
            return RedirectResponse(
                login_redirect_url(settings),
                status_code=303,
                headers={"Cache-Control": "no-store"},
            )
        if _is_bypassed(request):
            # Public path or CI_GATE_INGEST_TOKEN-protected POST checked inside the route handler.
            return await call_next(request)
        try:
            with auth_errors():
                user, session_id = await _authenticate_request(request)
            request.state.auth_user = user
            request.state.workos_session_id = session_id
            request.state.user_id = user["workos_id"]
            request.state.tenant_id = user["tenant_id"]
            response = await call_next(request)
        except HTTPException as exc:
            headers = dict(exc.headers or {})
            if exc.status_code == 401:
                headers["WWW-Authenticate"] = "Bearer"
            response = JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=headers
            )
        response.headers["Cache-Control"] = "no-store"
        return response

