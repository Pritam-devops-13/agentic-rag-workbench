"""WorkOS feature flags: read from the token, enforced on the document routes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from ai_engineer_lab.api import feature_flags
from ai_engineer_lab.api.feature_flags import DOCUMENTS, flags_from_claims, require_feature
from ai_engineer_lab.api.main import app

pytestmark = pytest.mark.unit


def request_with(record) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(auth_user=record))


@pytest.fixture
def settings(monkeypatch):
    values = SimpleNamespace(auth_enabled=True)
    import ai_engineer_lab.core.feature_claims as feature_claims

    monkeypatch.setattr(feature_claims, "get_settings", lambda: values)
    return values


def test_flags_are_read_from_the_claim_sorted_and_deduplicated() -> None:
    assert flags_from_claims({"feature_flags": ["observability", "documents", "documents"]}) == [
        "documents",
        "observability",
    ]


@pytest.mark.parametrize("claims", [{}, {"feature_flags": None}, {"feature_flags": "documents"}])
def test_a_missing_or_malformed_claim_means_no_flags(claims) -> None:
    assert flags_from_claims(claims) == []


def test_non_string_entries_are_dropped() -> None:
    assert flags_from_claims({"feature_flags": ["documents", 3, None, ""]}) == ["documents"]


ALLOWED = ["documents:view", "observability:view"]


def test_a_feature_needs_its_view_permission_and_no_hide_flag(settings) -> None:
    both = {"feature_flags": [], "permissions": ALLOWED}
    # Observability is never an organization feature, whatever WorkOS put on the role: it belongs to the platform supervisor.
    assert feature_flags.features_for(both) == {"documents": True, "observability": False}
    require_feature(DOCUMENTS)(request_with(both))


def test_the_hide_flag_beats_the_permission_for_that_feature_only(settings) -> None:
    record = {"feature_flags": ["hide-documents"], "permissions": ALLOWED}
    assert feature_flags.features_for(record) == {"documents": False, "observability": False}
    with pytest.raises(HTTPException) as denied:
        require_feature(DOCUMENTS)(request_with(record))
    assert denied.value.status_code == 403


@pytest.mark.parametrize(
    "record",
    [
        {"feature_flags": [], "permissions": []},
        {"feature_flags": [], "permissions": ["observability:view"]},
        {"feature_flags": []},
        {},
        None,
    ],
)
def test_a_role_without_the_view_permission_never_sees_the_feature(settings, record) -> None:
    assert feature_flags.features_for(record)["documents"] is False
    with pytest.raises(HTTPException) as denied:
        require_feature(DOCUMENTS)(request_with(record))
    assert denied.value.status_code == 403


def test_permissions_are_read_from_the_claim() -> None:
    claims = {"permissions": ["b:view", "a:view", "a:view", 3, ""]}
    assert feature_flags.permissions_from_claims(claims) == ["a:view", "b:view"]
    assert feature_flags.permissions_from_claims({"permissions": "documents:view"}) == []
    assert feature_flags.permissions_from_claims({}) == []


def test_nothing_is_enforced_when_authentication_is_off(settings) -> None:
    settings.auth_enabled = False
    require_feature(DOCUMENTS)(request_with({"feature_flags": ["hide-documents"], "permissions": []}))


def test_every_rag_route_checks_the_documents_flag() -> None:
    rag_routes = [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/rag")]
    assert rag_routes
    for route in rag_routes:
        checked = [d.call for d in route.dependant.dependencies]
        assert any(
            getattr(call, "__qualname__", "").startswith("require_feature") for call in checked
        ), route.path


def test_access_admin_follows_the_role_table_not_a_flag(settings) -> None:
    assert feature_flags.access_admin({"role": "admin"}) is True
    assert feature_flags.access_admin({"role": "member"}) is False
    assert (
        feature_flags.access_admin({"role": "student"}) is False
    )  # a role with no rules gets nothing
    assert (
        feature_flags.access_admin({"role": "admin", "feature_flags": ["hide-documents"]}) is True
    )


@pytest.mark.parametrize("record", [None, {}, "admin", {"role": None}])
def test_access_admin_is_false_without_a_usable_record(settings, record) -> None:
    assert feature_flags.access_admin(record) is False


def test_access_admin_is_false_when_authentication_is_off(settings) -> None:
    settings.auth_enabled = False
    assert feature_flags.access_admin({"role": "admin"}) is False


def test_auth_me_reports_what_the_menu_may_show_including_access_admin(settings) -> None:
    import asyncio

    from ai_engineer_lab.authentication.routes import me

    def request(record) -> SimpleNamespace:
        return SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(auth=object())),
            state=SimpleNamespace(auth_user=record),
        )

    admin = {"role": "admin", "feature_flags": [], "permissions": ["documents:view"]}
    answer = asyncio.run(me(request(admin)))
    assert answer["features"] == {
        "documents": True,
        "observability": False,
        "access_admin": True,
        "agent_admin": True,
        "prompt_admin": True,
        "job_replay": True,
        "usage_admin": True,
        "budget_admin": True,
    }
    assert answer["role"] == "admin"  # the record itself is still returned

    member = {"role": "member", "feature_flags": [], "permissions": ["documents:view"]}
    assert asyncio.run(me(request(member)))["features"]["access_admin"] is False
    assert asyncio.run(me(request(member)))["features"]["agent_admin"] is False
    assert asyncio.run(me(request(member)))["features"]["prompt_admin"] is False
    assert asyncio.run(me(request(member)))["features"]["job_replay"] is False
    assert asyncio.run(me(request(member)))["features"]["usage_admin"] is False
    assert asyncio.run(me(request(member)))["features"]["budget_admin"] is False


def test_job_replay_follows_the_role_table_not_the_role_name(settings) -> None:
    assert feature_flags.job_replay({"role": "admin"}) is True
    assert feature_flags.job_replay({"role": "member"}) is False
    assert feature_flags.job_replay({"role": "student"}) is False  # a role with no rules gets nothing
    assert feature_flags.job_replay(None) is False


def test_agent_admin_follows_the_role_table_not_a_flag(settings) -> None:
    assert feature_flags.agent_admin({"role": "admin"}) is True
    assert feature_flags.agent_admin({"role": "member"}) is False
    assert feature_flags.agent_admin({"role": "student"}) is False
    assert feature_flags.agent_admin({"role": "admin", "feature_flags": ["hide-documents"]}) is True


@pytest.mark.parametrize("record", [None, "admin", [], {}, {"role": None}])
def test_agent_admin_is_false_without_a_usable_record(settings, record) -> None:
    assert feature_flags.agent_admin(record) is False


def test_prompt_admin_follows_the_role_table_not_a_flag(settings) -> None:
    assert feature_flags.prompt_admin({"role": "admin"}) is True
    assert feature_flags.prompt_admin({"role": "member"}) is False
    assert feature_flags.prompt_admin({"role": "student"}) is False
    assert feature_flags.prompt_admin(None) is False


def test_usage_admin_follows_the_role_table_and_is_off_for_a_platform_session(settings, monkeypatch) -> None:
    from ai_engineer_lab.authz import platform as platform_module

    assert feature_flags.usage_admin({"role": "admin"}) is True
    assert feature_flags.usage_admin({"role": "member"}) is False
    assert feature_flags.usage_admin({"role": "student"}) is False  # a role with no rules gets nothing
    assert feature_flags.usage_admin(None) is False

    values = SimpleNamespace(platform_org_id="org_platform", platform_supervisors=["user_s"])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)
    # The supervisor sees every organization's use on the platform console, not an organization's Analytics page.
    assert feature_flags.usage_admin({"role": "admin", "tenant_id": "org_platform", "workos_id": "user_s"}) is False
