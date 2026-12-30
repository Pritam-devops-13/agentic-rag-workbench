"""The daily token budget covers every route where a signed-in user makes the model spend tokens."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api import prompt_lab_routes as prompt_lab
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.middleware import RATE_LIMITED_PATHS
from ai_engineer_lab.api.rate_limit import BudgetDecision, record_tokens
from ai_engineer_lab.authz import AuthenticatedUser

pytestmark = pytest.mark.unit


def model_calling_paths() -> set[str]:
    """Every POST route of the app that makes the model spend tokens, found from the app itself: a route is one when it
    needs one of the authorization actions that mean "ask a model". (The set this test used to compare with was a copy
    of the one it was testing, so it could never notice a route that was missing from both. /chat/agent/stream was.)"""
    from fastapi.routing import APIRoute

    from ai_engineer_lab.api.authz_deps import AUTHZ_ACTION_ATTR
    from ai_engineer_lab.authz import Action

    model_actions = {
        Action.CHAT_CREATE,
        Action.AGENT_RUN,
        Action.PROMPT_RUN,
        Action.DOCUMENT_QUERY,
    }

    def actions(dependant) -> set:
        found = set()
        for dependency in dependant.dependencies:
            action = getattr(dependency.call, AUTHZ_ACTION_ATTR, None)
            if action is not None:
                found.add(action)
            found |= actions(dependency)
        return found

    return {
        route.path
        for route in app.routes
        if isinstance(route, APIRoute)
        and "POST" in route.methods
        and actions(route.dependant) & model_actions
    }


MODEL_CALLING_PATHS = model_calling_paths()


class Tracker:
    def __init__(self, *, allowed: bool = True, fail: bool = False) -> None:
        self.recorded: list[tuple[str, int]] = []
        self._allowed, self._fail = allowed, fail

    def is_over_budget(self, user_id):
        return BudgetDecision(self._allowed, 123, 100, 0 if self._allowed else 3600)

    def admit(self, user_id, token):
        return self.is_over_budget(user_id)

    def release(self, user_id, token, tenant_id=None):
        pass

    def record_usage(self, user_id, tokens):
        if self._fail:
            raise ConnectionError("redis went away")
        self.recorded.append((user_id, tokens))
        return tokens


@pytest.fixture
def client(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    import ai_engineer_lab.authentication.middleware as auth_middleware

    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides.clear()
    app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
        user_id="alice", tenant_id="org_test", role="admin"
    )
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def test_the_walk_finds_the_routes_it_is_meant_to_guard() -> None:
    assert {"/chat", "/chat/agent", "/prompt-lab/run", "/rag/query"} <= MODEL_CALLING_PATHS


def test_every_model_calling_route_is_budgeted() -> None:
    assert MODEL_CALLING_PATHS - RATE_LIMITED_PATHS == set()


def test_the_agent_stream_is_budgeted() -> None:
    # The route a person uses for the agent screen: it spends exactly what /chat/agent does.
    assert "/chat/agent/stream" in RATE_LIMITED_PATHS


def test_no_route_that_is_budgeted_has_been_removed_from_the_app() -> None:
    assert RATE_LIMITED_PATHS - MODEL_CALLING_PATHS == set()


@pytest.mark.parametrize("path", sorted(MODEL_CALLING_PATHS))
def test_a_user_over_budget_is_refused_before_the_model_is_asked(client, monkeypatch, path) -> None:
    import ai_engineer_lab.api.middleware as middleware

    @contextmanager
    def over_budget(*args, **kwargs):
        yield Tracker(allowed=False)

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", over_budget)

    response = client.post(path, json={"question": "hi"})

    assert response.status_code == 429
    assert response.json()["detail"] == "daily token budget exceeded"
    assert response.headers["Retry-After"] == "3600"


# ── recording ────────────────────────────────────────────────────────────────


def test_record_tokens_spends_the_budget_and_logs_the_event(monkeypatch) -> None:
    import ai_engineer_lab.api.rate_limit as rate_limit

    logged = []
    monkeypatch.setattr(rate_limit, "log_usage_event", lambda *args: logged.append(args))
    tracker = Tracker()

    record_tokens(tracker, "alice", 42, "req-1")

    assert tracker.recorded == [("alice", 42)]
    assert logged == [("alice", 42, "req-1")]


def test_nothing_is_recorded_for_zero_tokens(monkeypatch) -> None:
    import ai_engineer_lab.api.rate_limit as rate_limit

    monkeypatch.setattr(rate_limit, "log_usage_event", lambda *a: pytest.fail("no event for 0"))
    tracker = Tracker()

    record_tokens(tracker, "alice", 0, "req-1")

    assert tracker.recorded == []


def test_a_redis_failure_never_turns_a_finished_answer_into_an_error(monkeypatch) -> None:
    import ai_engineer_lab.api.rate_limit as rate_limit

    logged = []
    monkeypatch.setattr(rate_limit, "log_usage_event", lambda *args: logged.append(args))

    record_tokens(Tracker(fail=True), "alice", 42, "req-1")  # must not raise

    assert logged  # the usage is still logged


def test_without_a_tracker_the_event_is_still_logged(monkeypatch) -> None:
    import ai_engineer_lab.api.rate_limit as rate_limit

    logged = []
    monkeypatch.setattr(rate_limit, "log_usage_event", lambda *args: logged.append(args))

    record_tokens(None, "alice", 5, "req-1")

    assert logged == [("alice", 5, "req-1")]


def test_the_agent_spends_its_whole_token_total(client, monkeypatch) -> None:
    import ai_engineer_lab.api.dependencies as dependencies
    import ai_engineer_lab.api.routes as routes_module

    tracker = Tracker()
    app.dependency_overrides[dependencies.budget_tracker_dependency] = lambda: tracker
    monkeypatch.setitem(
        routes_module.AGENT_RUNNERS, "agent", lambda q, **kw: {"total_tokens": 100}
    )
    monkeypatch.setattr(
        routes_module,
        "route_agent_model",
        lambda *a, **k: {
            "task_type": "general",
            "selected_model": "m",
            "routing_model": None,
            "routing_source": "rule",
            "routing_reason": "r",
            "routing_tokens": 8,
        },
    )

    response = client.post("/chat/agent", json={"question": "hi"})

    assert response.status_code == 200
    assert tracker.recorded == [("dev-user", 108)]  # the agent's 100 plus the 8 spent choosing a model


def test_prompt_lab_spends_the_model_reported_total(client, monkeypatch) -> None:
    import ai_engineer_lab.api.dependencies as dependencies

    tracker = Tracker()
    app.dependency_overrides[dependencies.budget_tracker_dependency] = lambda: tracker
    app.dependency_overrides[dependencies.settings_dependency] = lambda: SimpleNamespace(
        llm_model="m", llm_endpoints=(), mlflow_tracking_uri="x"
    )

    class LLM:
        chat = SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kw: SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="a"))],
                    usage=SimpleNamespace(total_tokens=64),
                )
            )
        )

    app.dependency_overrides[dependencies.llm_client_dependency] = lambda: LLM()
    from contextlib import contextmanager as cm

    @cm
    def no_experiment(settings, tenant_id, name):
        yield None, "e"

    monkeypatch.setattr(prompt_lab, "org_experiment", no_experiment)
    monkeypatch.setattr(prompt_lab, "_record_run", lambda *a, **k: "run")

    response = client.post(
        "/prompt-lab/run",
        json={"prompt_name": "summarize", "variables": {"text": "t", "style": "s"}},
    )

    assert response.status_code == 200
    assert tracker.recorded == [("dev-user", 64)]
