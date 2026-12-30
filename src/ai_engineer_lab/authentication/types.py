"""Shared typed records for the authentication module."""

from __future__ import annotations

from typing import NotRequired, TypedDict


class AuthUserRecord(TypedDict):
    """Verified user identity stored in PostgreSQL and attached to ``request.state.auth_user``."""

    first_name: str | None
    last_name: str | None
    email: str
    workos_id: str
    tenant_id: str
    role: str
    membership_id: NotRequired[str]
    feature_flags: NotRequired[list[str]]
    permissions: NotRequired[list[str]]
