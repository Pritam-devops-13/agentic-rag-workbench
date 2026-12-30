"""Builds the ``AuthenticatedUser`` the seam checks — in exactly one place.

The only input is the record ``AuthenticationMiddleware`` stores after WorkOS
verification (``request.state.auth_user``). Client-supplied headers such as
``X-User-Id`` play no part in identity.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from ai_engineer_lab.authz.errors import AuthenticationRequired
from ai_engineer_lab.authz.models import AuthenticatedUser

logger = logging.getLogger("ai_engineer_lab.authz")

DEV_USER_ID = "dev-user"
DEV_TENANT_ID = "dev-tenant"
LOCAL_ENVIRONMENT = "local"

DEV_USER = AuthenticatedUser(
    user_id=DEV_USER_ID,
    tenant_id=DEV_TENANT_ID,
    role="admin",
    email=None,
    session_id=None,
    is_dev=True,
)

_dev_principal_announced = False


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def user_from_auth_record(record: object, session_id: object = None) -> AuthenticatedUser:
    """Convert the verified WorkOS profile record into a principal."""
    if not isinstance(record, Mapping):
        raise AuthenticationRequired("no verified identity on this request")
    user_id = _text(record.get("workos_id"))
    tenant_id = _text(record.get("tenant_id"))
    role = _text(record.get("role"))
    if user_id is None or tenant_id is None or role is None:
        raise AuthenticationRequired("verified identity is incomplete")
    return AuthenticatedUser(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        email=_text(record.get("email")),
        session_id=_text(session_id),
        membership_id=_text(record.get("membership_id")),
    )


def resolve_user(
    record: object | None,
    session_id: object = None,
    *,
    auth_enabled: bool,
    environment: str,
) -> AuthenticatedUser:
    """Return the caller's principal, or raise ``AuthenticationRequired``.

    No verified record means no principal. The single exception is an explicit,
    loudly-logged development principal when authentication is switched off in
    the ``local`` environment (``Settings`` refuses auth-off elsewhere).
    """
    if record is not None:
        return user_from_auth_record(record, session_id)
    if not auth_enabled and environment == LOCAL_ENVIRONMENT:
        global _dev_principal_announced
        if not _dev_principal_announced:
            _dev_principal_announced = True
            logger.warning(
                "authz: AUTH_ENABLED=false in the local environment - every request runs as the "
                "development principal %r (role=admin). Never use this outside local development.",
                DEV_USER_ID,
            )
        return DEV_USER
    raise AuthenticationRequired("authentication is required")
