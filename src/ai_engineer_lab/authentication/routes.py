"""Async browser login/callback and bearer-compatible identity/logout routes."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from fastapi import APIRouter, HTTPException, Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from workos.exceptions import BaseRequestException

from ai_engineer_lab.authentication.middleware import auth_errors, login_redirect_url, service
from ai_engineer_lab.authentication.repository import token_hash
from ai_engineer_lab.authentication.service import (
    FLOW_COOKIE,
    FLOW_SECONDS,
    SESSION_COOKIE,
    AccessDenied,
    AuthService,
)
from ai_engineer_lab.authz.platform import PLATFORM_ROLE_PERMISSIONS, record_platform_role
from ai_engineer_lab.core.feature_claims import menu_features

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["authentication"])


def set_cookie(
    response: Response, auth: AuthService, name: str, value: str, max_age: int
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=auth.settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"


def clear_cookie(response: Response, auth: AuthService, name: str) -> None:
    response.delete_cookie(
        name,
        path="/",
        secure=auth.settings.auth_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def build_pkce_challenge(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )


@router.get("/login")
async def login_page(
    request: Request, return_to: str | None = None, prompt: str | None = None, org: str | None = None
) -> RedirectResponse:
    auth = service(request)
    destination = auth.return_url(return_to)
    # Only one prompt is offered ("let me pick another account"); anything else is ignored, never passed on.
    choose_account = prompt == "select_account"
    # ``org=platform`` signs in under the platform organization (docs/platform_operator.md); any other value is ignored.
    # With no platform organization configured there is nothing to sign in to, so it is refused rather than ignored.
    platform = org == "platform"
    if platform and not auth.settings.platform_org_id:
        raise HTTPException(404, "Not found.")
    if request.url.hostname != urlsplit(auth.settings.auth_api_url).hostname:
        # The callback and frontend share this host-only cookie. Setting it on
        # 127.0.0.1 would lose it when WorkOS returns the browser to localhost.
        login_url = login_redirect_url(auth.settings)
        forwarded = {**({"return_to": destination} if return_to is not None else {}), **({"prompt": prompt} if choose_account else {}), **({"org": "platform"} if platform else {})}
        if forwarded:
            login_url += "?" + urlencode(forwarded)
        return RedirectResponse(login_url, status_code=303, headers={"Cache-Control": "no-store"})
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(32)
    flow = {
        "phase": "callback",
        "state": state,
        "verifier": verifier,
        "return_to": destination,
    }
    challenge = build_pkce_challenge(verifier)
    url = auth.workos.get_authorization_url(
        provider="authkit",
        screen_hint="sign-in",
        redirect_uri=auth.settings.workos_redirect_uri,
        state=state,
        code_challenge=challenge,
        organization_id=(auth.settings.platform_org_id if platform else auth.settings.workos_organization_id) or None,
        prompt="select_account" if choose_account else None,
    )
    response = RedirectResponse(url, status_code=303)
    set_cookie(response, auth, FLOW_COOKIE, auth.encode_flow(flow), FLOW_SECONDS)
    return response


def _failure_redirect(request: Request, auth: AuthService, return_to: str | None, outcome: str) -> RedirectResponse:
    """Send the browser back to the app with what happened: ``failed`` or ``not_invited``, and the request id.

    The sign-in page words both outcomes itself, so no provider or server error text travels in the URL. The address is
    one the login already validated, or the first allowed return address when the login could not be read.
    """
    try:
        target = auth.return_url(return_to)
    except HTTPException:
        target = auth.settings.auth_return_urls[0]
    parts = urlsplit(target)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in {"auth_error", "ref"}]
    query.append(("auth_error", outcome))
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        query.append(("ref", request_id))
    return RedirectResponse(urlunsplit(parts._replace(query=urlencode(query), fragment="")), status_code=303)


@router.get("/callback")
async def callback(
    request: Request, code: str = "", state: str = "", error: str = ""
) -> RedirectResponse:
    auth = service(request)
    return_to: str | None = None
    try:
        flow = auth.decode_flow(request.cookies.get(FLOW_COOKIE, ""), "callback")
        return_to = flow.get("return_to")
        if not state or not secrets.compare_digest(state, flow["state"]):
            raise HTTPException(400, "Invalid login state. Start again.")
        if error or not code:
            raise HTTPException(403, "Login was not completed.")
        return_to = auth.return_url(flow["return_to"])
        with auth_errors():
            token = await auth.complete_login(code, flow)
            old_token = request.cookies.get(SESSION_COOKIE)
            if old_token and old_token != token:
                try:
                    await auth.store.delete_session(old_token)
                except (psycopg.Error, OSError) as exc:
                    # The new session is already committed; failing cleanup must not strand it.
                    logger.warning("old session cleanup failed: %s", type(exc).__name__)
        response = RedirectResponse(return_to, status_code=303)
        set_cookie(response, auth, SESSION_COOKIE, token, auth.settings.auth_session_seconds)
    except HTTPException as exc:
        # The reason stays in the log, tied to the request id the user is shown.
        logger.warning("sign-in failed: %s %s", exc.status_code, exc.detail)
        outcome = "not_invited" if isinstance(exc, AccessDenied) else "failed"
        response = _failure_redirect(request, auth, return_to, outcome)
    clear_cookie(response, auth, FLOW_COOKIE)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/me")
async def me(request: Request) -> dict[str, Any]:
    service(request)
    record = request.state.auth_user
    hook = getattr(request.app.state, "on_profile_loaded", None)
    if hook is not None:
        # An invited person's first load applies the workspace role an administrator approved.
        await hook(request, record)
    features = menu_features(record)
    platform_role = record_platform_role(record)
    platform = (
        {"role": platform_role, "permissions": sorted(a.value for a in PLATFORM_ROLE_PERMISSIONS[platform_role])}
        if platform_role
        else None
    )
    return {**record, "features": features, "platform": platform}


@router.get("/csrf")
async def csrf(request: Request) -> JSONResponse:
    """Return the mutation token without exposing the HttpOnly session cookie."""
    service(request)
    if request.headers.get("Authorization") is not None:
        raise HTTPException(400, "CSRF tokens are only used with browser sessions.")
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        raise HTTPException(400, "CSRF tokens are only used with browser sessions.")
    return JSONResponse({"csrf_token": token_hash(token)}, headers={"Cache-Control": "no-store"})


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    auth = service(request)
    try:
        with auth_errors():
            token = request.cookies.get(SESSION_COOKIE)
            if token:
                await auth.store.delete_session(token)
            try:
                await auth.workos.revoke_session(session_id=request.state.workos_session_id)
            except BaseRequestException as exc:
                resp = getattr(exc, "response", None)
                status = getattr(resp, "status_code", None)
                if status in {400, 404}:
                    # Upstream session is already revoked or expired; local sign-out still succeeds.
                    logger.info("logout: upstream session already ended (%s)", status)
                else:
                    raise
    except HTTPException as exc:
        response = JSONResponse(
            {"detail": exc.detail},
            status_code=exc.status_code,
            headers=dict(exc.headers or {}),
        )
        clear_cookie(response, auth, SESSION_COOKIE)
        response.headers["Cache-Control"] = "no-store"
        return response
    response = JSONResponse({"message": "Logged out"})
    clear_cookie(response, auth, SESSION_COOKIE)
    return response
