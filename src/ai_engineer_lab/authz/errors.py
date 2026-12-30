"""Exceptions raised by the seam. The API layer maps them to 401/403/404."""

from __future__ import annotations

from ai_engineer_lab.authz.models import DenyReason, Resource

# Denials about *someone else's* object are reported as "not found" so the API
# cannot be used to probe which ids exist in other tenants or accounts.
_CONCEALED_REASONS = frozenset({DenyReason.TENANT_MISMATCH, DenyReason.NOT_OWNER})


class AuthenticationRequired(Exception):
    """No verified identity is available for this request (HTTP 401)."""


class AuthorizationError(Exception):
    """The caller is authenticated but may not perform the action."""

    def __init__(self, action: str, reason: DenyReason, resource: Resource | None = None) -> None:
        super().__init__(f"not authorized: {action} ({reason.value})")
        self.action = action
        self.reason = reason
        self.resource = resource

    @property
    def conceal(self) -> bool:
        """True when the response should be 404 rather than 403."""
        return self.resource is not None and self.reason in _CONCEALED_REASONS
