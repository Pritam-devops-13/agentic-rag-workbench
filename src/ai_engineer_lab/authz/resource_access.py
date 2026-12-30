"""Who may do what on one kind of resource, kept in WorkOS as *resource roles* (docs/permission_aware_rag.md).

A resource kind (conversation, collection, workspace, channel, agent) is a WorkOS resource type with a short ladder of
roles, each defined by the permission that marks its rung (a viewer reads, an editor also writes, an owner also
manages). A person's organization membership, or a group, is given one role on a resource; removing it takes the access
away; WorkOS answers every check, so nothing here is cached.

Pure kind specs, mirrored WorkOS permission maps, and DTOs live in ``authz/resource_kinds.py`` and are re-exported
here for backwards compatibility.

``ResourceAccess`` is the small surface the rest of the code uses, so tests (and another provider) can stand in for
WorkOS. Every call has a timeout, and a failure is raised, never turned into "allowed".

What was learned against a real WorkOS (scripts/verify_workos_authz.py) and is handled here:

* a role a person holds *only through a group* cannot be removed from them (409
  ``cannot_remove_group_sourced_role``): nothing direct to remove is the result wanted, so that one error is tolerated;
* deleting a resource clears people's roles but leaves a group's role assignment behind, so callers clear the groups'
  roles first (``conversation_cleanup.remove_shared_resource``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypeVar

from workos.exceptions import ConflictException, NotFoundException

from ai_engineer_lab.authz.resource_kinds import (
    AGENT,
    CHANNEL,
    CHILD_PERMISSIONS,
    COLLECTION,
    CONVERSATION,
    INHERITED_ROLE,
    KINDS,
    ORG_ROLE_PERMISSIONS,
    PROJECT,
    Assignment,
    Grant,
    GroupGrant,
    ResourceKind,
    RoleSpec,
    role_permissions,
)
from ai_engineer_lab.authz.workos_http import MAX_PAGES, PAGE, WorkOSHttp, WorkOSNotFound, seg

logger = logging.getLogger("ai_engineer_lab.authz")

# WorkOS's answer when a role is removed from a membership that holds it through a group (seen on Staging).
GROUP_SOURCED_ROLE = "cannot_remove_group_sourced_role"
GROUP_CONCURRENCY = (
    5  # parallel WorkOS calls when looking through a person's or an organization's groups
)
ORGANIZATION_TYPE = "organization"  # the root resource every other resource is under by default

T = TypeVar("T")

__all__ = [
    "AGENT",
    "CHANNEL",
    "CHILD_PERMISSIONS",
    "COLLECTION",
    "CONVERSATION",
    "GROUP_CONCURRENCY",
    "GROUP_SOURCED_ROLE",
    "INHERITED_ROLE",
    "KINDS",
    "MAX_PAGES",
    "ORGANIZATION_TYPE",
    "ORG_ROLE_PERMISSIONS",
    "PAGE",
    "PROJECT",
    "Assignment",
    "Grant",
    "GroupGrant",
    "ResourceAccess",
    "ResourceKind",
    "RoleSpec",
    "WorkOSResourceAccess",
    "role_permissions",
]


def _parse_group_assignment(
    item: dict[str, Any], *, kind: ResourceKind | None = None
) -> Assignment | None:
    """Parse one WorkOS group role-assignment dict safely into an ``Assignment``."""
    resource = item.get("resource") or {}
    type_slug = resource.get("resource_type_slug")
    external_id = resource.get("external_id")
    role_slug = (item.get("role") or {}).get("slug")
    if (
        not isinstance(type_slug, str)
        or not isinstance(external_id, str)
        or not external_id
        or not isinstance(role_slug, str)
    ):
        return None
    if kind is not None:
        if type_slug != kind.type_slug:
            return None
        resolved_kind = kind
    else:
        found_kind = KINDS.get(type_slug)
        if found_kind is None or found_kind is CONVERSATION:
            return None
        resolved_kind = found_kind
    role = resolved_kind.slug_to_key.get(role_slug)
    if role is None:
        return None
    return Assignment(resolved_kind.type_slug, external_id, role)


class ResourceAccess(Protocol):
    async def check(self, membership_id: str, resource_id: str, permission: str) -> bool: ...

    async def ensure_resource(
        self,
        organization_id: str,
        resource_id: str,
        name: str,
        parent: tuple[str, str] | None = None,
    ) -> None:
        """Create the WorkOS resource (harmless if it exists). ``parent`` is ``(type slug, external id)``; None
        means directly under the organization."""
        ...

    async def move_resource(
        self, organization_id: str, resource_id: str, parent: tuple[str, str] | None
    ) -> None:
        """Re-parent the resource: the roles of the new parent start applying and the old parent's stop."""
        ...

    async def assign(self, membership_id: str, resource_id: str, role: str) -> None:
        """Give the membership ``role`` on the resource, replacing any other role of this kind it holds directly."""
        ...

    async def unassign(self, membership_id: str, resource_id: str) -> None: ...

    async def grants(self, organization_id: str, resource_id: str) -> list[Grant]: ...

    async def shared_with(self, membership_id: str) -> list[str]:
        """The ids of the resources of this kind the membership was given a role on, directly or through a group."""
        ...

    async def readable_ids(
        self, membership_id: str, permission: str, parent: tuple[str, str]
    ) -> list[str]:
        """The ids of the resources of this kind under ``parent`` that the membership holds ``permission`` on,
        whatever the source (direct, group, inherited). One parent per call: WorkOS lists per parent."""
        ...

    async def assignments(self, membership_id: str) -> list[Assignment]:
        """Every workspace and collection role the membership holds directly (not through a group)."""
        ...

    async def group_assignments(self, group_id: str) -> list[Assignment]:
        """Every workspace and collection role the group holds."""
        ...

    async def membership_groups(self, membership_id: str) -> list[str]:
        """The ids of the groups the membership is in."""
        ...

    async def assign_group(self, group_id: str, resource_id: str, role: str) -> None: ...

    async def unassign_group(self, group_id: str, resource_id: str) -> None: ...

    async def group_role(self, group_id: str, resource_id: str) -> str | None: ...

    async def group_grants(self, group_ids: list[str], resource_id: str) -> list[GroupGrant]: ...

    async def delete_resource(self, organization_id: str, resource_id: str) -> None: ...

    async def resource_ids(self, organization_id: str) -> list[str]:
        """Every id of this kind the organization has a WorkOS resource for (for the cleanup of leftovers)."""
        ...


class WorkOSResourceAccess:
    """``ResourceAccess`` on the WorkOS ``authorization`` API (async client) for one resource kind."""

    def __init__(
        self,
        client: Any,
        kind: ResourceKind,
        *,
        timeout: float = 5.0,
        http: WorkOSHttp | None = None,
    ) -> None:
        self._auth = client.authorization
        self._kind = kind
        self._timeout = timeout
        self._http = http  # for groups and re-parenting, which the pinned SDK does not have (authz/workos_http.py)

    @property
    def kind(self) -> ResourceKind:
        return self._kind

    def _identifier(self, resource_id: str) -> dict[str, str]:
        return {"resource_external_id": resource_id, "resource_type_slug": self._kind.type_slug}

    async def _run(self, call: Awaitable[T]) -> T:
        return await asyncio.wait_for(call, self._timeout)

    async def _pages(self, fetch: Callable[[str | None], Awaitable[Any]]) -> list[Any]:
        found: list[Any] = []
        after: str | None = None
        for _ in range(MAX_PAGES):
            page = await self._run(fetch(after))
            found.extend(page.data)
            after = page.list_metadata.after
            if not after:
                break
        else:
            if after:
                logger.warning(
                    "workos pagination truncated after %d pages (%d items) for resource type %s",
                    MAX_PAGES,
                    len(found),
                    self._kind.type_slug,
                )
        return found

    async def check(self, membership_id: str, resource_id: str, permission: str) -> bool:
        try:
            answer = await self._run(
                self._auth.check(
                    membership_id,
                    permission_slug=permission,
                    resource=self._identifier(resource_id),
                )
            )
        except NotFoundException:
            return False  # no such resource: it was never shared
        return answer.authorized is True

    async def ensure_resource(
        self,
        organization_id: str,
        resource_id: str,
        name: str,
        parent: tuple[str, str] | None = None,
    ) -> None:
        extra: dict[str, Any] = {}
        if parent is not None:
            extra["parent"] = {
                "parent_resource_type_slug": parent[0],
                "parent_resource_external_id": parent[1],
            }
        with contextlib.suppress(ConflictException):  # already there: a second share, or a retry
            await self._run(
                self._auth.create_resource(
                    external_id=resource_id,
                    name=name[:80] or self._kind.default_name,
                    resource_type_slug=self._kind.type_slug,
                    organization_id=organization_id,
                    **extra,
                )
            )

    async def move_resource(
        self, organization_id: str, resource_id: str, parent: tuple[str, str] | None
    ) -> None:
        # The pinned SDK's update_resource cannot change the parent, so this is the documented REST call. The parent is
        # always named explicitly; "none" means the organization's own root resource.
        type_slug, parent_id = (
            parent if parent is not None else (ORGANIZATION_TYPE, organization_id)
        )
        await self._run(
            self._groups_http().request(
                "PATCH",
                f"/authorization/organizations/{seg(organization_id)}/resources/"
                f"{seg(self._kind.type_slug)}/{seg(resource_id)}",
                json={
                    "parent_resource_type_slug": type_slug,
                    "parent_resource_external_id": parent_id,
                },
            )
        )

    async def assign(self, membership_id: str, resource_id: str, role: str) -> None:
        spec = self._kind.role(role)
        await self._run(
            self._auth.assign_role(
                membership_id,
                role_slug=spec.slug,
                resource_identifier=self._identifier(resource_id),
            )
        )
        # The new role first, then the others go: nobody is without access half-way through a change.
        # Non-atomic in the pinned WorkOS SDK: warn if removing an old role fails so dual-role drift is visible.
        for other in self._kind.roles:
            if other.key != role:
                try:
                    await self._remove(membership_id, resource_id, other.key)
                except Exception as exc:
                    logger.warning(
                        "workos assign partial failure: left old role %s on %s/%s for %s after assigning %s (%s)",
                        other.key,
                        self._kind.type_slug,
                        resource_id,
                        membership_id,
                        role,
                        type(exc).__name__,
                    )
                    raise

    async def unassign(self, membership_id: str, resource_id: str) -> None:
        for spec in self._kind.roles:
            await self._remove(membership_id, resource_id, spec.key)

    async def _remove(self, membership_id: str, resource_id: str, role: str) -> None:
        """Take a *direct* role away. Nothing to take away is the result wanted, in two cases: the role was never
        assigned (404), or the person holds it only through a group (409 ``cannot_remove_group_sourced_role``: WorkOS
        refuses, and the way to end it is to leave the group). Any other conflict is a real error."""
        try:
            await self._run(
                self._auth.remove_role(
                    membership_id,
                    role_slug=self._kind.role(role).slug,
                    resource_identifier=self._identifier(resource_id),
                )
            )
        except NotFoundException:
            return
        except ConflictException as exc:
            if getattr(exc, "code", None) != GROUP_SOURCED_ROLE:
                raise

    async def grants(self, organization_id: str, resource_id: str) -> list[Grant]:
        async def listed(permission: str) -> list[Any]:
            try:
                return await self._pages(
                    lambda after: self._auth.list_memberships_for_resource_by_external_id(
                        organization_id,
                        self._kind.type_slug,
                        resource_id,
                        permission_slug=permission,
                        assignment="direct",
                        limit=PAGE,
                        after=after,
                    )
                )
            except NotFoundException:
                return []

        by_member: dict[str, Any] = {}
        held: dict[str, set[str]] = {}
        for spec in self._kind.roles:
            for member in await listed(spec.permission):
                by_member.setdefault(member.id, member)
                held.setdefault(member.id, set()).add(spec.permission)
        found = []
        for member_id, member in by_member.items():
            if getattr(member, "status", "active") != "active":
                continue
            role = self._kind.key_for_permissions(held[member_id])
            if role is not None:
                found.append(Grant(member.user_id, member.id, role))
        return found

    async def shared_with(self, membership_id: str) -> list[str]:
        assignments = await self._pages(
            lambda after: self._auth.list_role_assignments(
                organization_membership_id=membership_id, limit=PAGE, after=after
            )
        )
        found = [
            a.resource.external_id
            for a in assignments
            if a.resource.resource_type_slug == self._kind.type_slug
        ]
        if self._http is not None:
            found += await self._through_groups(membership_id)
        return list(
            dict.fromkeys(found)
        )  # a person with both a direct and a group role is listed once

    async def readable_ids(
        self, membership_id: str, permission: str, parent: tuple[str, str]
    ) -> list[str]:
        resources = await self._pages(
            lambda after: self._auth.list_resources_for_membership(
                membership_id,
                permission_slug=permission,
                parent_resource={
                    "parent_resource_type_slug": parent[0],
                    "parent_resource_external_id": parent[1],
                },
                limit=PAGE,
                after=after,
            )
        )
        return [r.external_id for r in resources if r.resource_type_slug == self._kind.type_slug]

    async def assignments(self, membership_id: str) -> list[Assignment]:
        found = await self._pages(
            lambda after: self._auth.list_role_assignments(
                organization_membership_id=membership_id, limit=PAGE, after=after
            )
        )
        out = []
        for a in found:
            kind = KINDS.get(a.resource.resource_type_slug)
            role_slug = getattr(a.role, "slug", None)
            role = (
                kind.slug_to_key.get(role_slug)
                if kind is not None and isinstance(role_slug, str)
                else None
            )
            if kind is not None and kind is not CONVERSATION and role:
                out.append(Assignment(kind.type_slug, a.resource.external_id, role))
        return out

    async def membership_groups(self, membership_id: str) -> list[str]:
        groups = await self._run(
            self._groups_http().pages(
                f"/user_management/organization_memberships/{seg(membership_id)}/groups"
            )
        )
        return [g["id"] for g in groups]

    async def group_assignments(self, group_id: str) -> list[Assignment]:
        items = await self._run(
            self._groups_http().pages(f"/authorization/groups/{seg(group_id)}/role_assignments")
        )
        parsed = [_parse_group_assignment(item) for item in items]
        return [a for a in parsed if a is not None]

    # ── groups ────────────────────────────────────────────────────────────

    def _groups_http(self) -> WorkOSHttp:
        if self._http is None:
            raise RuntimeError("groups are not configured")
        return self._http

    async def _gather(self, items: list[str], work: Callable[[str], Awaitable[T]]) -> list[T]:
        limit = asyncio.Semaphore(GROUP_CONCURRENCY)

        async def one(item: str) -> T:
            async with limit:
                return await work(item)

        return list(await asyncio.gather(*(one(i) for i in items)))

    async def _group_assignments(self, group_id: str) -> list[dict[str, str]]:
        """The group's role assignments on this kind of resource: ``[{"resource_id", "role"}]``."""
        http = self._groups_http()
        items = await http.pages(f"/authorization/groups/{seg(group_id)}/role_assignments")
        out = []
        for item in items:
            parsed = _parse_group_assignment(item, kind=self._kind)
            if parsed is not None:
                out.append({"resource_id": parsed.resource_id, "role": parsed.role})
        return out

    async def _through_groups(self, membership_id: str) -> list[str]:
        http = self._groups_http()
        groups = await http.pages(
            f"/user_management/organization_memberships/{seg(membership_id)}/groups"
        )
        lists = await self._gather(
            [g["id"] for g in groups], lambda gid: self._run(self._group_assignments(gid))
        )
        return [a["resource_id"] for assigned in lists for a in assigned]

    def _role_change(self, resource_id: str, role: str) -> dict[str, str]:
        return {
            "role_slug": self._kind.role(role).slug,
            "resource_external_id": resource_id,
            "resource_type_slug": self._kind.type_slug,
        }

    async def assign_group(self, group_id: str, resource_id: str, role: str) -> None:
        # One atomic call: the new role is added and the others removed together, so the group is never without access
        # half-way through a change, and never holds two.
        await self._run(
            self._groups_http().request(
                "PATCH",
                f"/authorization/groups/{seg(group_id)}/role_assignments",
                json={
                    "add": [self._role_change(resource_id, role)],
                    "remove": [
                        self._role_change(resource_id, other.key)
                        for other in self._kind.roles
                        if other.key != role
                    ],
                },
            )
        )

    async def unassign_group(self, group_id: str, resource_id: str) -> None:
        with contextlib.suppress(WorkOSNotFound):
            await self._run(
                self._groups_http().request(
                    "PATCH",
                    f"/authorization/groups/{seg(group_id)}/role_assignments",
                    json={
                        "remove": [
                            self._role_change(resource_id, spec.key) for spec in self._kind.roles
                        ]
                    },
                )
            )

    async def group_role(self, group_id: str, resource_id: str) -> str | None:
        try:
            assigned = await self._run(self._group_assignments(group_id))
        except WorkOSNotFound:
            return None
        roles = {a["role"] for a in assigned if a["resource_id"] == resource_id}
        for spec in reversed(self._kind.roles):  # the strongest one it holds
            if spec.key in roles:
                return spec.key
        return None

    async def group_grants(self, group_ids: list[str], resource_id: str) -> list[GroupGrant]:
        async def role_of(group_id: str) -> GroupGrant | None:
            role = await self.group_role(group_id, resource_id)
            return GroupGrant(group_id, role) if role else None

        found = await self._gather(group_ids, role_of)
        return [g for g in found if g is not None]

    async def delete_resource(self, organization_id: str, resource_id: str) -> None:
        with contextlib.suppress(NotFoundException):
            await self._run(
                self._auth.delete_resource_by_external_id(
                    organization_id, self._kind.type_slug, resource_id, cascade_delete=True
                )
            )

    async def resource_ids(self, organization_id: str) -> list[str]:
        resources = await self._pages(
            lambda after: self._auth.list_resources(
                organization_id=organization_id,
                resource_type_slug=self._kind.type_slug,
                limit=PAGE,
                after=after,
            )
        )
        return [r.external_id for r in resources]
