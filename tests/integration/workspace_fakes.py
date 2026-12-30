"""A fake WorkOS that models what the workspace and collection routes depend on, including *inheritance*.

Resources have parents (a collection sits under a workspace, or under the organization); a role on a workspace carries
its collection permissions down to the collections inside it; a group's role reaches every member; an organization-level
permission (what the administrator role holds in the dashboard) applies to everything. ``check`` answers from that, so a
test says who holds what and the routes find out what follows.

It mirrors the real behaviour found on Staging (scripts/verify_workos_authz.py): deleting a resource clears the roles of
people but leaves a group's role behind.
"""

from __future__ import annotations

from ai_engineer_lab.authz.resource_access import CHILD_PERMISSIONS as _CHILD
from ai_engineer_lab.authz.resource_access import KINDS, Assignment, Grant, GroupGrant, ResourceKind

CHILD_PERMISSIONS = {k: {r: set(v) for r, v in d.items()} for k, d in _CHILD.items()}


class FakeWorkOS:
    def __init__(self) -> None:
        self.parent: dict[tuple[str, str], tuple[str, str] | None] = {}
        self.roles: dict[tuple[str, str], dict[str, str]] = {}  # resource -> membership -> role key
        self.group_roles: dict[
            tuple[str, str], dict[str, str]
        ] = {}  # resource -> group -> role key
        self.groups: dict[str, set[str]] = {}  # group id -> memberships
        self.org_permissions: dict[
            str, set[str]
        ] = {}  # membership -> permissions held organization-wide
        self.users: dict[str, str] = {}  # membership -> user id
        self.fail: Exception | None = None
        self.calls: list[tuple] = []

    def access(self, kind: ResourceKind) -> FakeKindAccess:
        return FakeKindAccess(self, kind)

    # ── the model ─────────────────────────────────────────────────────────────

    def _roles_on(
        self, resource: tuple[str, str], membership: str
    ) -> list[tuple[tuple[str, str], str]]:
        found = []
        if (role := self.roles.get(resource, {}).get(membership)) is not None:
            found.append((resource, role))
        for group, members in self.groups.items():
            if (
                membership in members
                and (role := self.group_roles.get(resource, {}).get(group)) is not None
            ):
                found.append((resource, role))
        return found

    def permissions(self, membership: str, resource: tuple[str, str]) -> set[str]:
        held = set(self.org_permissions.get(membership, set()))
        node: tuple[str, str] | None = resource
        while node is not None:
            for where, role in self._roles_on(node, membership):
                kind = KINDS[where[0]]
                rungs = kind.keys.index(role)
                held |= {perm for spec in kind.roles[: rungs + 1] for perm in spec.permissions}
                # The role's permissions on the kinds below it. Permission names are distinct per kind, so carrying
                # them all up the chain is harmless: only a check for a child permission can use them.
                held |= CHILD_PERMISSIONS.get(where[0], {}).get(role, set())
            node = self.parent.get(node)
        return held

    def exists(self, resource: tuple[str, str]) -> bool:
        return resource in self.parent


class FakeKindAccess:
    def __init__(self, world: FakeWorkOS, kind: ResourceKind) -> None:
        self.w = world
        self.kind = kind

    def _go(self, *call: object) -> None:
        self.w.calls.append(call)
        if self.w.fail is not None:
            raise self.w.fail

    def _res(self, rid: str) -> tuple[str, str]:
        return (self.kind.type_slug, rid)

    async def check(self, membership_id: str, resource_id: str, permission: str) -> bool:
        self._go("check", membership_id, resource_id, permission)
        res = self._res(resource_id)
        return self.w.exists(res) and permission in self.w.permissions(membership_id, res)

    async def ensure_resource(self, organization_id, resource_id, name, parent=None) -> None:
        self._go("ensure_resource", resource_id, parent)
        self.w.parent.setdefault(self._res(resource_id), parent)

    async def move_resource(self, organization_id, resource_id, parent) -> None:
        self._go("move_resource", resource_id, parent)
        self.w.parent[self._res(resource_id)] = parent

    async def assign(self, membership_id: str, resource_id: str, role: str) -> None:
        self._go("assign", membership_id, resource_id, role)
        assert self.w.exists(self._res(resource_id)), "assign before ensure_resource"
        self.w.roles.setdefault(self._res(resource_id), {})[membership_id] = role

    async def unassign(self, membership_id: str, resource_id: str) -> None:
        self._go("unassign", membership_id, resource_id)
        self.w.roles.get(self._res(resource_id), {}).pop(membership_id, None)

    async def grants(self, organization_id: str, resource_id: str) -> list[Grant]:
        self._go("grants", resource_id)
        return [
            Grant(self.w.users.get(m, m), m, role)
            for m, role in self.w.roles.get(self._res(resource_id), {}).items()
        ]

    async def shared_with(self, membership_id: str) -> list[str]:
        self._go("shared_with", membership_id)
        return [
            r[1]
            for r in self.w.roles
            if r[0] == self.kind.type_slug and membership_id in self.w.roles[r]
        ]

    async def readable_ids(
        self, membership_id: str, permission: str, parent: tuple[str, str]
    ) -> list[str]:
        self._go("readable_ids", membership_id, permission, parent)
        want = None if parent[0] == "organization" else parent
        return [
            res[1]
            for res, p in self.w.parent.items()
            if res[0] == self.kind.type_slug
            and p == want
            and permission in self.w.permissions(membership_id, res)
        ]

    async def assignments(self, membership_id: str) -> list[Assignment]:
        self._go("assignments", membership_id)
        return [
            Assignment(res[0], res[1], by[membership_id])
            for res, by in self.w.roles.items()
            if membership_id in by and res[0] != "conversation"
        ]

    async def group_assignments(self, group_id: str) -> list[Assignment]:
        self._go("group_assignments", group_id)
        return [
            Assignment(res[0], res[1], by[group_id])
            for res, by in self.w.group_roles.items()
            if group_id in by and res[0] != "conversation"
        ]

    async def membership_groups(self, membership_id: str) -> list[str]:
        self._go("membership_groups", membership_id)
        return [g for g, members in self.w.groups.items() if membership_id in members]

    async def assign_group(self, group_id: str, resource_id: str, role: str) -> None:
        self._go("assign_group", group_id, resource_id, role)
        self.w.group_roles.setdefault(self._res(resource_id), {})[group_id] = role

    async def unassign_group(self, group_id: str, resource_id: str) -> None:
        self._go("unassign_group", group_id, resource_id)
        self.w.group_roles.get(self._res(resource_id), {}).pop(group_id, None)

    async def group_role(self, group_id: str, resource_id: str) -> str | None:
        self._go("group_role", group_id, resource_id)
        return self.w.group_roles.get(self._res(resource_id), {}).get(group_id)

    async def group_grants(self, group_ids: list[str], resource_id: str) -> list[GroupGrant]:
        self._go("group_grants", tuple(group_ids), resource_id)
        held = self.w.group_roles.get(self._res(resource_id), {})
        return [GroupGrant(g, held[g]) for g in group_ids if g in held]

    async def delete_resource(self, organization_id: str, resource_id: str) -> None:
        self._go("delete_resource", resource_id)
        res = self._res(resource_id)
        self.w.parent.pop(res, None)
        self.w.roles.pop(
            res, None
        )  # people's roles go; a group's role is left behind, as on the real thing

    async def resource_ids(self, organization_id: str) -> list[str]:
        self._go("resource_ids")
        return sorted(r[1] for r in self.w.parent if r[0] == self.kind.type_slug)


class FakeOrgGroups:
    """The groups client over the same fake: names, and who is in each group."""

    def __init__(self, world: FakeWorkOS, org: str) -> None:
        from ai_engineer_lab.api.org_groups import Group

        self.w, self.org, self._group = world, org, Group
        self.names: dict[str, str] = {}

    def add(self, group_id: str, name: str, *memberships: str) -> str:
        self.names[group_id] = name
        self.w.groups[group_id] = set(memberships)
        return group_id

    async def groups(self, organization_id: str):
        return [self._group(g, n, "") for g, n in self.names.items()]

    async def members(self, organization_id: str, group_id: str):
        from ai_engineer_lab.api.org_groups import GroupMember

        if group_id not in self.names:
            return None
        return [GroupMember(self.w.users[m], m) for m in sorted(self.w.groups[group_id])]
