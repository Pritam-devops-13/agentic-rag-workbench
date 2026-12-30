"""Facts about the caller that come from the verified session."""

from __future__ import annotations

from starlette.requests import Request


def user_email(request: Request) -> str | None:
    """The signed-in user's email, or None (for example when authentication is off)."""
    auth_user = getattr(request.state, "auth_user", None)
    email = auth_user.get("email") if isinstance(auth_user, dict) else None
    return email if isinstance(email, str) and email else None
