"""The platform control plane: a supervisor sees across organizations and does nothing inside one.

Both directions are pinned: a customer's administrator cannot reach /platform, and a platform session cannot reach any
tenant action.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from ai_engineer_lab.api import feature_flags
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.platform_deps import PLATFORM_ACTION_ATTR
from ai_engineer_lab.authz import (
    ACTION_RESOURCE_TYPE,
    Action,
    AuthenticatedUser,
    AuthorizationError,
    DenyReason,
    Resource,
    authorize,
    can,
    filter_authorized,
)
from ai_engineer_lab.authz import platform as platform_module
from ai_engineer_lab.authz.platform import (
    PLATFORM_ROLE_PERMISSIONS,
    SUPERVISOR,
    PlatformAction,
    platform_allows,
    platform_role_of,
)

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_platform"
CUSTOMER_ORG = "org_customer"
SUPERVISOR_ID = "user_supervisor"

# Platform actions no route enforces yet; each arrives with its screen (usage, organizations, limits).
RESERVED_PLATFORM_ACTIONS = {
    PlatformAction.OBSERVABILITY_READ,
}


@pytest.fixture(autouse=True)
def platform_settings(monkeypatch):
    values = SimpleNamespace(platform_org_id=PLATFORM_ORG, platform_supervisors=[SUPERVISOR_ID])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)
    return values


def user(user_id: str, tenant: str, role: str = "member") -> AuthenticatedUser:
    return AuthenticatedUser(user_id=user_id, tenant_id=tenant, role=role)


SUPERVISOR_SESSION = user(SUPERVISOR_ID, PLATFORM_ORG)


# ── who holds the platform role ─────────────────────────────────────────────


def test_the_supervisor_role_needs_both_the_platform_organization_and_the_list() -> None:
    assert platform_role_of(SUPERVISOR_SESSION) == SUPERVISOR
    assert platform_role_of(user(SUPERVISOR_ID, CUSTOMER_ORG)) is None  # listed, but signed in under a customer
    assert platform_role_of(user("user_other", PLATFORM_ORG)) is None  # in the platform org, not listed
    assert platform_role_of(user("user_other", CUSTOMER_ORG, "admin")) is None


def test_with_no_platform_organization_configured_nobody_is_a_supervisor(platform_settings) -> None:
    platform_settings.platform_org_id = ""
    assert platform_role_of(SUPERVISOR_SESSION) is None


def test_a_supervisor_holds_every_platform_action() -> None:
    assert PLATFORM_ROLE_PERMISSIONS[SUPERVISOR] == frozenset(PlatformAction)
    assert all(platform_allows(SUPERVISOR_SESSION, action) for action in PlatformAction)
    assert not any(platform_allows(user("user_other", PLATFORM_ORG), action) for action in PlatformAction)


# ── a platform session can do nothing inside an organization ────────────────


def resource_for(action: Action, tenant: str) -> Resource | None:
    expected = ACTION_RESOURCE_TYPE.get(action)
    return None if expected is None else Resource(expected, "r1", tenant)


@pytest.mark.parametrize("role", ["admin", "member", "supervisor"])
def test_every_tenant_action_is_refused_to_a_platform_session_whatever_its_workos_role(role) -> None:
    session = user(SUPERVISOR_ID, PLATFORM_ORG, role)
    for action in Action:
        with pytest.raises(AuthorizationError) as denied:
            asyncio.run(authorize(session, action, resource_for(action, PLATFORM_ORG)))
        assert denied.value.reason is DenyReason.PLATFORM_SESSION, action
        assert asyncio.run(can(session, action, resource_for(action, PLATFORM_ORG))) is False


def test_filtering_returns_nothing_for_a_platform_session() -> None:
    resources = [Resource(ACTION_RESOURCE_TYPE[Action.JOB_READ], "j1", PLATFORM_ORG)]
    assert asyncio.run(filter_authorized(SUPERVISOR_SESSION, Action.JOB_READ, resources)) == []


def test_a_customer_session_is_unaffected() -> None:
    asyncio.run(authorize(user("u1", CUSTOMER_ORG, "admin"), Action.AGENT_MANAGE))


def test_with_no_platform_organization_the_seam_behaves_as_before(platform_settings) -> None:
    platform_settings.platform_org_id = ""
    asyncio.run(authorize(user("u1", "anything", "admin"), Action.AGENT_MANAGE))


# ── the menu flags ───────────────────────────────────────────────────────────

ALLOWED = ["documents:view", "observability:view"]


def test_observability_belongs_to_the_supervisor_alone(monkeypatch) -> None:
    import ai_engineer_lab.core.feature_claims as feature_claims

    monkeypatch.setattr(feature_claims, "get_settings", lambda: SimpleNamespace(auth_enabled=True))
    admin = {"workos_id": "user_admin", "tenant_id": CUSTOMER_ORG, "role": "admin", "permissions": ALLOWED}
    assert feature_flags.features_for(admin)["observability"] is False  # even with the WorkOS permission

    supervisor = {"workos_id": SUPERVISOR_ID, "tenant_id": PLATFORM_ORG, "role": "member", "permissions": ALLOWED}
    assert feature_flags.features_for(supervisor) == {"documents": False, "observability": True}
    assert feature_flags.access_admin({**supervisor, "role": "admin"}) is False
    assert feature_flags.agent_admin({**supervisor, "role": "admin"}) is False

    stranger = {"workos_id": "user_other", "tenant_id": PLATFORM_ORG, "role": "member", "permissions": ALLOWED}
    assert feature_flags.features_for(stranger) == {"documents": False, "observability": False}


def test_auth_me_reports_the_platform_role_only_to_a_supervisor(monkeypatch) -> None:
    import ai_engineer_lab.core.feature_claims as feature_claims
    from ai_engineer_lab.authentication.routes import me

    monkeypatch.setattr(feature_claims, "get_settings", lambda: SimpleNamespace(auth_enabled=True))

    def ask(record) -> dict:
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(auth=object())), state=SimpleNamespace(auth_user=record)
        )
        return asyncio.run(me(request))

    supervisor = ask({"workos_id": SUPERVISOR_ID, "tenant_id": PLATFORM_ORG, "role": "member", "permissions": []})
    assert supervisor["platform"]["role"] == SUPERVISOR
    assert set(supervisor["platform"]["permissions"]) == {a.value for a in PlatformAction}
    admin = ask({"workos_id": "user_admin", "tenant_id": CUSTOMER_ORG, "role": "admin", "permissions": ALLOWED})
    assert admin["platform"] is None


# ── the routes ───────────────────────────────────────────────────────────────


@pytest.fixture
def as_user(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides.clear()
    current = {"who": SUPERVISOR_SESSION}
    app.dependency_overrides[current_user] = lambda: current["who"]

    def switch(who: AuthenticatedUser) -> TestClient:
        current["who"] = who
        return TestClient(app)

    yield switch
    app.dependency_overrides.clear()


def test_a_supervisor_reads_their_platform_identity(as_user) -> None:
    response = as_user(SUPERVISOR_SESSION).get("/platform/me")
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == SUPERVISOR
    assert body["user_id"] == SUPERVISOR_ID
    assert PlatformAction.ACCESS.value in body["permissions"]


@pytest.mark.parametrize(
    "who",
    [
        user("user_admin", CUSTOMER_ORG, "admin"),
        user("user_member", CUSTOMER_ORG, "member"),
        user(SUPERVISOR_ID, CUSTOMER_ORG, "admin"),  # a listed supervisor, signed in under a customer organization
        user("user_other", PLATFORM_ORG, "admin"),  # in the platform organization, but not listed
    ],
)
def test_nobody_else_reaches_the_platform_routes(as_user, who) -> None:
    assert as_user(who).get("/platform/me").status_code == 403


def test_the_platform_is_off_without_a_platform_organization(as_user, platform_settings) -> None:
    platform_settings.platform_org_id = ""
    assert as_user(SUPERVISOR_SESSION).get("/platform/me").status_code == 403


def test_a_supervisor_gets_403_on_tenant_routes(as_user) -> None:
    client = as_user(SUPERVISOR_SESSION)
    assert client.get("/conversations").status_code == 403
    assert client.get("/slo").status_code == 403
    assert client.get("/org/members").status_code == 403


# ── coverage ─────────────────────────────────────────────────────────────────


def _platform_actions(dependant) -> set[PlatformAction]:
    found: set[PlatformAction] = set()
    for dependency in dependant.dependencies:
        action = getattr(dependency.call, PLATFORM_ACTION_ATTR, None)
        if action is not None:
            found.add(action)
        found |= _platform_actions(dependency)
    return found


# (method, path) routes under /platform authenticated by a dedicated CI bearer secret rather than a supervisor session.
CI_TOKEN_PLATFORM_ROUTES = {("POST", "/platform/drift/ci-gate")}


def test_every_platform_route_declares_a_platform_action_and_only_those_do() -> None:
    routes = [r for r in app.routes if isinstance(r, APIRoute)]
    platform = [r for r in routes if r.path.startswith("/platform")]
    assert platform
    for route in platform:
        methods = set(route.methods or ())
        if methods and all((method, route.path) in CI_TOKEN_PLATFORM_ROUTES for method in methods):
            continue
        assert _platform_actions(route.dependant), route.path
    for route in routes:
        if not route.path.startswith("/platform"):
            assert not _platform_actions(route.dependant), route.path


def test_every_platform_action_is_enforced_by_a_route_or_reserved() -> None:
    used: set[PlatformAction] = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            used |= _platform_actions(route.dependant)
    assert set(PlatformAction) - used - RESERVED_PLATFORM_ACTIONS == set()
