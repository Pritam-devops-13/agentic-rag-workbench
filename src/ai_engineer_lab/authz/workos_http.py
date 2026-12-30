"""A small HTTP client for the WorkOS endpoints the installed SDK (5.46) does not have: groups and group role assignments.

The pinned ``workos`` package predates AuthKit Groups (they arrive in SDK 8); moving a major version would rewrite every
WorkOS call in the app, so these few endpoints go through this client instead. Everything that uses it sits behind a
small interface (``OrgGroups``, ``ConversationAccess``), so replacing it with the SDK later changes one module.

* The API key is sent as a bearer token and never logged or put in an error.
* A failure raises ``WorkOSHttpError`` carrying only the status code, never WorkOS's body.
* Every id that becomes part of a path is percent-encoded here, so an id from a request cannot add path segments.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger("ai_engineer_lab.authz")

BASE_URL = "https://api.workos.com"
PAGE = 100
MAX_PAGES = 20  # 2 000 entries, and a runaway cursor cannot loop for ever


class WorkOSHttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"WorkOS answered {status}")
        self.status = status


class WorkOSNotFound(WorkOSHttpError):
    pass


class WorkOSConflict(WorkOSHttpError):
    pass


def seg(value: str) -> str:
    """One path segment, with everything that could end it or start another encoded."""
    return quote(value, safe="")


class WorkOSHttp:
    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 5.0,
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        response = await self._client.request(method, path, json=json, params=params)
        if response.status_code == 404:
            raise WorkOSNotFound(404)
        if response.status_code == 409:
            raise WorkOSConflict(409)
        if response.status_code >= 400:
            raise WorkOSHttpError(response.status_code)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise WorkOSHttpError(response.status_code) from None

    async def pages(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Every item of a cursor-paginated list, following ``list_metadata.after``."""
        found: list[dict[str, Any]] = []
        after: str | None = None
        for _ in range(MAX_PAGES):
            query: dict[str, Any] = {**(params or {}), "limit": PAGE}
            if after:
                query["after"] = after
            page = await self.request("GET", path, params=query)
            found.extend(page.get("data", []))
            after = (page.get("list_metadata") or {}).get("after")
            if not after:
                break
        else:
            if after:
                logger.warning(
                    "workos pagination truncated after %d pages (%d items) on %s",
                    MAX_PAGES,
                    len(found),
                    path,
                )
        return found

    async def close(self) -> None:
        await self._client.aclose()
