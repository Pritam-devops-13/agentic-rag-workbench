"""/prompts: list, show, create, add a version, promote, preview, delete; members read, administrators write."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tests.unit.test_prompt_admin import Registry

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.prompt_routes import prompt_admin_dependency
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.admin import PromptAdmin

pytestmark = pytest.mark.unit

BODY = {"name": "summary", "description": "Summaries", "template": "Summarize {{ text }} in {{ style }} style."}
VERSION = {"description": "Summaries", "template": "Briefly summarize {{ text }}."}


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
    admin = PromptAdmin(settings, registry, registry, registry.invalidated.append)

    def use(role: str) -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: AuthenticatedUser(user_id="u1", tenant_id="org_test", role=role)
        app.dependency_overrides[prompt_admin_dependency] = lambda: admin
        return TestClient(app, raise_server_exceptions=False)

    yield use
    app.dependency_overrides.clear()


def test_an_administrator_creates_a_template_and_everyone_can_list_and_read_it(as_role) -> None:
    created = as_role("admin").post("/prompts", json=BODY)

    assert created.status_code == 201
    assert created.json()["variables"] == ["style", "text"]
    assert created.json()["versions"][0]["production"] is True

    member = as_role("member")
    listed = member.get("/prompts")
    assert listed.status_code == 200
    assert [(t["name"], t["variables"]) for t in listed.json()] == [("summary", ["style", "text"])]
    shown = member.get("/prompts/summary")
    assert shown.status_code == 200 and shown.json()["template"] == BODY["template"]


def test_a_member_cannot_create_version_promote_preview_or_delete(as_role) -> None:
    as_role("admin").post("/prompts", json=BODY)
    member = as_role("member")

    assert member.post("/prompts", json={**BODY, "name": "other-one"}).status_code == 403
    assert member.post("/prompts/summary/versions", json=VERSION).status_code == 403
    assert member.post("/prompts/summary/promote", json={"version": 1}).status_code == 403
    assert member.post("/prompts/summary/preview", json={"variables": {}}).status_code == 403
    assert member.delete("/prompts/summary?confirm=summary").status_code == 403


def test_a_version_then_a_promotion_through_the_api(as_role) -> None:
    admin = as_role("admin")
    admin.post("/prompts", json=BODY)

    staged = admin.post("/prompts/summary/versions", json=VERSION)
    assert staged.status_code == 201 and staged.json()["template"] == BODY["template"]

    promoted = admin.post("/prompts/summary/promote", json={"version": 2})
    assert promoted.status_code == 200 and promoted.json()["template"] == VERSION["template"]


def test_a_preview_renders_without_a_model(as_role) -> None:
    admin = as_role("admin")
    admin.post("/prompts", json=BODY)

    response = admin.post("/prompts/summary/preview", json={"variables": {"text": "Alice met Bob.", "style": "short"}})

    assert response.status_code == 200
    assert response.json() == {"rendered_prompt": "Summarize Alice met Bob. in short style.", "variables": ["style", "text"], "missing": []}


def test_refusals_carry_their_status_and_reason(as_role) -> None:
    admin = as_role("admin")
    admin.post("/prompts", json=BODY)

    assert admin.post("/prompts", json=BODY).status_code == 409
    assert admin.post("/prompts", json={**BODY, "name": "options"}).status_code == 422
    assert admin.post("/prompts", json={**BODY, "name": "agent_step"}).status_code == 422
    broken = admin.post("/prompts", json={**BODY, "name": "broken", "template": "{% if %}"})
    assert broken.status_code == 422 and "syntax error" in broken.json()["detail"]
    missing = admin.get("/prompts/nothing")
    assert missing.status_code == 404 and missing.json()["detail"] == "Unknown template."
    assert admin.post("/prompts/summary/promote", json={"version": 9}).status_code == 404


@pytest.mark.parametrize(
    "bad",
    [{"name": "Bad Name"}, {"name": "x"}, {"template": ""}, {"template": "x" * 20001}, {"description": "d" * 201}, {"unexpected": 1}],
)
def test_a_malformed_template_is_a_422(as_role, bad) -> None:
    assert as_role("admin").post("/prompts", json={**BODY, **bad}).status_code == 422


def test_a_path_that_cannot_be_a_template_name_is_a_422(as_role) -> None:
    client = as_role("admin")

    assert client.get("/prompts/Not-A-Template").status_code == 422
    assert client.post("/prompts/Not-A-Template/promote", json={"version": 1}).status_code == 422
    assert client.post("/prompts/summary/promote", json={"version": 0}).status_code == 422


def test_an_administrator_deletes_a_template_by_naming_it_twice(as_role) -> None:
    admin = as_role("admin")
    admin.post("/prompts", json=BODY)

    assert admin.delete("/prompts/summary").status_code == 422
    assert admin.delete("/prompts/summary?confirm=other").status_code == 422
    assert admin.get("/prompts/summary").status_code == 200

    deleted = admin.delete("/prompts/summary?confirm=summary")

    assert deleted.status_code == 200
    assert deleted.json() == {"name": "summary", "versions_deleted": 1, "platform_template_now_used": False}
    assert admin.get("/prompts/summary").status_code == 404
    assert admin.delete("/prompts/summary?confirm=summary").status_code == 404


def test_the_options_name_the_limits_and_are_not_taken_for_a_template(as_role) -> None:
    for role in ("admin", "member"):
        response = as_role(role).get("/prompts/options")

        assert response.status_code == 200
        assert response.json()["limits"] == {"template_chars": 20000, "description_chars": 200, "templates_per_organization": 100}


def test_the_default_admin_is_built_once_per_settings_object(monkeypatch) -> None:
    # Every other test replaces this dependency; the real one must not need Settings to be hashable.
    from ai_engineer_lab.api import prompt_routes

    monkeypatch.setattr(prompt_routes, "_shared", None)
    monkeypatch.setattr(prompt_routes, "MlflowPromptStore", lambda uri: object())
    monkeypatch.setattr(prompt_routes, "MlflowPromptWriter", lambda settings: object())
    settings = get_settings()

    first = prompt_routes._admin(settings)

    assert prompt_routes._admin(settings) is first
    assert prompt_routes._admin(settings.model_copy()) is not first
