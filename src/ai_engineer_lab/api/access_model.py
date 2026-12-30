"""The access model the "People & access" canvas draws: the roles WorkOS knows and what each one may do.

WorkOS resource types (organization, conversation) exist only in its dashboard; the API cannot list them, so their
skeleton is a constant here. Roles and their permissions come from WorkOS (environment roles), so a permission added
in the dashboard shows up without a deploy. Read only: nothing here changes anything.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

# The tree the dashboard shows: a resource type and the type it lives under (None = the top).
RESOURCE_TYPES: tuple[tuple[str, str | None], ...] = (
    ("organization", None),
    ("conversation", "organization"),
)


@dataclass(frozen=True)
class RoleInfo:
    slug: str
    name: str
    resource_type: str
    permissions: tuple[str, ...]


class AccessModel(Protocol):
    async def roles(self) -> list[RoleInfo]: ...


class WorkOSAccessModel:
    def __init__(self, client: Any, *, timeout: float = 5.0) -> None:
        self._client = client
        self._timeout = timeout

    async def roles(self) -> list[RoleInfo]:
        listed = await asyncio.wait_for(
            self._client.authorization.list_environment_roles(), self._timeout
        )
        return sorted(
            (
                RoleInfo(
                    slug=r.slug,
                    name=r.name,
                    resource_type=r.resource_type_slug,
                    permissions=tuple(sorted(r.permissions)),
                )
                for r in listed.data
            ),
            key=lambda r: (r.resource_type != "organization", r.resource_type, r.slug),
        )
