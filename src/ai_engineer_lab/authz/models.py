"""Value types shared by the authorization seam and its backends."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ai_engineer_lab.authz.actions import ResourceType


class DenyReason(StrEnum):
    """Why a request was denied. Safe to log; never shown to API clients."""

    UNKNOWN_ACTION = "unknown_action"
    UNKNOWN_ROLE = "unknown_role"
    ROLE_NOT_PERMITTED = "role_not_permitted"
    TENANT_MISMATCH = "tenant_mismatch"
    NOT_OWNER = "not_owner"
    RESOURCE_REQUIRED = "resource_required"
    RESOURCE_TYPE_MISMATCH = "resource_type_mismatch"
    BACKEND_ERROR = "backend_error"
    # Signed in under the platform organization: a session with no tenant, which may use /platform and nothing else.
    PLATFORM_SESSION = "platform_session"


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """The verified identity a check is made for.

    Built in exactly one place (``authz.principal``) from the WorkOS-verified
    session record; route and service code never reads role/tenant straight
    off ``request.state``.
    """

    user_id: str
    tenant_id: str
    role: str
    email: str | None = None
    session_id: str | None = None
    is_dev: bool = False
    # WorkOS organization-membership id: the subject FGA checks and role assignments use.
    membership_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("user_id", "tenant_id", "role"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"AuthenticatedUser.{name} must be a non-empty string")


@dataclass(frozen=True, slots=True)
class Resource:
    """A specific object an action targets.

    ``tenant_id`` is mandatory: ``authorize()`` denies any mismatch with the
    caller's tenant regardless of which backend is installed. ``owner_id`` is
    an attribute hint supplied by the caller that loaded the object; a
    relationship backend (FGA) may ignore it and answer from its own tuples.
    """

    type: ResourceType
    id: str
    tenant_id: str
    owner_id: str | None = None
    # The caller that loaded the object knows whether anyone besides the owner was ever given access to it. A
    # backend that asks a remote service about shares skips the call when this is False.
    shared: bool = False
    # A document in a collection that WorkOS governs (restricted, or inside a workspace): the id of that collection.
    # The seam then asks WorkOS about the collection instead of applying the role table to the document.
    via_collection: str | None = None
    # The governing collection is readable by the whole organization (visibility "org"): reads follow the role table,
    # and only changes need a role on the collection. Also set on a collection itself when it is open.
    collection_open: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id or not isinstance(self.tenant_id, str) or not self.tenant_id:
            raise ValueError("Resource.id and Resource.tenant_id must be non-empty strings")


@dataclass(frozen=True, slots=True, kw_only=True)
class AuthzContext:
    """Typed, closed set of request attributes a policy may consult.

    A dataclass rather than a free ``dict``: an unexpected key is a
    ``TypeError`` at the call site instead of silently-ignored policy input.
    Add fields here (e.g. model, data sensitivity) when a backend needs them.
    """

    request_id: str | None = None
    risk_level: str | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: DenyReason | None = None

    def __post_init__(self) -> None:
        if self.allowed and self.reason is not None:
            raise ValueError("an allowed Decision cannot carry a deny reason")
        if not self.allowed and self.reason is None:
            raise ValueError("a denied Decision must carry a reason")
