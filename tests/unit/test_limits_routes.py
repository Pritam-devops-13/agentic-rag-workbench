"""The limits at the routes that call a model: refused before any model is asked, and narrowed to the allowed models."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_api import FakeChunk, FakeOllamaClient

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import ollama_client_dependency, settings_dependency
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import OrganizationLimits, TenantLimits

pytestmark = pytest.mark.unit

ORG = "org_a"
PLATFORM = Settings(_env_file=None, llm_model="luna", llm_endpoints=["haiku", "luna"])


def rules(**fields) -> TenantLimits:
    shares = fields.pop("shares", {})
    return TenantLimits(organization=OrganizationLimits(**fields), shares=shares)


def as_org(tenant: str = ORG):
    """The app as a signed-in member of ``tenant`` sees it: the state the sign-in middleware would set."""

    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            scope.setdefault("state", {})["tenant_id"] = tenant
        await app(scope, receive, send)

    return TestClient(wrapped)


class Spy(FakeOllamaClient):
    """A model that counts how often it was asked."""

    def __init__(self) -> None:
        super().__init__(chunks=[FakeChunk("Hello"), FakeChunk(None)])
        self.asked = 0
        create = self.chat.completions.create

        def counted(**kwargs):
            self.asked += 1
            return create(**kwargs)

        self.chat.completions.create = counted


@pytest.fixture(autouse=True)
def no_tracking(monkeypatch):
    """A signed-in chat records a trace in the organization's MLflow experiment: not what these tests are about."""
    from contextlib import contextmanager

    import ai_engineer_lab.api.routes as routes

    @contextmanager
    def experiment(settings, tenant_id, name):
        yield "workspace", "experiment"

    monkeypatch.setattr(routes, "org_experiment", experiment)
    monkeypatch.setattr(routes, "_record_chat", lambda *args, **kwargs: {})
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def model() -> Spy:
    spy = Spy()
    app.dependency_overrides[ollama_client_dependency] = lambda: spy
    app.dependency_overrides[settings_dependency] = lambda: PLATFORM
    return spy


# ── /chat ────────────────────────────────────────────────────────────────────


def test_chat_is_refused_with_429_before_the_model_is_asked_when_the_budget_is_used_up(
    limits, model
) -> None:
    limits.set(ORG, rules(monthly_budget_usd=10.0), {"": 10.0})

    response = as_org().post("/chat", json={"question": "hi"})

    assert response.status_code == 429
    assert "monthly budget" in response.json()["detail"] and "$" not in response.json()["detail"]
    assert model.asked == 0


def test_chat_goes_through_with_room_in_the_budget_and_under_a_soft_budget(limits, model) -> None:
    limits.set(ORG, rules(monthly_budget_usd=10.0), {"": 9.0})
    assert "event: done" in as_org().post("/chat", json={"question": "hi"}).text

    limits.set(ORG, rules(monthly_budget_usd=10.0, budget_mode="soft"), {"": 500.0})
    assert "event: done" in as_org().post("/chat", json={"question": "hi"}).text


def test_chat_outside_a_workspace_is_held_to_the_everything_else_share(limits, model) -> None:
    limits.set(ORG, rules(monthly_budget_usd=100.0, shares={"": 5.0}), {"": 5.0})

    response = as_org().post("/chat", json={"question": "hi"})

    assert response.status_code == 429 and "outside a workspace" in response.json()["detail"]


def test_another_organizations_limits_never_reach_this_one(limits, model) -> None:
    limits.set("org_other", rules(monthly_budget_usd=0.0))

    assert "event: done" in as_org(ORG).post("/chat", json={"question": "hi"}).text
    assert as_org("org_other").post("/chat", json={"question": "hi"}).status_code == 429


def test_chat_with_a_model_the_organization_may_not_use_is_a_422_and_asks_nothing(
    limits, model
) -> None:
    limits.set(ORG, rules(allowed_models=("haiku",)))

    response = as_org().post("/chat", json={"question": "hi", "model": "luna"})

    assert response.status_code == 422 and model.asked == 0


def test_chat_with_no_model_named_uses_the_first_allowed_one(limits) -> None:
    seen = []

    class Recording(Spy):
        def __init__(self) -> None:
            super().__init__()
            create = self.chat.completions.create
            self.chat.completions.create = lambda **kw: (seen.append(kw["model"]), create(**kw))[1]

    app.dependency_overrides[ollama_client_dependency] = lambda: Recording()
    app.dependency_overrides[settings_dependency] = lambda: PLATFORM
    limits.set(ORG, rules(allowed_models=("haiku",)))

    assert "event: done" in as_org().post("/chat", json={"question": "hi"}).text
    assert seen == ["haiku"]  # the platform default (luna) is not this organization's


# ── the picker's list ────────────────────────────────────────────────────────


@pytest.fixture
def member(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides[current_user] = lambda: AuthenticatedUser("u1", ORG, "member")
    app.dependency_overrides[settings_dependency] = lambda: PLATFORM


def test_the_picker_lists_only_the_models_the_organization_may_use(limits, member) -> None:
    assert as_org().get("/chat/models").json() == {"default": "luna", "models": ["haiku", "luna"], "labels": {}, "web_search": []}

    limits.set(ORG, rules(allowed_models=("haiku",)))

    assert as_org().get("/chat/models").json() == {"default": "haiku", "models": ["haiku"], "labels": {}, "web_search": []}


def test_an_organization_with_no_usable_model_gets_a_403_not_an_empty_picker(
    limits, member
) -> None:
    limits.set(ORG, rules(allowed_models=("gpt-9",)))

    assert as_org().get("/chat/models").status_code == 403


# ── the other model routes ───────────────────────────────────────────────────


def test_the_prompt_lab_is_refused_before_the_model_is_asked(limits, tmp_path) -> None:
    from ai_engineer_lab.api import prompt_lab_routes as lab

    limits.set(ORG, rules(monthly_budget_usd=1.0), {"": 1.0})
    asked = []
    llm = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: asked.append(kw)))
    )
    request = SimpleNamespace(
        state=SimpleNamespace(tenant_id=ORG, user_id="alice", request_id="r1")
    )
    body = lab.PromptRunRequest(prompt_name="summarize", variables={"text": "x", "style": "y"})

    with pytest.raises(HTTPException) as caught:
        lab.run_prompt_template(body, request, PLATFORM, llm, None)

    assert caught.value.status_code == 429 and asked == []


def test_a_workspace_question_is_held_to_that_workspaces_share_and_asks_nothing(limits) -> None:
    from test_document_routes import FakeTenantStore, MeteredClient

    from ai_engineer_lab.api import document_routes

    limits.set(ORG, rules(monthly_budget_usd=100.0, shares={"p1": 2.0}), {"p1": 2.0})
    client = MeteredClient()
    asked = []
    client.chat.completions.create = lambda **kw: asked.append(kw)
    request = SimpleNamespace(
        state=SimpleNamespace(
            auth_user={"email": "a@example.com"}, request_id="r1", user_id="u1", tenant_id=ORG
        )
    )

    def ask(project_id):
        return document_routes.answer_question(
            document_routes.RagQueryRequest(question="What?"),
            request,  # type: ignore[arg-type]
            ORG,
            FakeTenantStore(),  # type: ignore[arg-type]
            Settings(_env_file=None, auth_enabled=False, llm_model="m"),
            client,  # type: ignore[arg-type]
            None,
            AuthenticatedUser("u1", ORG, "member"),
            lambda opened: opened,
            project_id=project_id,
        )

    with pytest.raises(HTTPException) as caught:
        ask("p1")

    assert caught.value.status_code == 429 and "workspace" in caught.value.detail and asked == []


def test_the_picker_of_an_organization_with_no_list_follows_the_platform_default(
    limits, member
) -> None:
    limits.set_default_models(("haiku",))

    assert as_org().get("/chat/models").json() == {"default": "haiku", "models": ["haiku"], "labels": {}, "web_search": []}

    limits.set(ORG, rules(allowed_models=("haiku", "luna")))  # its own list wins over the default

    assert as_org().get("/chat/models").json() == {"default": "luna", "models": ["haiku", "luna"], "labels": {}, "web_search": []}
