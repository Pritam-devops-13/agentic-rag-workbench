"""Organization names, domains, and creation through WorkOS for the platform supervisor's screens.

An organization is only ever known by its id inside the app. The supervisor needs a name (and, on the organization
screens, its verified/pending domains and creation time) to recognize it. Results are cached for ten minutes (they
rarely change and this is a display aid); an organization WorkOS does not answer for is simply absent. Members are never
read here.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

logger = logging.getLogger(__name__)

CACHE_SECONDS = 600.0
PAGE = 100
MAX_PAGES = 20  # 2 000 organizations


@dataclass(frozen=True)
class OrgDetails:
    """What the supervisor's list shows beside a name: the domains (each verified, pending or failed) and when it was made."""

    name: str
    domains: tuple[tuple[str, str], ...] = ()
    created_at: str | None = None


def _domain_state(state: Any) -> str:
    # legacy_verified was verified before WorkOS had states; anything unknown is not trusted.
    return {"verified": "verified", "legacy_verified": "verified", "failed": "failed"}.get(
        str(state), "pending"
    )


class OrgNames(Protocol):
    async def create(self, name: str, domains: Sequence[str] = ()) -> tuple[str, str]: ...

    async def listing(self) -> dict[str, str]: ...

    async def details(self) -> dict[str, OrgDetails]: ...

    async def names(self, organization_ids: Sequence[str]) -> dict[str, str]: ...


class WorkOSOrgNames:
    def __init__(self, client: Any, *, timeout: float = 5.0, ttl: float = CACHE_SECONDS) -> None:
        self._client = client  # its ``organizations`` are only touched when a name is asked for
        self._timeout = timeout
        self._ttl = ttl
        self._cache: dict[str, tuple[float, str]] = {}
        self._all: tuple[float, dict[str, str]] | None = None
        self._details: dict[str, OrgDetails] = {}

    async def _name(self, organization_id: str) -> tuple[str, str | None]:
        try:
            found = await asyncio.wait_for(
                self._client.organizations.get_organization(organization_id), self._timeout
            )
        except Exception as exc:
            logger.warning("organization name unavailable: %s", type(exc).__name__)
            return organization_id, None
        return organization_id, getattr(found, "name", None) or None

    async def create(self, name: str, domains: Sequence[str] = ()) -> tuple[str, str]:
        """Create an organization in WorkOS and return ``(id, name)``. The cached listing is dropped so it shows at once.

        Each domain is added as *pending*: it grants nothing (nobody is matched to the organization by it) until someone
        verifies it in the WorkOS portal. People are invited or added later.
        """
        data = [{"domain": domain, "state": "pending"} for domain in domains] or None
        created = await asyncio.wait_for(
            self._client.organizations.create_organization(name=name, domain_data=data),
            self._timeout,
        )
        shown = getattr(created, "name", None) or name
        self._all = None
        self._details = {}
        self._cache[created.id] = (time.monotonic(), shown)
        return created.id, shown

    async def listing(self) -> dict[str, str]:
        """Every organization WorkOS has, as id -> name (a few hundred at most; cached with the names). The supervisor's
        screen needs it for a new customer, who has used nothing yet and so is in no usage list."""
        now = time.monotonic()
        if self._all is not None and now - self._all[0] < self._ttl:
            return dict(self._all[1])
        found: dict[str, str] = {}
        details: dict[str, OrgDetails] = {}
        after: str | None = None
        for _ in range(MAX_PAGES):
            page = await asyncio.wait_for(
                self._client.organizations.list_organizations(limit=PAGE, after=after),
                self._timeout,
            )
            for organization in page.data:
                found[organization.id] = getattr(organization, "name", None) or organization.id
                details[organization.id] = OrgDetails(
                    name=found[organization.id],
                    domains=tuple(
                        (d.domain, _domain_state(getattr(d, "state", None)))
                        for d in (getattr(organization, "domains", None) or ())
                        if getattr(d, "domain", None)
                    ),
                    created_at=getattr(organization, "created_at", None),
                )
            after = page.list_metadata.after
            if not after:
                break
        self._all = (now, found)
        self._details = details
        for organization_id, name in found.items():
            self._cache[organization_id] = (now, name)
        return dict(found)

    async def details(self) -> dict[str, OrgDetails]:
        """Every organization's name, domains and creation time (from the same cached listing as ``listing``)."""
        await self.listing()
        return dict(self._details)

    async def names(self, organization_ids: Sequence[str]) -> dict[str, str]:
        """The name of each organization WorkOS knows; the others are left out."""
        now = time.monotonic()
        found: dict[str, str] = {}
        missing: list[str] = []
        for organization_id in dict.fromkeys(organization_ids):
            cached = self._cache.get(organization_id)
            if cached and now - cached[0] < self._ttl:
                found[organization_id] = cached[1]
            else:
                missing.append(organization_id)
        for organization_id, name in await asyncio.gather(*(self._name(i) for i in missing)):
            if name:
                self._cache[organization_id] = (now, name)
                found[organization_id] = name
        return found
