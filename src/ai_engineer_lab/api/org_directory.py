"""The people of one organization, read from WorkOS (``GET /org/members`` and the share picker).

The organization is always the caller's own, taken from the verified token by the caller of this module; nothing here
accepts an organization from a request. Only active memberships are listed. The list is cached for a minute per
organization (it is for pickers); the lookup used when sharing (``membership_id_for``) is never cached.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Protocol

PAGE = 100
MAX_PAGES = 20  # 2 000 people
CACHE_SECONDS = 60.0


@dataclass(frozen=True)
class Member:
    user_id: str
    membership_id: str
    name: str
    email: str
    role: str


@dataclass(frozen=True)
class Account:
    """A person who already has a WorkOS account (in any organization)."""

    user_id: str
    name: str
    email: str


class OrgDirectory(Protocol):
    async def find_account(self, email: str) -> Account | None:
        """The person with this address, or None when they have no account. Raises when WorkOS cannot say."""
        ...

    async def add(self, organization_id: str, user_id: str, role_slug: str) -> bool:
        """Make the person a member with ``role_slug``. False when they already are (active or not): nothing is changed."""
        ...

    async def members(self, organization_id: str, *, refresh: bool = False) -> list[Member]:
        """The active members; ``refresh`` skips the cache (a decision about a person must not use stale data)."""
        ...

    async def membership_id_for(self, organization_id: str, user_id: str) -> str | None:
        """The active membership of ``user_id`` in the organization, or None (not a member, or not active)."""
        ...

    async def set_role(self, organization_id: str, user_id: str, role_slug: str) -> bool:
        """Give the member ``role_slug``. False when they are not an active member of this organization."""
        ...

    async def remove(self, organization_id: str, user_id: str) -> bool:
        """Remove the member from the organization. False when they are not an active member of it."""
        ...


class WorkOSOrgDirectory:
    def __init__(self, client: Any, *, timeout: float = 5.0, ttl: float = CACHE_SECONDS) -> None:
        self._users = client.user_management
        self._timeout = timeout
        self._ttl = ttl
        self._cache: dict[str, tuple[float, list[Member]]] = {}

    async def _pages(self, fetch: Any) -> list[Any]:
        found: list[Any] = []
        after: str | None = None
        for _ in range(MAX_PAGES):
            page = await asyncio.wait_for(fetch(after), self._timeout)
            found.extend(page.data)
            after = page.list_metadata.after
            if not after:
                break
        return found

    async def members(self, organization_id: str, *, refresh: bool = False) -> list[Member]:
        cached = self._cache.get(organization_id)
        if not refresh and cached and time.monotonic() - cached[0] < self._ttl:
            return cached[1]
        memberships, users = await asyncio.gather(
            self._pages(
                lambda after: self._users.list_organization_memberships(
                    organization_id=organization_id, statuses=["active"], limit=PAGE, after=after
                )
            ),
            self._pages(
                lambda after: self._users.list_users(
                    organization_id=organization_id, limit=PAGE, after=after
                )
            ),
        )
        by_id = {u.id: u for u in users}
        people: list[Member] = []
        for membership in memberships:
            user = by_id.get(membership.user_id)
            if user is None or not user.email:
                continue
            role = membership.role
            slug = role.get("slug") if isinstance(role, dict) else getattr(role, "slug", None)
            name = " ".join(part for part in (user.first_name, user.last_name) if part)
            people.append(
                Member(user.id, membership.id, name or user.email, user.email, slug or "")
            )
        people.sort(key=lambda m: (m.name.casefold(), m.email))
        self._cache[organization_id] = (time.monotonic(), people)
        return people

    async def find_account(self, email: str) -> Account | None:
        page = await asyncio.wait_for(self._users.list_users(email=email, limit=1), self._timeout)
        for user in page.data:
            if (getattr(user, "email", "") or "").lower() == email.lower():
                name = " ".join(p for p in (user.first_name, user.last_name) if p)
                return Account(user.id, name or user.email, user.email)
        return None

    async def add(self, organization_id: str, user_id: str, role_slug: str) -> bool:
        existing = await asyncio.wait_for(
            self._users.list_organization_memberships(
                user_id=user_id, organization_id=organization_id, limit=1
            ),
            self._timeout,
        )
        if any(m.organization_id == organization_id for m in existing.data):
            return False
        try:
            await asyncio.wait_for(
                self._users.create_organization_membership(
                    user_id=user_id, organization_id=organization_id, role_slug=role_slug
                ),
                self._timeout,
            )
        finally:
            self._cache.pop(organization_id, None)
        return True

    async def membership_id_for(self, organization_id: str, user_id: str) -> str | None:
        page = await asyncio.wait_for(
            self._users.list_organization_memberships(
                user_id=user_id, organization_id=organization_id, statuses=["active"], limit=2
            ),
            self._timeout,
        )
        found = [
            m for m in page.data if m.organization_id == organization_id and m.user_id == user_id
        ]
        return found[0].id if len(found) == 1 else None

    async def set_role(self, organization_id: str, user_id: str, role_slug: str) -> bool:
        membership_id = await self.membership_id_for(organization_id, user_id)
        if membership_id is None:
            return False
        try:
            await asyncio.wait_for(
                self._users.update_organization_membership(
                    organization_membership_id=membership_id, role_slug=role_slug
                ),
                self._timeout,
            )
        finally:
            self._cache.pop(
                organization_id, None
            )  # also after a timeout: WorkOS may have applied it
        return True

    async def remove(self, organization_id: str, user_id: str) -> bool:
        membership_id = await self.membership_id_for(organization_id, user_id)
        if membership_id is None:
            return False
        try:
            await asyncio.wait_for(
                self._users.delete_organization_membership(membership_id), self._timeout
            )
        finally:
            self._cache.pop(organization_id, None)
        return True
