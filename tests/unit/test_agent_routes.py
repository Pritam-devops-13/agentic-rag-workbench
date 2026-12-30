"""/agents: list, show, create, add a version, promote; members read, administrators write."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tests.unit.test_agent_admin import Registry

from ai_engineer_lab.agents.admin import AgentAdmin
from ai_engineer_lab.agents.catalog import AgentCatalog
from ai_engineer_lab.api.agent_routes import agent_admin_dependency
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import get_settings

pytestmark = pytest.mark.unit

BODY = {
    "name": "billing",
    "description": "Answers questions about billing",
    "instructions": "You handle billing.",
    "tools": ["calculator"],
}


@pytest.fixture
def registry() -> Registry:
    return Registry()


@pytest.fixture
def as_role(registry, monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    settings = get_settings().model_copy(update={"prompt_platform_workspace": "default"})
    admin = AgentAdmin(settings, AgentCatalog(settings, store=registry), registry, registry)

    def use(role: str) -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
            user_id="u1", tenant_id="org_test", role=role
        )
        app.dependency_overrides[agent_admin_dependency] = lambda: admin
        return TestClient(app, raise_server_exceptions=False)

    yield use
    app.dependency_overrides.clear()


def test_an_administrator_creates_an_agent_and_everyone_can_list_and_read_it(as_role) -> None:
    created = as_role("admin").post("/agents", json=BODY)

    assert created.status_code == 201
    assert created.json()["name"] == "billing" and created.json()["versions"] == [
        {"version": 1, "production": True, "staging": False, "evaluation": None, "promotion": None, "gate": None}
    ]

    member = as_role("member")
    listed = member.get("/agents")
    assert listed.status_code == 200
    assert [(a["name"], a["tools"], a["source"]) for a in listed.json()] == [("billing", ["calculator"], "platform")]
    shown = member.get("/agents/billing")
    assert shown.status_code == 200 and shown.json()["instructions"] == "You handle billing."


def test_a_member_cannot_create_version_or_promote(as_role) -> None:
    as_role("admin").post("/agents", json=BODY)
    member = as_role("member")

    assert member.post("/agents", json={**BODY, "name": "other-agent"}).status_code == 403
    assert member.post("/agents/billing/versions", json={k: v for k, v in BODY.items() if k != "name"}).status_code == 403
    assert member.post("/agents/billing/promote", json={"version": 1}).status_code == 403


def test_a_version_then_a_promotion_through_the_api(as_role) -> None:
    admin = as_role("admin")
    admin.post("/agents", json=BODY)

    version = admin.post(
        "/agents/billing/versions",
        json={"description": "Answers questions about billing", "instructions": "New text."},
    )
    assert version.status_code == 201 and version.json()["instructions"] == "You handle billing."

    promoted = admin.post("/agents/billing/promote", json={"version": 2})
    assert promoted.status_code == 200 and promoted.json()["instructions"] == "New text."


def test_refusals_carry_their_status_and_reason(as_role) -> None:
    admin = as_role("admin")
    admin.post("/agents", json=BODY)

    assert admin.post("/agents", json=BODY).status_code == 409
    assert admin.post("/agents", json={**BODY, "name": "agent"}).status_code == 422
    missing = admin.get("/agents/nope-agent")
    assert missing.status_code == 404 and missing.json()["detail"] == "Unknown agent."
    assert admin.post("/agents/billing/promote", json={"version": 9}).status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "Bad Name"},
        {"name": "x"},
        {"tools": ["rm-rf"]},
        {"handoff_mode": "model"},
        {"instructions": ""},
        {"unexpected": 1},
    ],
)
def test_a_malformed_agent_is_a_422(as_role, bad) -> None:
    assert as_role("admin").post("/agents", json={**BODY, **bad}).status_code == 422


def test_a_path_that_cannot_be_an_agent_name_is_a_422(as_role) -> None:
    client = as_role("admin")

    assert client.get("/agents/Not_An_Agent").status_code == 422
    assert client.post("/agents/Not_An_Agent/promote", json={"version": 1}).status_code == 422
    assert client.post("/agents/billing/promote", json={"version": 0}).status_code == 422


def test_the_default_admin_is_built_once_per_settings_object(monkeypatch) -> None:
    # Every other test replaces this dependency; the real one once failed on a Settings that cannot be hashed.
    from ai_engineer_lab.api import agent_routes

    monkeypatch.setattr(agent_routes, "_shared", None)
    monkeypatch.setattr(agent_routes, "get_catalog", lambda: object())
    monkeypatch.setattr(agent_routes, "MlflowAgentWriter", lambda settings: object())
    monkeypatch.setattr(agent_routes, "MlflowSnapshotStore", lambda uri: object())
    settings = get_settings()

    first = agent_routes._admin(settings)

    assert agent_routes._admin(settings) is first
    assert agent_routes._admin(settings.model_copy()) is not first


def test_an_administrator_deletes_an_agent_by_naming_it_twice(as_role) -> None:
    admin = as_role("admin")
    admin.post("/agents", json=BODY)

    assert admin.delete("/agents/billing").status_code == 422  # nothing says this is meant
    assert admin.delete("/agents/billing?confirm=other").status_code == 422
    assert admin.get("/agents/billing").status_code == 200

    deleted = admin.delete("/agents/billing?confirm=billing")

    assert deleted.status_code == 200
    assert deleted.json() == {
        "name": "billing",
        "versions_deleted": 1,
        "referenced_by": [],
        "platform_agent_now_used": False,
    }
    assert admin.get("/agents/billing").status_code == 404
    assert admin.delete("/agents/billing?confirm=billing").status_code == 404


def test_a_member_cannot_delete_and_a_bad_name_is_a_422(as_role) -> None:
    as_role("admin").post("/agents", json=BODY)

    assert as_role("member").delete("/agents/billing?confirm=billing").status_code == 403
    assert as_role("admin").delete("/agents/Not_An_Agent?confirm=Not_An_Agent").status_code == 422
    assert as_role("admin").get("/agents/billing").status_code == 200


def test_the_form_options_name_the_servers_tools_models_and_limits_for_everyone(as_role) -> None:
    for role in ("admin", "member"):
        response = as_role(role).get("/agents/options")

        assert response.status_code == 200
        body = response.json()
        assert {tool["name"] for tool in body["tools"]} == {"calculator", "date", "lookup"}
        assert all(tool["description"] for tool in body["tools"])
        assert body["models"] == list(get_settings().llm_endpoints)
        assert body["limits"] == {"max_steps": 10, "instructions_chars": 8000, "agents_per_organization": 50}


def test_options_is_not_taken_for_an_agent_and_cannot_be_made_one(as_role) -> None:
    admin = as_role("admin")

    assert admin.post("/agents", json={**BODY, "name": "options"}).status_code == 422
    assert admin.get("/agents/options").json().keys() == {"tools", "models", "limits"}


def test_recent_questions_are_this_agents_newest_distinct_ones_and_administrators_only(as_role, monkeypatch) -> None:
    from contextlib import contextmanager

    import ai_engineer_lab.api.agent_routes as routes

    @contextmanager
    def org_experiment(settings, tenant, name):
        assert name == "experiment-agent"
        yield "ws", "exp-1"

    samples = [
        {"sample_id": "1", "question": "How do I pay?", "agent": "billing"},
        {"sample_id": "2", "question": "Reset my password", "agent": "support"},
        {"sample_id": "3", "question": "How do I pay?", "agent": "billing"},
        {"sample_id": "4", "question": "  ", "agent": "billing"},
        {"sample_id": "5", "question": "Why was I charged twice?", "agent": "billing"},
        {"sample_id": "6", "question": "An older question", "agent": "billing"},
    ]
    monkeypatch.setattr(routes, "org_experiment", org_experiment)
    monkeypatch.setattr(routes, "sample_production_traces", lambda **kw: samples)

    shown = as_role("admin").get("/agents/billing/recent-questions?limit=3")
    assert shown.status_code == 200
    assert shown.json() == {"questions": ["How do I pay?", "Why was I charged twice?", "An older question"]}
    assert as_role("member").get("/agents/billing/recent-questions").status_code == 403
    assert as_role("admin").get("/agents/billing/recent-questions?limit=99").status_code == 422
