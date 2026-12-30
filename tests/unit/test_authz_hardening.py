"""Unit tests for authz Phase 1 & 2 hardening and extractions."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from ai_engineer_lab.authz import (
    ROLE_PERMISSIONS,
    Action,
    AuthenticatedUser,
    AuthzContext,
    Decision,
    DenyReason,
    Resource,
    ResourceType,
    filter_authorized,
    set_backend,
)
from ai_engineer_lab.authz.backend import RoleBackend
from ai_engineer_lab.authz.resource_access import (
    CHILD_PERMISSIONS,
    CONVERSATION,
    INHERITED_ROLE,
    KINDS,
    MAX_PAGES,
    ORG_ROLE_PERMISSIONS,
    PROJECT,
    WorkOSResourceAccess,
    _parse_group_assignment,
)
from ai_engineer_lab.authz.resource_backend import ResourceBackend
from ai_engineer_lab.authz.workos_http import WorkOSHttp, WorkOSHttpError

pytestmark = pytest.mark.unit


def test_resource_kind_permission_maps_are_frozen() -> None:
    with pytest.raises(TypeError):
        KINDS["extra"] = PROJECT  # type: ignore[index]
    with pytest.raises(TypeError):
        CHILD_PERMISSIONS["extra"] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        CHILD_PERMISSIONS["project"]["guest"] = frozenset()  # type: ignore[index]
    with pytest.raises(TypeError):
        INHERITED_ROLE["guest"] = "reader"  # type: ignore[index]
    with pytest.raises(TypeError):
        ORG_ROLE_PERMISSIONS["guest"] = frozenset()  # type: ignore[index]


def test_resource_rejects_non_string_id_and_tenant() -> None:
    with pytest.raises(ValueError, match="non-empty strings"):
        Resource(ResourceType.COLLECTION, 123, "org_1")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-empty strings"):
        Resource(ResourceType.COLLECTION, "col_1", None)  # type: ignore[arg-type]


def test_parse_group_assignment_handles_missing_and_non_string_fields() -> None:
    assert _parse_group_assignment({}) is None
    assert _parse_group_assignment({"resource": {"resource_type_slug": 42, "external_id": "x"}}) is None
    assert _parse_group_assignment(
        {"resource": {"resource_type_slug": "project", "external_id": ""}, "role": {"slug": "project-member"}}
    ) is None
    assert _parse_group_assignment(
        {"resource": {"resource_type_slug": "conversation", "external_id": "c1"}, "role": {"slug": "conversation-viewer"}}
    ) is None
    parsed = _parse_group_assignment(
        {"resource": {"resource_type_slug": "project", "external_id": "p1"}, "role": {"slug": "project-owner"}}
    )
    assert parsed is not None and (parsed.resource_type, parsed.resource_id, parsed.role) == (
        "project",
        "p1",
        "owner",
    )
    conv = _parse_group_assignment(
        {"resource": {"resource_type_slug": "conversation", "external_id": "c1"}, "role": {"slug": "conversation-viewer"}},
        kind=CONVERSATION,
    )
    assert conv is not None and (conv.resource_type, conv.resource_id, conv.role) == (
        "conversation",
        "c1",
        "viewer",
    )


@pytest.mark.asyncio
async def test_workos_http_wraps_non_json_2xx_as_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>proxy error</html>")

    http = WorkOSHttp("sk_test", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(WorkOSHttpError) as exc:
            await http.request("GET", "/test")
        assert exc.value.status == 200
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_workos_http_pages_logs_warning_when_truncated(caplog: pytest.LogCaptureFixture) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"data": [{"id": str(calls)}], "list_metadata": {"after": f"cursor_{calls}"}},
        )

    http = WorkOSHttp("sk_test", transport=httpx.MockTransport(handler))
    try:
        with caplog.at_level(logging.WARNING, logger="ai_engineer_lab.authz"):
            rows = await http.pages("/items")
        assert len(rows) == MAX_PAGES
        assert "pagination truncated" in caplog.text
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_resource_access_pages_logs_warning_when_truncated(caplog: pytest.LogCaptureFixture) -> None:
    client = SimpleNamespace(authorization=SimpleNamespace())
    access = WorkOSResourceAccess(client, PROJECT)
    page = SimpleNamespace(data=[1], list_metadata=SimpleNamespace(after="still-more"))
    with caplog.at_level(logging.WARNING, logger="ai_engineer_lab.authz"):
        rows = await access._pages(AsyncMock(return_value=page))
    assert len(rows) == MAX_PAGES
    assert "pagination truncated" in caplog.text


@pytest.mark.asyncio
async def test_resource_access_assign_logs_warning_on_partial_remove_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    auth = SimpleNamespace(
        assign_role=AsyncMock(),
        remove_role=AsyncMock(side_effect=RuntimeError("workos timeout")),
    )
    access = WorkOSResourceAccess(SimpleNamespace(authorization=auth), PROJECT)
    with caplog.at_level(logging.WARNING, logger="ai_engineer_lab.authz"), pytest.raises(RuntimeError):
        await access.assign("om_1", "p1", "member")
    assert "assign partial failure" in caplog.text


@pytest.mark.asyncio
async def test_resource_backend_open_collection_requires_document_read(monkeypatch: pytest.MonkeyPatch) -> None:
    import ai_engineer_lab.authz.resource_backend as rb

    monkeypatch.setattr(rb, "ROLE_PERMISSIONS", {**ROLE_PERMISSIONS, "narrow": {}})
    backend = ResourceBackend({})
    user = AuthenticatedUser("u1", "org_1", "narrow")
    res = Resource(ResourceType.COLLECTION, "col_1", "org_1", shared=True, collection_open=True)
    decision = await backend.check(user, Action.COLLECTION_READ, res, AuthzContext())
    assert decision == Decision(False, DenyReason.ROLE_NOT_PERMITTED)

    member = AuthenticatedUser("u2", "org_1", "member")
    assert (await backend.check(member, Action.COLLECTION_READ, res, AuthzContext())).allowed is True


@pytest.mark.asyncio
async def test_filter_authorized_deduplicates_and_filters_foreign_items() -> None:
    r1 = Resource(ResourceType.DOCUMENT, "d1", "org_1")
    r2 = Resource(ResourceType.DOCUMENT, "d2", "org_1")
    stranger = Resource(ResourceType.DOCUMENT, "d3", "org_1")

    class DuplicatingBackend:
        async def check(self, user, action, resource, context):
            return Decision(True)

        async def grant(self, resource, subject_id, relation):
            return None

        async def revoke(self, resource, subject_id):
            return None

        async def filter_authorized(self, user, action, resources, context):
            return [r1, stranger, r1, r2]

    set_backend(DuplicatingBackend())
    try:
        user = AuthenticatedUser("u1", "org_1", "admin")
        found = await filter_authorized(user, Action.DOCUMENT_DELETE, [r1, r2])
        assert found == [r1, r2]
    finally:
        set_backend(RoleBackend())
