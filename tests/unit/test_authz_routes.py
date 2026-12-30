"""Authorization at the HTTP boundary: policy coverage, roles, ownership, tenants."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from ai_engineer_lab.api.authz_deps import AUTHZ_ACTION_ATTR, current_user, require
from ai_engineer_lab.api.platform_deps import PLATFORM_ACTION_ATTR
from ai_engineer_lab.api.authz_resources import document_resource
from ai_engineer_lab.api.dependencies import (
    budget_tracker_dependency,
    hitl_checkpointer_dependency,
    hitl_store_dependency,
    tenant_document_store_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from ai_engineer_lab.authz import Action, AuthenticatedUser

pytestmark = pytest.mark.unit

# Routes that deliberately have no authorize() policy. Anything new must be
# added here on purpose, with a reason.
PUBLIC_ROUTES = {
    "/health",  # diagnostics; exempt from authentication
    "/livez",  # dependency-free liveness probe for the gateway and containers
    "/metrics",  # Prometheus scrape; Compose network only, 404 at the gateway
    "/auth/login",  # starts the login flow
    "/auth/callback",  # completes the login flow
}
# Specific (method, path) exemptions when another HTTP method on the same path enforces session authz.
PUBLIC_METHOD_ROUTES = {
    ("POST", "/platform/drift/ci-gate"),  # CI-only ingest authenticated via CI_GATE_INGEST_TOKEN (constant-time compare)
}
AUTHENTICATED_ONLY_ROUTES = {
    "/auth/me",  # returns the caller's own verified identity
    "/auth/csrf",  # bootstraps a mutation token without exposing the HttpOnly cookie
    "/auth/logout",  # ends the caller's own session
}
# Actions named in the vocabulary that no route enforces yet. Empty: every action has a route.
RESERVED_ACTIONS: set[Action] = set()
# Actions no route names because the check happens inside the work a route starts. Each is pinned below to the module
# that makes it, so it cannot silently stop being enforced.
SERVICE_ENFORCED: dict[Action, str] = {
    # continuing a saved conversation through /chat and /chat/agent: ChatHistorySession._owned
    Action.CONVERSATION_WRITE: "src/ai_engineer_lab/api/chat_history.py",
    # creating a collection is the right to edit its workspace; uploading with no workspace collection (the default or one
    # directly under the organization) is an administrator's, checked by the upload route
    Action.COLLECTION_CREATE: "src/ai_engineer_lab/api/document_routes.py",
    Action.PROJECT_EDIT: "src/ai_engineer_lab/api/collection_routes.py",
    # running one workspace agent: asked for each agent a list shows, a chat names or a hand-off could reach, so there
    # is no single route (api/agent_access.py)
    Action.AGENT_USE: "src/ai_engineer_lab/api/agent_access.py",
    # using an agent tool that sends text out or spends money: a tool names it (``Tool.requires``) and the run policy asks again
    # at every step and call (api/agent_access.py ``TOOL_ACTIONS``, agents/policy.py), so it is no single route's either
    Action.TOOL_WEB_SEARCH: "src/ai_engineer_lab/api/agent_access.py",
}


def _route_actions(dependant) -> set[Action]:
    found: set[Action] = set()
    for dependency in dependant.dependencies:
        action = getattr(dependency.call, AUTHZ_ACTION_ATTR, None)
        if action is not None:
            found.add(action)
        found |= _route_actions(dependency)
    return found


def _platform_actions(dependant) -> set:
    found = set()
    for dependency in dependant.dependencies:
        action = getattr(dependency.call, PLATFORM_ACTION_ATTR, None)
        if action is not None:
            found.add(action)
        found |= _platform_actions(dependency)
    return found


def _api_routes() -> list[APIRoute]:
    return [route for route in app.routes if isinstance(route, APIRoute)]


def _is_public_route(route: APIRoute) -> bool:
    if route.path in PUBLIC_ROUTES:
        return True
    methods = set(route.methods or ())
    return bool(methods) and all((method, route.path) in PUBLIC_METHOD_ROUTES for method in methods)


def test_every_route_declares_an_authorization_policy_or_is_explicitly_exempt() -> None:
    unprotected = [
        f"{sorted(route.methods)} {route.path}"
        for route in _api_routes()
        if not _route_actions(route.dependant)
        and not _platform_actions(route.dependant)  # /platform routes carry a PlatformAction (tests/unit/test_platform.py)
        and not _is_public_route(route)
        and route.path not in AUTHENTICATED_ONLY_ROUTES
    ]
    assert unprotected == [], f"routes without authorize(): {unprotected}"


def test_exemption_lists_contain_no_stale_entries() -> None:
    paths = {route.path for route in _api_routes()}
    assert paths >= (PUBLIC_ROUTES | AUTHENTICATED_ONLY_ROUTES)
    method_paths = {(method, route.path) for route in _api_routes() for method in (route.methods or ())}
    assert method_paths >= PUBLIC_METHOD_ROUTES


def test_exempt_routes_do_not_quietly_gain_a_policy_without_updating_the_lists() -> None:
    for route in _api_routes():
        if _is_public_route(route) or route.path in AUTHENTICATED_ONLY_ROUTES:
            assert not _route_actions(route.dependant), route.path
            assert not _platform_actions(route.dependant), route.path


def test_every_action_is_enforced_by_some_route() -> None:
    used = set().union(*(_route_actions(route.dependant) for route in _api_routes()))
    assert set(Action) - RESERVED_ACTIONS - set(SERVICE_ENFORCED) - used == set()


def test_actions_enforced_inside_a_service_really_are() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for action, module in SERVICE_ENFORCED.items():
        assert f"Action.{action.name}" in (root / module).read_text(), f"{action.value} is not checked in {module}"


def test_require_rejects_misconfigured_policies() -> None:
    with pytest.raises(ValueError):
        require(Action.DOCUMENT_DELETE)  # acts on one object: needs a loader
    with pytest.raises(ValueError):
        require(Action.CHAT_CREATE, resource=document_resource)  # tenant-level: no loader


# ── harness ──────────────────────────────────────────────────────────────────


def user(user_id: str, role: str = "member", tenant: str = "org_a") -> AuthenticatedUser:
    return AuthenticatedUser(user_id=user_id, tenant_id=tenant, role=role)


class Caller:
    """Switch the authenticated caller between requests in one test."""

    def __init__(self) -> None:
        self.current = user("alice")
        app.dependency_overrides[current_user] = lambda: self.current

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.current = who
        return TestClient(app)


@pytest.fixture(autouse=True)
def _isolate_overrides(monkeypatch):
    # These tests supply the principal through dependency_overrides, so the
    # session-verification middleware must not depend on the developer's .env.
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def caller() -> Caller:
    return Caller()


# ── role-gated routes ────────────────────────────────────────────────────────


def test_slo_is_admin_only(caller, monkeypatch) -> None:
    import ai_engineer_lab.api.slo as slo_module

    monkeypatch.setattr(slo_module, "get_recent_latencies", lambda *args, **kwargs: [])

    assert caller.as_(user("m", "member")).get("/slo").status_code == 403
    assert caller.as_(user("a", "admin")).get("/slo").status_code == 200


def test_member_cannot_run_evaluations_or_dataset_syncs(caller) -> None:
    client = caller.as_(user("m", "member"))
    assert client.post("/eval/scorers", json={"data": [], "scorers": []}).status_code == 403
    assert client.post("/eval/judge", json={"experiment": "e", "run_id": "r"}).status_code == 403
    assert client.post("/eval/retrieval", json={"queries": []}).status_code == 403
    assert client.post("/eval/datasets/qa-sync", json={}).status_code == 403
    assert client.post("/eval/datasets/trace-sync", json={}).status_code == 403


def test_forbidden_body_does_not_reveal_policy_details(caller) -> None:
    response = caller.as_(user("m", "member")).get("/slo")
    assert response.status_code == 403
    assert response.json() == {"detail": "You do not have permission to perform this action."}
    assert response.headers["cache-control"] == "no-store"


def test_unknown_role_is_forbidden_everywhere_it_matters(caller) -> None:
    client = caller.as_(user("x", "intern"))
    assert client.post("/chat", json={"question": "hi"}).status_code == 403
    assert (
        client.post("/agents/hitl/propose", json={"request": "publish report"}).status_code == 403
    )


# ── authentication vs authorization ──────────────────────────────────────────


def test_missing_identity_is_401_not_403(monkeypatch) -> None:
    import ai_engineer_lab.api.authz_deps as deps
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    # The middlewares see auth as off (no session machinery in this test); the
    # seam's own settings say auth is on, so no principal can be resolved.
    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    monkeypatch.setattr(
        deps, "get_settings", lambda: SimpleNamespace(auth_enabled=True, environment="local")
    )

    response = TestClient(app).get("/slo")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_x_user_id_header_never_becomes_identity(monkeypatch) -> None:
    import ai_engineer_lab.api.authz_deps as deps
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    def dev_mode():
        return SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)

    for module in (deps, middleware, auth_middleware):
        monkeypatch.setattr(module, "get_settings", dev_mode)
    app.dependency_overrides[budget_tracker_dependency] = lambda: None
    client = TestClient(app)

    spoofed = client.get("/budget/someone-else", headers={"X-User-Id": "someone-else"})
    own = client.get("/budget/dev-user", headers={"X-User-Id": "someone-else"})

    assert spoofed.status_code == 404
    assert own.status_code == 200


# ── budgets are private ──────────────────────────────────────────────────────


@pytest.mark.parametrize("role", ["member", "admin"])
def test_budget_is_visible_only_to_its_owner(caller, role) -> None:
    app.dependency_overrides[budget_tracker_dependency] = lambda: None
    client = caller.as_(user("alice", role))

    assert client.get("/budget/alice").status_code == 200
    other = client.get("/budget/bob")
    assert other.status_code == 404
    assert other.json() == {"detail": "Not found."}


# ── HITL ownership and tenant isolation ──────────────────────────────────────


@pytest.fixture
def hitl(caller):
    saver, store = InMemorySaver(), InMemoryStore()
    app.dependency_overrides[hitl_checkpointer_dependency] = lambda: saver
    app.dependency_overrides[hitl_store_dependency] = lambda: store
    return caller


def propose(client: TestClient) -> str:
    response = client.post("/agents/hitl/propose", json={"request": "publish report"})
    assert response.status_code == 200, response.text
    return response.json()["thread_id"]


def test_owner_can_approve_and_read_their_own_thread(hitl) -> None:
    alice = hitl.as_(user("alice"))
    thread_id = propose(alice)

    history = alice.get("/agents/hitl/history", params={"thread_id": thread_id})
    resume = alice.post("/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"})

    assert history.status_code == 200
    assert resume.status_code == 200
    assert resume.json()["status"] == "completed"


def test_another_member_cannot_approve_or_read_the_thread(hitl) -> None:
    thread_id = propose(hitl.as_(user("alice")))
    bob = hitl.as_(user("bob"))

    resume = bob.post("/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"})
    history = bob.get("/agents/hitl/history", params={"thread_id": thread_id})

    assert resume.status_code == 404
    assert history.status_code == 404
    assert resume.json() == {"detail": "Not found."}


def test_an_administrator_can_see_a_thread_but_cannot_approve_or_rewind_it(hitl) -> None:
    """Admins view; they do not decide for someone else (the seam answers 404, as for any thread not theirs to act on)."""
    thread_id = propose(hitl.as_(user("alice")))
    admin = hitl.as_(user("carol", "admin"))

    history = admin.get("/agents/hitl/history", params={"thread_id": thread_id})
    approve = admin.post(
        "/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"}
    )

    assert history.status_code == 200, "an administrator may read any thread of the organization"
    assert approve.status_code == 404, "but not decide it"
    checkpoints = history.json()["checkpoints"]
    body = {"thread_id": thread_id, "checkpoint_id": checkpoints[-1]["checkpoint_id"]}
    assert admin.post("/agents/hitl/rewind", json=body).status_code == 404
    # The owner's thread is untouched by the attempts.
    assert (
        hitl.as_(user("alice"))
        .get("/agents/hitl/history", params={"thread_id": thread_id})
        .json()["checkpoints"][0]["status"]
        == "awaiting_approval"
    )


def test_the_owner_can_continue_their_own_thread_from_an_earlier_point(hitl) -> None:
    alice = hitl.as_(user("alice"))
    thread_id = propose(alice)
    assert (
        alice.post(
            "/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"}
        ).status_code
        == 200
    )
    checkpoints = alice.get("/agents/hitl/history", params={"thread_id": thread_id}).json()[
        "checkpoints"
    ]
    waiting = next(c for c in checkpoints if c["next"] == ["request_approval"])

    rewound = alice.post(
        "/agents/hitl/rewind",
        json={
            "thread_id": thread_id,
            "checkpoint_id": waiting["checkpoint_id"],
            "decision": "reject",
            "reason": "no",
        },
    )

    assert rewound.status_code == 200 and rewound.json()["status"] == "rejected"
    assert (
        hitl.as_(user("bob"))
        .post(
            "/agents/hitl/rewind",
            json={"thread_id": thread_id, "checkpoint_id": waiting["checkpoint_id"]},
        )
        .status_code
        == 404
    )


def test_other_tenants_admin_cannot_touch_the_thread(hitl) -> None:
    thread_id = propose(hitl.as_(user("alice")))
    stranger = hitl.as_(user("mallory", "admin", tenant="org_b"))

    resume = stranger.post(
        "/agents/hitl/resume", json={"thread_id": thread_id, "decision": "approve"}
    )
    history = stranger.get("/agents/hitl/history", params={"thread_id": thread_id})
    rewind = stranger.post(
        "/agents/hitl/rewind", json={"thread_id": thread_id, "checkpoint_id": "whatever"}
    )

    assert (resume.status_code, history.status_code, rewind.status_code) == (404, 404, 404)


def test_unowned_legacy_thread_is_not_found_even_for_admins(hitl) -> None:
    """Threads proposed before ownership was recorded fail closed."""
    admin = hitl.as_(user("carol", "admin"))
    response = admin.post(
        "/agents/hitl/resume", json={"thread_id": "predates-ownership", "decision": "approve"}
    )
    assert response.status_code == 404


def test_resume_body_is_still_validated_after_the_policy_reads_it(hitl) -> None:
    alice = hitl.as_(user("alice"))
    thread_id = propose(alice)

    response = alice.post("/agents/hitl/resume", json={"thread_id": thread_id, "decision": "maybe"})

    assert response.status_code == 422


# ── document deletion: owner or admin, never someone else's, never cross-tenant ─


class FakeDocumentStore:
    tenant_id = "org_a"

    def __init__(self, owners: dict[str, str]) -> None:
        self.owners = dict(owners)

    def get_document(self, document_id: str, include_deleted: bool = False):
        if document_id not in self.owners:
            raise KeyError(document_id)
        return SimpleNamespace(
            document_id=document_id, created_by=self.owners[document_id], collection_id="general"
        )

    # Collections (docs/permission_aware_rag.md): this store has none, so nothing is restricted and nothing is hidden.
    def restricted_collections(self):
        return []

    def visible_to(self, restricted_collection_ids):
        return self

    def list_collections(self):
        return []

    def delete_document(self, document_id: str, **actor) -> bool:
        return self.owners.pop(document_id, None) is not None

    def list_documents(self):
        from datetime import UTC, datetime

        return [
            SimpleNamespace(
                document_id=document_id, filename=f"{document_id}.pdf", content_sha256="0" * 64,
                size_bytes=10, chunk_count=1, created_by=owner, created_at=datetime(2026, 1, 1, tzinfo=UTC),
                latest_version=1, published_version=1, page_count=None, file_type="pdf",
                uploaded_by_role=None, updated_by=None, updated_at=None, blob_key=None, change=None,
                version=None, chunks_reused=0, chunks_embedded=0, collection_id="general",
            )
            for document_id, owner in self.owners.items()
        ]


@pytest.fixture
def documents(caller):
    store = FakeDocumentStore({"doc-alice": "alice", "doc-bob": "bob"})
    app.dependency_overrides[tenant_id_dependency] = lambda: "org_a"
    app.dependency_overrides[tenant_document_store_dependency] = lambda: store
    return caller, store


def test_a_member_cannot_delete_a_document_not_even_their_own(documents) -> None:
    # Taking a document out of search affects everyone who asks questions, so it is an administrator's decision.
    caller, store = documents
    alice = caller.as_(user("alice"))

    assert alice.delete("/rag/documents/doc-alice").status_code == 403
    assert alice.delete("/rag/documents/doc-bob").status_code == 403
    assert set(store.owners) == {"doc-alice", "doc-bob"}


def test_the_document_list_says_what_the_caller_may_do_with_each_document(documents) -> None:
    caller, _ = documents

    def can_by_document(who):
        listed = caller.as_(who).get("/rag/documents").json()
        return {item["document_id"]: item["can"] for item in listed}

    # a member changes their own document, never publishes or deletes, and has nothing on someone else's
    assert can_by_document(user("alice")) == {
        "doc-alice": {"update": True, "publish": False, "delete": False},
        "doc-bob": {"update": False, "publish": False, "delete": False},
    }
    # an administrator may do everything to every document in the organization
    assert set(map(str, can_by_document(user("carol", "admin")).values())) == {
        str({"update": True, "publish": True, "delete": True})
    }


def test_admin_can_delete_any_document_in_the_tenant(documents) -> None:
    caller, store = documents
    assert caller.as_(user("carol", "admin")).delete("/rag/documents/doc-bob").status_code == 204
    assert "doc-bob" not in store.owners


def test_a_missing_document_is_not_found_whoever_asks(documents) -> None:
    caller, _ = documents

    for who in (user("alice"), user("carol", "admin")):
        missing = caller.as_(who).delete("/rag/documents/nope")
        assert missing.status_code == 404 and missing.json() == {"detail": "Not found."}
