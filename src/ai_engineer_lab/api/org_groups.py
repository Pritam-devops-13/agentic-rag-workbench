"""The groups of one organization, kept in WorkOS (AuthKit Groups; docs/access_admin.md).

A group is a named set of organization memberships. Roles given to a group apply to every member automatically, so
this module only manages the groups and who is in them; what a group may *do* is a role assignment, which
``ConversationAccess`` makes for conversations. Nothing here is cached: an administrator's decision uses fresh data.

The organization is always the caller's own (the verified token's); every call is scoped to it by path, so another
organization's group id is a "not found".
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

from ai_engineer_lab.authz.workos_http import WorkOSHttp, WorkOSNotFound, seg


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class GroupMember:
    user_id: str
    membership_id: str


class OrgGroups(Protocol):
    async def groups(self, organization_id: str) -> list[Group]: ...

    async def create(self, organization_id: str, name: str, description: str) -> Group: ...

    async def update(
        self, organization_id: str, group_id: str, name: str | None, description: str | None
    ) -> Group | None:
        """The changed group, or None when the organization has no such group."""
        ...

    async def delete(self, organization_id: str, group_id: str) -> bool:
        """False when the organization has no such group. Its role assignments go with it."""
        ...

    async def members(self, organization_id: str, group_id: str) -> list[GroupMember] | None:
        """Who is in the group (active memberships), or None when the organization has no such group."""
        ...

    async def add_member(self, organization_id: str, group_id: str, membership_id: str) -> bool:
        """Adding someone already in the group is fine. False when the organization has no such group."""
        ...

    async def remove_member(
        self, organization_id: str, group_id: str, membership_id: str
    ) -> bool: ...


def _group(item: dict[str, Any]) -> Group:
    return Group(
        id=item["id"], name=item.get("name") or "", description=item.get("description") or ""
    )


def _base(organization_id: str) -> str:
    return f"/organizations/{seg(organization_id)}/groups"


class WorkOSOrgGroups:
    def __init__(self, http: WorkOSHttp, *, timeout: float = 5.0) -> None:
        self._http = http
        self._timeout = timeout

    async def _run(self, call: Any) -> Any:
        return await asyncio.wait_for(
            call, self._timeout * 4
        )  # pages: several calls, each already bounded

    async def groups(self, organization_id: str) -> list[Group]:
        items = await self._run(self._http.pages(_base(organization_id)))
        return sorted((_group(i) for i in items), key=lambda g: (g.name.casefold(), g.id))

    async def create(self, organization_id: str, name: str, description: str) -> Group:
        body: dict[str, Any] = {"name": name}
        if description:
            body["description"] = description
        return _group(
            await self._run(self._http.request("POST", _base(organization_id), json=body))
        )

    async def update(
        self, organization_id: str, group_id: str, name: str | None, description: str | None
    ) -> Group | None:
        body = {k: v for k, v in (("name", name), ("description", description)) if v is not None}
        try:
            item = await self._run(
                self._http.request("PATCH", f"{_base(organization_id)}/{seg(group_id)}", json=body)
            )
        except WorkOSNotFound:
            return None
        return _group(item)

    async def delete(self, organization_id: str, group_id: str) -> bool:
        try:
            await self._run(
                self._http.request("DELETE", f"{_base(organization_id)}/{seg(group_id)}")
            )
        except WorkOSNotFound:
            return False
        return True

    async def members(self, organization_id: str, group_id: str) -> list[GroupMember] | None:
        try:
            items = await self._run(
                self._http.pages(
                    f"{_base(organization_id)}/{seg(group_id)}/organization-memberships"
                )
            )
        except WorkOSNotFound:
            return None
        return [
            GroupMember(user_id=i["user_id"], membership_id=i["id"])
            for i in items
            if i.get("status", "active") == "active"
        ]

    async def add_member(self, organization_id: str, group_id: str, membership_id: str) -> bool:
        try:
            await self._run(
                self._http.request(
                    "POST",
                    f"{_base(organization_id)}/{seg(group_id)}/organization-memberships",
                    json={"organization_membership_id": membership_id},
                )
            )
        except WorkOSNotFound:
            return False
        return True

    async def remove_member(self, organization_id: str, group_id: str, membership_id: str) -> bool:
        try:
            await self._run(
                self._http.request(
                    "DELETE",
                    f"{_base(organization_id)}/{seg(group_id)}/organization-memberships/{seg(membership_id)}",
                )
            )
        except WorkOSNotFound:
            return False
        return True
