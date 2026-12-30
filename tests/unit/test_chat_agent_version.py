"""POST /chat/agent with agent_version: try a staged version before promoting it (administrators only)."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser

pytestmark = pytest.mark.unit


class FakeSpan:
    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def set_inputs(self, inputs) -> None: ...

    def set_outputs(self, outputs) -> None: ...

    def set_attribute(self, key, value) -> None: ...


class Catalog:
    """Production is v1; ``staging`` is v2 for "billing" only; versions 1 to 3 exist."""

    def get(self, name, tenant_id=None):
        if name != "billing":
            raise KeyError(name)

    def get_version(self, name, number, tenant_id=None):
        if name != "billing" or number > 3:
            raise KeyError(name)
        return SimpleNamespace(version=number)

    def get_alias(self, name, alias, tenant_id=None):
        if name != "billing" or alias != "staging":
            raise KeyError(name)
        return SimpleNamespace(version=2)


@pytest.fixture
def api(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    monkeypatch.setattr(
        routes_module,
        "route_agent_model",
        lambda question, **kw: {
            "task_type": "general",
            "selected_model": "m",
            "routing_model": None,
            "routing_source": "rule",
            "routing_reason": "r",
            "routing_tokens": 0,
        },
    )

    @contextmanager
    def org_experiment(settings, tenant_id, name):
        yield None, "exp-1"

    monkeypatch.setattr(routes_module, "org_experiment", org_experiment)
    monkeypatch.setattr(routes_module.mlflow, "start_span", lambda **kw: FakeSpan())
    trace_updates: list[dict] = []
    monkeypatch.setattr(routes_module.mlflow, "update_current_trace", lambda **kw: trace_updates.append(kw))
    monkeypatch.setattr(routes_module, "get_catalog", lambda: Catalog())
    calls: list[dict] = []
    prompt_versions: dict[str, str] = {"agent_step": "v2", "agent_supervisor_select": "v1"}

    def fake_supervisor(question, **kwargs):
        calls.append(kwargs)
        version = kwargs.get("agent_version") or 1
        return {
            "final_answer": "ok",
            "trace": [],
            "chain": [kwargs["requested_agent"]],
            "agent_versions": {kwargs["requested_agent"]: version},
            "prompt_versions": prompt_versions,
            "total_tokens": 0,
        }

    monkeypatch.setattr(routes_module, "run_supervisor", fake_supervisor)

    def as_role(role: str) -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
            user_id="u1", tenant_id="org_test", role=role
        )
        return TestClient(app, raise_server_exceptions=False)

    yield SimpleNamespace(as_role=as_role, calls=calls, trace_updates=trace_updates, prompt_versions=prompt_versions)
    app.dependency_overrides.clear()


def ask(client: TestClient, **fields):
    return client.post("/chat/agent", json={"question": "hi", "agent": "billing", **fields})


def test_an_administrator_runs_the_staged_version_and_the_response_says_which_ran(api) -> None:
    response = ask(api.as_role("admin"), agent_version="staging")

    assert response.status_code == 200
    assert response.json()["agent_versions"] == {"billing": 2}
    assert api.calls[0]["agent_version"] == 2


def test_an_administrator_can_run_any_existing_version_by_number(api) -> None:
    response = ask(api.as_role("admin"), agent_version="3")

    assert response.json()["agent_versions"] == {"billing": 3}
    assert api.calls[0]["agent_version"] == 3


def test_production_is_the_default_and_pins_nothing(api) -> None:
    client = api.as_role("admin")

    for fields in ({}, {"agent_version": "production"}):
        assert ask(client, **fields).status_code == 200

    assert [c["agent_version"] for c in api.calls] == [None, None]


def test_a_member_may_run_production_but_not_an_unreleased_version(api) -> None:
    member = api.as_role("member")

    assert ask(member).status_code == 200
    assert ask(member, agent_version="production").status_code == 200
    assert ask(member, agent_version="staging").status_code == 403
    assert ask(member, agent_version="2").status_code == 403
    assert len(api.calls) == 2  # the refused ones never reached the model


def test_a_version_that_does_not_exist_is_a_404_before_any_model_is_asked(api) -> None:
    admin = api.as_role("admin")

    assert ask(admin, agent_version="9").status_code == 404
    assert ask(admin, agent="unknown-agent", agent_version="staging").status_code == 404
    assert api.calls == []


def test_a_version_needs_a_named_registry_agent_and_a_well_formed_value(api) -> None:
    admin = api.as_role("admin")

    assert ask(admin, agent="agent", agent_version="staging").status_code == 422
    assert ask(admin, agent="auto", agent_version="2").status_code == 422
    for bad in ("latest", "0", "-1", "2.5", "staging; drop"):
        assert ask(admin, agent_version=bad).status_code == 422, bad
    assert api.calls == []


def test_the_trace_says_which_stage_prompt_versions_made_the_answer(api) -> None:
    assert ask(api.as_role("member")).status_code == 200

    stage_tags = [update["tags"] for update in api.trace_updates if any(key.startswith("prompt.") for key in update.get("tags", {}))]
    assert stage_tags == [{"prompt.agent_step": "v2", "prompt.agent_supervisor_select": "v1"}]


def test_a_run_that_used_no_registry_prompts_adds_no_stage_tags(api) -> None:
    api.prompt_versions.clear()

    ask(api.as_role("member"))

    assert not any(key.startswith("prompt.") for update in api.trace_updates for key in update.get("tags", {}))


def test_the_response_names_the_stage_prompt_versions_the_answer_was_made_with(api) -> None:
    body = ask(api.as_role("member")).json()

    assert body["prompt_versions"] == {"agent_step": "v2", "agent_supervisor_select": "v1"}


def test_a_run_that_used_no_registry_prompts_returns_none(api) -> None:
    api.prompt_versions.clear()

    assert ask(api.as_role("member")).json()["prompt_versions"] is None
