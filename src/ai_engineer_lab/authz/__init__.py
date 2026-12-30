"""Centralized authorization: every permission check goes through ``authorize()``.

Call sites import from here and never depend on the backend that answers:

    from ai_engineer_lab.authz import Action, Resource, ResourceType, authorize

    await authorize(user, Action.DOCUMENT_DELETE, Resource(ResourceType.DOCUMENT, doc_id, tenant, owner))

Sync code (sync FastAPI handlers, scripts, job workers) uses ``authz.sync``.
"""

from ai_engineer_lab.authz.actions import ACTION_RESOURCE_TYPE, Action, ResourceType
from ai_engineer_lab.authz.backend import ROLE_PERMISSIONS, PolicyBackend, RoleBackend, Scope
from ai_engineer_lab.authz.errors import AuthenticationRequired, AuthorizationError
from ai_engineer_lab.authz.models import (
    AuthenticatedUser,
    AuthzContext,
    Decision,
    DenyReason,
    Resource,
)
from ai_engineer_lab.authz.seam import (
    authorize,
    can,
    filter_authorized,
    get_backend,
    grant,
    revoke,
    set_backend,
)

__all__ = [
    "ACTION_RESOURCE_TYPE",
    "ROLE_PERMISSIONS",
    "Action",
    "AuthenticatedUser",
    "AuthenticationRequired",
    "AuthorizationError",
    "AuthzContext",
    "Decision",
    "DenyReason",
    "PolicyBackend",
    "Resource",
    "ResourceType",
    "RoleBackend",
    "Scope",
    "authorize",
    "can",
    "filter_authorized",
    "get_backend",
    "grant",
    "revoke",
    "set_backend",
]
