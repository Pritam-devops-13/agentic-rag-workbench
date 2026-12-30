"""Shared helpers for extracting request-scoped metadata from ``Request.state``."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request


@dataclass(frozen=True)
class RequestContext:
    request_id: str
    user_id: str | None
    tenant_id: str | None
    user_email: str | None


def get_request_id(request: Request, default: str = "unknown") -> str:
    return getattr(request.state, "request_id", default)


def get_request_context(request: Request) -> RequestContext:
    auth_user = getattr(request.state, "auth_user", None)
    email = auth_user.get("email") if isinstance(auth_user, dict) else getattr(auth_user, "email", None)
    return RequestContext(
        request_id=get_request_id(request),
        user_id=getattr(request.state, "user_id", None),
        tenant_id=getattr(request.state, "tenant_id", None),
        user_email=email if isinstance(email, str) and email else None,
    )
