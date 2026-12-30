"""Regression tests for P0/P1 fixes across src/ai_engineer_lab/api/."""

from __future__ import annotations

import asyncio
import inspect
from contextlib import contextmanager
from types import SimpleNamespace
from typing import get_type_hints
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from ai_engineer_lab.api import (
    access_matrix,
    access_request_routes,
    agent_routes,
    document_routes,
    eval_dataset_routes,
    guardrails,
    main,
    middleware,
    rate_limit,
    routes,
    slo,
    validators,
)
from ai_engineer_lab.api.limits_enforcement import model_settings_dependency
from ai_engineer_lab.api.org_names import WorkOSOrgNames
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.clients.provider_limits import (
    PROVIDER_ERRORS,
    ProviderHTTPError,
    ProviderUnreachable,
)
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit


def test_redact_input_fails_closed_when_setting_missing() -> None:
    partial = SimpleNamespace(guardrails_mode="enforce")
    redacted, count = guardrails.redact_input("email me at alice@example.com", partial)  # type: ignore[arg-type]
    assert count >= 1 and "alice@example.com" not in redacted


def test_provider_errors_are_all_registered_in_fastapi_handlers() -> None:
    assert ProviderHTTPError in PROVIDER_ERRORS
    assert ProviderUnreachable in PROVIDER_ERRORS
    for exc_type in PROVIDER_ERRORS:
        assert exc_type in main.app.exception_handlers


def test_redis_token_budget_tracker_respects_explicit_zero_daily_limit(monkeypatch) -> None:
    fake_client = MagicMock()
    fake_health = SimpleNamespace(check=lambda: None, answered_within=lambda _s: True)
    monkeypatch.setattr(rate_limit, "_endpoint", lambda _url, _timeout: (fake_client, fake_health))
    monkeypatch.setattr(
        rate_limit,
        "get_settings",
        lambda: Settings(_env_file=None, daily_token_budget=100_000),
    )
    with rate_limit.redis_token_budget_tracker(daily_limit=0) as tracker:
        assert tracker._daily_limit == 0


def test_middleware_admit_releases_user_lease_when_org_denial_raises(monkeypatch) -> None:
    released: list[tuple[str, str, str | None]] = []

    class FakeTracker:
        def admit(self, user_id, token):
            return SimpleNamespace(allowed=True)

        def release(self, user_id, token, tenant_id=None):
            released.append((user_id, token, tenant_id))

    @contextmanager
    def fake_tracker():
        yield FakeTracker()

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", fake_tracker)
    monkeypatch.setattr(
        middleware,
        "_organization_denial",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("redis blip")),
    )

    with pytest.raises(RuntimeError, match="redis blip"):
        middleware._admit("u1", "org_a", "tok1")
    assert released == [("u1", "tok1", "org_a")]


@pytest.mark.parametrize(
    "fn",
    [
        routes.eval_judge,
        routes.eval_judge_stream,
        routes.eval_datasets_trace_sync,
        routes.hitl_resume,
        routes.hitl_rewind,
        eval_dataset_routes.upsert_eval_policy,
    ],
)
def test_model_calling_and_policy_routes_use_model_settings_dependency(fn) -> None:
    sig = inspect.signature(fn)
    param = sig.parameters["settings"]
    default_dep = getattr(param.default, "dependency", None)
    if default_dep is None:
        hint = get_type_hints(fn, include_extras=True)["settings"]
        meta = getattr(hint, "__metadata__", ())
        default_dep = next((getattr(m, "dependency", None) for m in meta), None)
    assert default_dep is model_settings_dependency


def test_slo_uses_verified_user_tenant_id(monkeypatch) -> None:
    seen: list[tuple[str | None, int]] = []
    monkeypatch.setattr(
        slo,
        "get_recent_latencies",
        lambda _exp, *, max_results, tenant_id: seen.append((tenant_id, max_results)) or [],
    )
    user = AuthenticatedUser(user_id="u1", tenant_id="org_verified", role="admin")
    slo.get_slo(user=user, max_results=50)
    assert seen == [("org_verified", 50)]


def test_sanitize_upload_filename_strips_windows_and_posix_paths() -> None:
    assert validators.sanitize_upload_filename(r"C:\evil\path\report.pdf") == "report.pdf"
    assert validators.sanitize_upload_filename("/etc/passwd") == "passwd"
    assert validators.sanitize_upload_filename("") == ""


def test_claimable_rejects_delete_agent_for_wrong_workspace(monkeypatch) -> None:
    req = SimpleNamespace(
        kind="delete_agent",
        status="approved",
        fulfilled_at=None,
        agent_name="billing",
        project_id="proj-a",
    )

    @contextmanager
    def fake_store(_tenant, _settings):
        yield SimpleNamespace(get=lambda _rid: req)

    monkeypatch.setattr(agent_routes, "postgres_access_requests", fake_store)
    user = AuthenticatedUser(user_id="u1", tenant_id="org_a", role="admin")

    with pytest.raises(HTTPException) as exc:
        agent_routes._claimable(
            user,
            Settings(_env_file=None),
            "req_0123456789abcdef",
            "delete_agent",
            project_id="proj-b",
            agent_name="billing",
        )
    assert exc.value.status_code == 422


def test_org_names_returns_copy_and_clears_details_on_create() -> None:
    org = SimpleNamespace(id="org_1", name="Acme", domains=[], created_at="2026-01-01")
    page = SimpleNamespace(data=[org], list_metadata=SimpleNamespace(after=None))
    created = SimpleNamespace(id="org_2", name="Beta")

    class OrgsAPI:
        async def list_organizations(self, limit, after):
            return page

        async def create_organization(self, name, domain_data):
            return created

    names = WorkOSOrgNames(SimpleNamespace(organizations=OrgsAPI()))
    first = asyncio.run(names.listing())
    first["org_1"] = "POISONED"
    assert asyncio.run(names.listing())["org_1"] == "Acme"
    assert "org_1" in names._details
    asyncio.run(names.create("Beta"))
    assert names._details == {}


def test_access_matrix_skips_non_project_collection_grants(monkeypatch) -> None:
    person = SimpleNamespace(
        user_id="u1", membership_id="m1", name="Alice", email="a@example.com", role="member"
    )
    assignments = [
        SimpleNamespace(resource_type="project", resource_id="p1", role="member"),
        SimpleNamespace(resource_type="agent", resource_id="billing", role="run"),
    ]

    class FakeDirectory:
        async def members(self, _tenant):
            return [person]

    class FakeGroups:
        async def groups(self, _tenant):
            return []

    class FakeAccess:
        async def assignments(self, _mid):
            return assignments

        async def group_assignments(self, _gid):
            return []

    store = SimpleNamespace(list_projects=lambda: [], list_collections=lambda: [])
    user = AuthenticatedUser(user_id="admin", tenant_id="org_a", role="admin")
    result = access_matrix.access_matrix(
        user=user, directory=FakeDirectory(), groups=FakeGroups(), access=FakeAccess(), store=store
    )
    assert [(g.resource.kind, g.resource.id) for g in result.grants] == [("project", "p1")]


def test_access_matrix_subject_raises_503_on_directory_outage() -> None:
    class DownDirectory:
        async def members(self, _tenant):
            raise RuntimeError("workos down")

    class FakeGroups:
        async def groups(self, _tenant):
            return []

    user = AuthenticatedUser(user_id="admin", tenant_id="org_a", role="admin")
    with pytest.raises(HTTPException) as exc:
        access_matrix.subject_access(
            kind="person",
            id="u1",
            user=user,
            directory=DownDirectory(),
            groups=FakeGroups(),
            access=SimpleNamespace(),
            store=SimpleNamespace(),
        )
    assert exc.value.status_code == 503


def test_apply_pending_grants_keeps_existing_owner_and_isolates_failures(monkeypatch) -> None:
    assigned: list[tuple[str, str, str]] = []
    marked: list[str] = []
    rows = [
        SimpleNamespace(id="r1", project_id="proj-bad"),
        SimpleNamespace(id="r2", project_id="proj-owner"),
        SimpleNamespace(id="r3", project_id="proj-new"),
    ]

    @contextmanager
    def fake_store(_tenant, _settings):
        yield SimpleNamespace(
            unapplied_for=lambda _email: rows,
            mark_applied=lambda rid: marked.append(rid),
        )

    class FakeAccess:
        async def grants(self, _tenant, project_id):
            if project_id == "proj-bad":
                raise RuntimeError("deleted workspace")
            if project_id == "proj-owner":
                return [SimpleNamespace(membership_id="m1", role="owner")]
            return []

        async def assign(self, membership_id, project_id, role):
            assigned.append((membership_id, project_id, role))

    monkeypatch.setattr(access_request_routes, "postgres_access_requests", fake_store)
    monkeypatch.setattr(access_request_routes, "get_settings", lambda: Settings(_env_file=None))
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(project_access=FakeAccess())))
    record = {"email": "alice@example.com", "membership_id": "m1", "tenant_id": "org_a"}

    asyncio.run(access_request_routes.apply_pending_grants(req, record))  # type: ignore[arg-type]

    assert assigned == [("m1", "proj-new", access_request_routes.MEMBER_ROLE)]
    assert marked == ["r2", "r3"]


def test_check_may_replace_conceals_unreadable_doc_as_404(monkeypatch) -> None:
    existing = SimpleNamespace(document_id="doc-1", collection_id="col-secret")
    store = SimpleNamespace(find_by_filename=lambda _name: existing)
    monkeypatch.setattr(document_routes, "document_as_resource", lambda *_a: object())
    monkeypatch.setattr(document_routes, "can_sync", lambda *_a: False)
    user = AuthenticatedUser(user_id="u1", tenant_id="org_a", role="member")

    with pytest.raises(HTTPException) as exc:
        document_routes._check_may_replace(store, user, "org_a", "secret.pdf")  # type: ignore[arg-type]
    assert exc.value.status_code == 404
