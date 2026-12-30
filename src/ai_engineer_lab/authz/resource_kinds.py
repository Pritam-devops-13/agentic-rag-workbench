"""Pure resource-kind role ladders, mirrored WorkOS permission maps, and DTOs.

Separated from ``resource_access.py`` so callers and tests inspecting role definitions
never pull in the WorkOS SDK or async HTTP transport. Permission maps are frozen with
``MappingProxyType`` to match ``ROLE_PERMISSIONS`` and ``ACTION_RESOURCE_TYPE``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

COLLECTION_READ = "collection:read"
COLLECTION_WRITE = "collection:write"
COLLECTION_MANAGE = "collection:manage"
CHANNEL_READ = "channel:read"
CHANNEL_POST = "channel:post"
CHANNEL_MANAGE = "channel:manage"
AGENT_RUN = "agent:run"


@dataclass(frozen=True)
class RoleSpec:
    key: str  # what the app and its API call the role: "viewer"
    slug: str  # what WorkOS calls it: "conversation-viewer"
    permission: str  # the permission that marks this rung of the ladder: "conversation:read"
    # Permissions the role holds on its own resource that sit below the rung's mark and belong to no rung of their own:
    # a workspace member holds ``project:read`` as well as ``project:edit``.
    also: tuple[str, ...] = ()

    @property
    def permissions(self) -> tuple[str, ...]:
        """Everything this rung holds on its own resource, weakest first."""
        return (*self.also, self.permission)


@dataclass(frozen=True)
class ResourceKind:
    type_slug: str
    roles: tuple[
        RoleSpec, ...
    ]  # weakest first: each role includes the permissions of those before it
    default_name: str

    def role(self, key: str) -> RoleSpec:
        for spec in self.roles:
            if spec.key == key:
                return spec
        raise ValueError(f"{self.type_slug} has no role {key!r}")

    @property
    def weakest(self) -> str:
        """The permission that says a person can at least see the resource."""
        return self.roles[0].permissions[0]

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(spec.key for spec in self.roles)

    @property
    def slug_to_key(self) -> dict[str, str]:
        return {spec.slug: spec.key for spec in self.roles}

    def key_for_permissions(self, held: set[str]) -> str | None:
        """The strongest role whose rung is among the permissions ``held``; None when none of them is."""
        found = None
        for spec in self.roles:
            if spec.permission in held:
                found = spec.key
        return found


CONVERSATION = ResourceKind(
    "conversation",
    (
        RoleSpec("viewer", "conversation-viewer", "conversation:read"),
        RoleSpec("editor", "conversation-editor", "conversation:write"),
    ),
    "Conversation",
)
COLLECTION = ResourceKind(
    "collection",
    (
        RoleSpec("reader", "collection-reader", COLLECTION_READ),
        RoleSpec("contributor", "collection-contributor", COLLECTION_WRITE),
        RoleSpec("owner", "collection-owner", COLLECTION_MANAGE),
    ),
    "Collection",
)
# A channel is a shared conversation inside a workspace. Nobody is given a role on a channel itself: the workspace's roles
# carry these permissions down to it (every person or group with a role on the workspace is in all its channels). The
# rungs exist so the permission checks name a rung and the access tests can model it.
CHANNEL = ResourceKind(
    "channel",
    (
        RoleSpec("reader", "channel-reader", CHANNEL_READ),
        RoleSpec("poster", "channel-poster", CHANNEL_POST),
        RoleSpec("owner", "channel-owner", CHANNEL_MANAGE),
    ),
    "Channel",
)
# An agent an administrator placed in a workspace (agents/spec.py ``project_id``). Nobody is given a role on an agent: the
# workspace's roles carry ``agent:run`` down to it, as they carry the channel permissions. Owners get no edit permission
# on it: agents are created, changed and deleted by administrators (an owner asks, docs/access_requests.md).
AGENT = ResourceKind("agent", (RoleSpec("runner", "agent-runner", AGENT_RUN),), "Agent")
PROJECT = ResourceKind(
    "project",
    (
        # Two roles (docs/access_requests.md): a member reads, chats, uploads and creates inside the workspace; an owner also
        # manages its content and may ask an administrator to change who is in it. There is no read-only role.
        RoleSpec("member", "project-member", "project:edit", also=("project:read",)),
        RoleSpec("owner", "project-owner", "project:manage"),
    ),
    "Workspace",
)
KINDS: Mapping[str, ResourceKind] = MappingProxyType(
    {kind.type_slug: kind for kind in (CONVERSATION, COLLECTION, PROJECT, CHANNEL, AGENT)}
)

# What a role on a workspace grants on the collections, channels, and agents inside it. Mirrors the role definitions
# in the WorkOS dashboard (docs/permission_aware_rag.md).
CHILD_PERMISSIONS: Mapping[str, Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "project": MappingProxyType(
            {
                "member": frozenset(
                    {
                        COLLECTION_READ,
                        COLLECTION_WRITE,
                        CHANNEL_READ,
                        CHANNEL_POST,
                        AGENT_RUN,
                    }
                ),
                "owner": frozenset(
                    {
                        COLLECTION_READ,
                        COLLECTION_WRITE,
                        COLLECTION_MANAGE,
                        CHANNEL_READ,
                        CHANNEL_POST,
                        CHANNEL_MANAGE,
                        AGENT_RUN,
                    }
                ),
            }
        )
    }
)
# The collection role a workspace role amounts to on the collections inside it.
INHERITED_ROLE: Mapping[str, str] = MappingProxyType({"member": "contributor", "owner": "owner"})
# What each organization role holds organization-wide in the dashboard (also mirrored, as above).
ORG_ROLE_PERMISSIONS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "admin": frozenset(
            {
                "project:read",
                "project:edit",
                "project:manage",
                COLLECTION_READ,
                COLLECTION_WRITE,
                COLLECTION_MANAGE,
                CHANNEL_READ,
                CHANNEL_POST,
                CHANNEL_MANAGE,
                AGENT_RUN,
            }
        ),
        "member": frozenset(),
    }
)


def role_permissions(kind: ResourceKind, role: str) -> frozenset[str]:
    """The permissions a role holds on its own resource: its rung and every rung below it."""
    rung = kind.keys.index(role)
    return frozenset(perm for spec in kind.roles[: rung + 1] for perm in spec.permissions)


@dataclass(frozen=True)
class Grant:
    """One person's access to one resource."""

    user_id: str
    membership_id: str
    role: str  # a role key of the kind


@dataclass(frozen=True)
class GroupGrant:
    """A group's access to one resource: every member of the group holds ``role`` on it."""

    group_id: str
    role: str


@dataclass(frozen=True)
class Assignment:
    """One direct role assignment: ``role`` (a role key) on the resource of ``resource_type`` called ``resource_id``."""

    resource_type: str
    resource_id: str
    role: str
