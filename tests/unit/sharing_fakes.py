"""An in-memory ConversationAccess with the semantics the sharing code relies on (shared by its unit tests)."""

from __future__ import annotations

from ai_engineer_lab.api.org_groups import Group, GroupMember
from ai_engineer_lab.authz.conversation_access import EDITOR, VIEWER, Grant, GroupGrant


class FakeAccess:
    def __init__(self) -> None:
        self.resources: set[str] = set()
        self.roles: dict[
            str, dict[str, str]
        ] = {}  # conversation id -> membership id -> viewer|editor
        self.users: dict[str, str] = {}  # membership id -> user id
        self.group_roles: dict[
            str, dict[str, str]
        ] = {}  # conversation id -> group id -> viewer|editor
        self.group_members: dict[
            str, dict[str, str]
        ] = {}  # group id -> membership id -> user id (FakeGroups.of)
        self.fail: Exception | None = None  # raised by every call, to look like WorkOS being down
        self.calls: list[tuple] = []

    def _go(self, *call: object) -> None:
        self.calls.append(call)
        if self.fail is not None:
            raise self.fail

    async def check(self, membership_id: str, conversation_id: str, permission: str) -> bool:
        self._go("check", membership_id, conversation_id, permission)
        roles = [self.roles.get(conversation_id, {}).get(membership_id)]
        roles += [
            role
            for group, role in self.group_roles.get(conversation_id, {}).items()
            if membership_id in self.group_members.get(group, {})
        ]
        held = [r for r in roles if r is not None]
        if not held:
            return False
        return permission == "conversation:read" or (
            permission == "conversation:write" and EDITOR in held
        )

    async def ensure_resource(self, organization_id: str, conversation_id: str, name: str) -> None:
        self._go("ensure_resource", organization_id, conversation_id)
        self.resources.add(conversation_id)

    async def assign(self, membership_id: str, conversation_id: str, role: str) -> None:
        self._go("assign", membership_id, conversation_id, role)
        assert conversation_id in self.resources, "assign before ensure_resource"
        self.roles.setdefault(conversation_id, {})[membership_id] = role

    async def unassign(self, membership_id: str, conversation_id: str) -> None:
        self._go("unassign", membership_id, conversation_id)
        self.roles.get(conversation_id, {}).pop(membership_id, None)

    async def grants(self, organization_id: str, conversation_id: str) -> list[Grant]:
        self._go("grants", organization_id, conversation_id)
        return [
            Grant(self.users.get(membership, membership), membership, role)
            for membership, role in self.roles.get(conversation_id, {}).items()
        ]

    async def shared_with(self, membership_id: str) -> list[str]:
        self._go("shared_with", membership_id)
        direct = [c for c, who in self.roles.items() if membership_id in who]
        grouped = [
            c
            for c, by_group in self.group_roles.items()
            for group in by_group
            if membership_id in self.group_members.get(group, {})
        ]
        return list(dict.fromkeys(direct + grouped))

    async def assign_group(self, group_id: str, conversation_id: str, role: str) -> None:
        self._go("assign_group", group_id, conversation_id, role)
        assert conversation_id in self.resources, "assign_group before ensure_resource"
        self.group_roles.setdefault(conversation_id, {})[group_id] = role  # replaces the other role

    async def unassign_group(self, group_id: str, conversation_id: str) -> None:
        self._go("unassign_group", group_id, conversation_id)
        self.group_roles.get(conversation_id, {}).pop(group_id, None)

    async def group_role(self, group_id: str, conversation_id: str) -> str | None:
        self._go("group_role", group_id, conversation_id)
        return self.group_roles.get(conversation_id, {}).get(group_id)

    async def group_grants(self, group_ids: list[str], conversation_id: str) -> list[GroupGrant]:
        self._go("group_grants", tuple(group_ids), conversation_id)
        held = self.group_roles.get(conversation_id, {})
        return [GroupGrant(g, held[g]) for g in group_ids if g in held]

    async def delete_resource(self, organization_id: str, conversation_id: str) -> None:
        self._go("delete_resource", organization_id, conversation_id)
        self.resources.discard(conversation_id)
        self.roles.pop(conversation_id, None)
        # Like WorkOS (scripts/verify_workos_authz.py step 18): the cascade clears people's roles but a group's role
        # assignment stays behind, so group_roles is deliberately NOT cleared here.

    async def resource_ids(self, organization_id: str) -> list[str]:
        self._go("resource_ids", organization_id)
        return sorted(self.resources)


class FakeGroups:
    """In-memory WorkOS groups for several organizations; ``of`` is shared with ``FakeAccess.group_members``."""

    def __init__(self) -> None:
        self.by_org: dict[str, dict[str, Group]] = {}
        self.of: dict[str, dict[str, str]] = {}  # group id -> membership id -> user id
        self.fail: Exception | None = None
        self.calls: list[tuple] = []
        self._next = 0

    def _go(self, *call: object) -> None:
        self.calls.append(call)
        if self.fail is not None:
            raise self.fail

    def add_group(self, org: str, name: str, group_id: str | None = None) -> Group:
        self._next += 1
        group = Group(group_id or f"group_{self._next:04d}", name, "")
        self.by_org.setdefault(org, {})[group.id] = group
        self.of.setdefault(group.id, {})
        return group

    async def groups(self, organization_id: str) -> list[Group]:
        self._go("groups", organization_id)
        return sorted(
            self.by_org.get(organization_id, {}).values(), key=lambda g: g.name.casefold()
        )

    async def create(self, organization_id: str, name: str, description: str) -> Group:
        self._go("create", organization_id, name, description)
        group = self.add_group(organization_id, name)
        group = Group(group.id, name, description)
        self.by_org[organization_id][group.id] = group
        return group

    async def update(self, organization_id, group_id, name, description):
        self._go("update", organization_id, group_id, name, description)
        found = self.by_org.get(organization_id, {}).get(group_id)
        if found is None:
            return None
        changed = Group(
            found.id,
            found.name if name is None else name,
            found.description if description is None else description,
        )
        self.by_org[organization_id][group_id] = changed
        return changed

    async def delete(self, organization_id: str, group_id: str) -> bool:
        self._go("delete", organization_id, group_id)
        if self.by_org.get(organization_id, {}).pop(group_id, None) is None:
            return False
        self.of.pop(group_id, None)
        return True

    async def members(self, organization_id: str, group_id: str) -> list[GroupMember] | None:
        self._go("members", organization_id, group_id)
        if group_id not in self.by_org.get(organization_id, {}):
            return None
        return [GroupMember(u, m) for m, u in self.of.get(group_id, {}).items()]

    async def add_member(self, organization_id: str, group_id: str, membership_id: str) -> bool:
        self._go("add_member", organization_id, group_id, membership_id)
        if group_id not in self.by_org.get(organization_id, {}):
            return False
        self.of.setdefault(group_id, {})[membership_id] = membership_id.removeprefix("om_")
        return True

    async def remove_member(self, organization_id: str, group_id: str, membership_id: str) -> bool:
        self._go("remove_member", organization_id, group_id, membership_id)
        if group_id not in self.by_org.get(organization_id, {}):
            return False
        return self.of.get(group_id, {}).pop(membership_id, None) is not None


__all__ = ["EDITOR", "VIEWER", "FakeAccess", "FakeGroups"]
