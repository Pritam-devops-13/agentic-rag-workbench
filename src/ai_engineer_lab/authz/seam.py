"""The ``authorize()`` seam — the only place that decides whether an action is allowed.

Every route, service and background task calls into this module. The backend
behind it (``RoleBackend`` now, FGA later) can be replaced with ``set_backend``
without touching a single call site.

Guarantees that hold regardless of backend:

* default-deny: unknown actions are denied;
* resource-scoped actions require a ``Resource`` of the right type;
* a resource in another tenant is always denied;
* fail-closed: any backend error or malformed decision is a denial.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from ai_engineer_lab.authz.actions import ACTION_RESOURCE_TYPE, Action
from ai_engineer_lab.authz.backend import PolicyBackend, RoleBackend
from ai_engineer_lab.authz.errors import AuthorizationError
from ai_engineer_lab.authz.models import (
    AuthenticatedUser,
    AuthzContext,
    Decision,
    DenyReason,
    Resource,
)
from ai_engineer_lab.authz.platform import is_platform_session

logger = logging.getLogger("ai_engineer_lab.authz")

_backend: PolicyBackend = RoleBackend()
_MAX_ACTION_LABEL = 64


def set_backend(backend: PolicyBackend) -> None:
    """Install the policy backend (tests, or FGA at the swap-over)."""
    global _backend
    _backend = backend


def get_backend() -> PolicyBackend:
    return _backend


def _require_user(user: object) -> AuthenticatedUser:
    if not isinstance(user, AuthenticatedUser):
        # A programming error, not a policy outcome: refuse loudly rather than
        # guessing at identity from a dict or request object.
        raise TypeError("authorize() requires an AuthenticatedUser")
    return user


def _coerce_action(action: Action | str) -> Action | None:
    try:
        return Action(action)
    except ValueError:
        return None


def _label(action: Action | str) -> str:
    return (action.value if isinstance(action, Action) else str(action))[:_MAX_ACTION_LABEL]


def _invariants(
    user: AuthenticatedUser, action: Action, resource: Resource | None
) -> Decision | None:
    # The platform organization holds no customer data and its people run the platform, they do not use it: whatever
    # role WorkOS gave the session, no tenant action is allowed. Checked before any backend, so no backend can undo it.
    try:
        if is_platform_session(user):
            return Decision(False, DenyReason.PLATFORM_SESSION)
    except Exception as exc:
        logger.exception("authz platform check error: %s", type(exc).__name__)
        return Decision(False, DenyReason.BACKEND_ERROR)
    expected = ACTION_RESOURCE_TYPE.get(action)
    if expected is not None:
        if resource is None:
            return Decision(False, DenyReason.RESOURCE_REQUIRED)
        if resource.type is not expected:
            return Decision(False, DenyReason.RESOURCE_TYPE_MISMATCH)
    if resource is not None and resource.tenant_id != user.tenant_id:
        return Decision(False, DenyReason.TENANT_MISMATCH)
    return None


async def _decide(
    user: AuthenticatedUser,
    action_in: Action | str,
    resource: Resource | None,
    context: AuthzContext | None,
) -> tuple[Decision, Action | None]:
    action = _coerce_action(action_in)
    if action is None:
        return Decision(False, DenyReason.UNKNOWN_ACTION), None
    early = _invariants(user, action, resource)
    if early is not None:
        return early, action
    try:
        decision = await _backend.check(user, action, resource, context or AuthzContext())
    except Exception as exc:
        logger.exception("authz backend error: %s", type(exc).__name__)
        return Decision(False, DenyReason.BACKEND_ERROR), action
    if not isinstance(decision, Decision):
        logger.error("authz backend returned %s instead of Decision", type(decision).__name__)
        return Decision(False, DenyReason.BACKEND_ERROR), action
    return decision, action


def _log_allows() -> bool:
    try:
        from ai_engineer_lab.core.config import get_settings

        return bool(get_settings().authz_log_allows)
    except Exception:
        return False


def _audit(
    user: AuthenticatedUser,
    action_in: Action | str,
    resource: Resource | None,
    context: AuthzContext | None,
    decision: Decision,
) -> None:
    """One structured record per decision. Denials always; allows when enabled.

    Carries ids and enums only — never tokens, emails or free text.
    """
    if decision.allowed and not _log_allows():
        return
    logger.log(
        logging.INFO if decision.allowed else logging.WARNING,
        "authz_decision",
        extra={
            "fields": {
                "event": "authz_decision",
                "decision": "allow" if decision.allowed else "deny",
                "reason": decision.reason.value if decision.reason else None,
                "action": _label(action_in),
                "user_id": user.user_id,
                "tenant_id": user.tenant_id,
                "role": user.role,
                "dev_principal": user.is_dev,
                "resource_type": resource.type.value if resource else None,
                "resource_id": resource.id if resource else None,
                "backend": type(_backend).__name__,
                "request_id": context.request_id if context else None,
            }
        },
    )


async def authorize(
    user: AuthenticatedUser,
    action: Action | str,
    resource: Resource | None = None,
    context: AuthzContext | None = None,
) -> None:
    """Raise ``AuthorizationError`` unless ``user`` may perform ``action``."""
    user = _require_user(user)
    decision, _ = await _decide(user, action, resource, context)
    _audit(user, action, resource, context, decision)
    if not decision.allowed:
        reason = decision.reason if decision.reason is not None else DenyReason.BACKEND_ERROR
        raise AuthorizationError(_label(action), reason, resource)


async def can(
    user: AuthenticatedUser,
    action: Action | str,
    resource: Resource | None = None,
    context: AuthzContext | None = None,
) -> bool:
    """Non-raising variant for UI hints and filtering.

    Not audited: denials are an expected outcome here. Backend failures are
    still logged by ``_decide`` and still count as ``False``.
    """
    user = _require_user(user)
    decision, _ = await _decide(user, action, resource, context)
    return decision.allowed


async def grant(resource: Resource, subject_id: str, relation: str = "owner") -> None:
    """Record a relationship when a resource is created or shared."""
    await _backend.grant(resource, subject_id, relation)


async def revoke(resource: Resource, subject_id: str | None = None) -> None:
    """Drop relationships when a resource is deleted or unshared."""
    await _backend.revoke(resource, subject_id)


async def filter_authorized(
    user: AuthenticatedUser,
    action: Action | str,
    resources: Sequence[Resource],
    context: AuthzContext | None = None,
) -> list[Resource]:
    """Return the resources ``user`` may perform ``action`` on (fail-closed: [] on error)."""
    user = _require_user(user)
    parsed = _coerce_action(action)
    if parsed is None:
        return []
    candidates = [r for r in resources if _invariants(user, parsed, r) is None]
    if not candidates:
        return []
    try:
        allowed = await _backend.filter_authorized(
            user, parsed, candidates, context or AuthzContext()
        )
    except Exception as exc:
        logger.exception("authz backend error: %s", type(exc).__name__)
        return []
    # Never trust a backend to return only what it was given (and deduplicate in O(n)).
    allowed_set = set(candidates)
    seen: set[Resource] = set()
    result: list[Resource] = []
    for r in allowed:
        if r in allowed_set and r not in seen:
            seen.add(r)
            result.append(r)
    return result
