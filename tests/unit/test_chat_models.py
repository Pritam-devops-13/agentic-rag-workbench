"""GET /chat/models: the list the model picker offers is the one the API enforces."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import settings_dependency
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.clients.llm import resolve_llm_model
from ai_engineer_lab.core.config import get_settings

pytestmark = pytest.mark.unit


@pytest.fixture
def client_for(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)

    def use(role: str = "member", **settings_update) -> TestClient:
        app.dependency_overrides.clear()
        settings = get_settings().model_copy(update=settings_update)
        app.dependency_overrides[settings_dependency] = lambda: settings
        app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
            user_id="u1", tenant_id="org_test", role=role
        )
        return TestClient(app, raise_server_exceptions=False)

    yield use
    app.dependency_overrides.clear()


@pytest.mark.parametrize("role", ["admin", "member"])
def test_everyone_who_can_chat_sees_the_allowed_models_and_the_default(client_for, role) -> None:
    response = client_for(role, llm_model="luna", llm_endpoints=["haiku", "luna"]).get(
        "/chat/models"
    )

    assert response.status_code == 200
    assert response.json() == {"default": "luna", "models": ["haiku", "luna"], "labels": {}, "web_search": []}


def test_every_model_offered_is_one_the_api_accepts(client_for) -> None:
    settings = get_settings().model_copy(
        update={"llm_model": "luna", "llm_endpoints": ["haiku", "luna"]}
    )
    offered = (
        client_for(llm_model="luna", llm_endpoints=["haiku", "luna"])
        .get("/chat/models")
        .json()["models"]
    )

    assert all(resolve_llm_model(name, settings) == name for name in offered)


def test_without_a_list_the_default_is_the_only_choice(client_for) -> None:
    body = client_for(llm_model="luna", llm_endpoints=[]).get("/chat/models").json()

    assert body == {"default": "luna", "models": ["luna"], "labels": {}, "web_search": []}


def test_a_default_outside_the_list_is_still_shown_but_never_sent(client_for) -> None:
    body = client_for(llm_model="luna", llm_endpoints=["haiku"]).get("/chat/models").json()

    assert body["default"] == "luna"
    assert body["models"] == ["luna", "haiku"]


def test_each_model_comes_with_the_providers_own_id_and_never_a_price() -> None:
    from ai_engineer_lab.api import routes
    from ai_engineer_lab.core.config import Settings

    settings = Settings(
        _env_file=None,
        llm_gateway_endpoints=[
            {
                "name": "Haiku_model",
                "provider": "anthropic",
                "model": "claude-haiku-5-5",
                "secret_env": {"api_key": "A"},
            },
            {
                "name": "Luna_model",
                "provider": "openai",
                "model": "gpt-6-luna",
                "secret_env": {"api_key": "B"},
            },
        ],
        llm_pricing={"Haiku_model": {"input_per_1k": 0.1, "output_per_1k": 0.5}},
    )

    body = routes.chat_models(settings=settings, user=None)

    assert body.labels == {"Haiku_model": "claude-haiku-5-5", "Luna_model": "gpt-6-luna"}
    assert "0.1" not in body.model_dump_json()


def test_every_configured_model_has_its_label_even_when_this_deployment_does_not_offer_it() -> None:
    from ai_engineer_lab.api import routes
    from ai_engineer_lab.core.config import Settings

    settings = Settings(
        _env_file=None,
        llm_endpoints=["Luna_model"],
        llm_model="Luna_model",
        llm_gateway_endpoints=[
            {"name": "Luna_model", "provider": "openai", "model": "gpt-6-luna", "secret_env": {"api_key": "B"}},
            {"name": "Haiku_model", "provider": "anthropic", "model": "claude-haiku-5-5", "secret_env": {"api_key": "A"}},
        ],
    )

    body = routes.chat_models(settings=settings, user=None)

    # an answer or a usage row from a model that is no longer offered is still named by its provider's id
    assert body.models == ["Luna_model"]
    assert body.labels == {"Luna_model": "gpt-6-luna", "Haiku_model": "claude-haiku-5-5"}


def test_a_model_made_by_hand_has_no_label_and_is_shown_by_its_name() -> None:
    from ai_engineer_lab.api import routes
    from ai_engineer_lab.core.config import Settings

    body = routes.chat_models(
        settings=Settings(_env_file=None, llm_model="by-hand", llm_endpoints=["by-hand"]), user=None
    )

    assert body.labels == {} and body.models == ["by-hand"]
