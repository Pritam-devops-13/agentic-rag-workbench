"""The platform control plane's own permissions, apart from every organization's.

Organization roles (admin, owner, member) govern one organization's resources. The people who run the platform across
organizations are a different thing, so they get a different vocabulary, a different check and no way into the tenant
side:

* A **platform session** is one signed in under the platform organization (``PLATFORM_ORG_ID``), which holds no
  customer data. ``authorize()`` refuses every tenant action for it (``DenyReason.PLATFORM_SESSION``), whatever its
  WorkOS role says.
* The platform **role** is "supervisor". It is not a WorkOS role: it comes from ``PLATFORM_SUPERVISORS`` (a list of WorkOS
  user ids), so no customer administrator can grant it and nobody with database access can give it to themselves.
  (Naming the person's WorkOS role in the platform organization "supervisor" too is only a label to avoid confusion; it
  grants nothing, and a role the role table does not know is denied everywhere in a customer organization.)
* Both must hold: the session is in the platform organization AND the user is listed. A listed supervisor who signs in
  under a customer organization has no platform permissions there.

Anything missing (no platform organization configured, user not listed, unknown role) is a denial.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from ai_engineer_lab.authz.models import AuthenticatedUser

if TYPE_CHECKING:
    from ai_engineer_lab.core.config import Settings


class PlatformAction(StrEnum):
    # Using the platform console at all (who am I, what may I see).
    ACCESS = "platform:access"
    # The organizations on the platform and what they spend: numbers, never what is inside them.
    ORGS_READ = "platform:orgs_read"
    # Create an organization, and remove a person from one. The supervisor still reads no chat, document or agent of any
    # organization: what they see of a person is a name, an e-mail address and a role.
    ORGS_WRITE = "platform:orgs_write"
    USAGE_READ = "platform:usage_read"
    # Platform-wide metrics and the consoles behind them (traffic, latency, errors). Never prompts, answers or documents.
    OBSERVABILITY_READ = "platform:observability_read"
    LIMITS_READ = "platform:limits_read"
    LIMITS_WRITE = "platform:limits_write"
    # Invite a person to an organization, including one who has no WorkOS account yet. An organization's own administrator can
    # only invite people who already have an account, so this is how a person new to the platform arrives. It sends an
    # invitation and nothing more: the supervisor still reads no member list, chat or document of the organization.
    INVITES_WRITE = "platform:invites_write"
    # Switch a feature off (or back on) for the whole platform at run time, without a deploy: web search today. A supervisor sees no
    # chat, document or agent of any organization by doing it; the change, who made it and why are logged.
    SWITCHES_WRITE = "platform:switches_write"


SUPERVISOR = "supervisor"

# One role for now. A read-only one (for someone who may look but not change limits) would be a second entry here that
# leaves out ``LIMITS_WRITE``, listed in its own setting.
PLATFORM_ROLE_PERMISSIONS: Mapping[str, frozenset[PlatformAction]] = MappingProxyType(
    {SUPERVISOR: frozenset(PlatformAction)}
)


def _settings() -> Settings:
    from ai_engineer_lab.core.config import get_settings

    return get_settings()


def is_platform_tenant(tenant_id: object) -> bool:
    """Whether ``tenant_id`` is the platform organization. False when no platform organization is configured."""
    platform = _settings().platform_org_id
    return bool(platform) and tenant_id == platform


def is_platform_session(user: AuthenticatedUser) -> bool:
    """Whether the caller signed in under the platform organization."""
    return is_platform_tenant(user.tenant_id)


def platform_role(tenant_id: object, user_id: object) -> str | None:
    """The platform role of ``user_id`` in a session under ``tenant_id``, or None.

    None unless the session is in the platform organization and the user is a listed supervisor.
    """
    if not is_platform_tenant(tenant_id) or not isinstance(user_id, str):
        return None
    return SUPERVISOR if user_id in _settings().platform_supervisors else None


def platform_role_of(user: AuthenticatedUser) -> str | None:
    return platform_role(user.tenant_id, user.user_id)


def platform_allows(user: AuthenticatedUser, action: PlatformAction) -> bool:
    role = platform_role_of(user)
    return role is not None and action in PLATFORM_ROLE_PERMISSIONS[role]


def platform_permissions(user: AuthenticatedUser) -> list[str]:
    role = platform_role_of(user)
    if role is None:
        return []
    return sorted(action.value for action in PLATFORM_ROLE_PERMISSIONS[role])


def record_platform_role(record: object) -> str | None:
    """``platform_role`` for the verified auth record (a dict with ``tenant_id`` and ``workos_id``), as the menu flags see it."""
    if not isinstance(record, Mapping):
        return None
    return platform_role(record.get("tenant_id"), record.get("workos_id"))


def record_is_platform_session(record: object) -> bool:
    return isinstance(record, Mapping) and is_platform_tenant(record.get("tenant_id"))
