"""POST /prompt-lab/run: a registered template, run once, recorded in the organization's experiment."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ai_engineer_lab.api import prompt_lab_routes as routes_module
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import llm_client_dependency, settings_dependency
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.tracking.experiments import EXPERIMENT_PROMPT_LAB
from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError

pytestmark = pytest.mark.unit

SETTINGS = SimpleNamespace(
    llm_model="gateway-default",
    llm_endpoints=("gateway-default", "gateway-large"),
    mlflow_tracking_uri="http://mlflow:5000",
)
BODY = {
    "prompt_name": "summarize",
    "variables": {"text": "Alice met Bob.", "style": "one sentence"},
}


class FakeLLM:
    def __init__(self, *, usage: object | None = SimpleNamespace(total_tokens=42)) -> None:
        self.calls: list[dict] = []
        self.usage = usage
        self.fail = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("upstream exploded: http://internal-host:5000/secret")
        message = SimpleNamespace(content="A short summary.")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=self.usage)


class FakeMlflow:
    """Stands in for the ``mlflow`` module as the route module sees it."""

    def __init__(self) -> None:
        self.runs: list[dict] = []

    @contextmanager
    def start_run(self, **kwargs):
        record = {"start": kwargs, "params": {}, "metrics": {}, "texts": {}}
        self.runs.append(record)
        yield SimpleNamespace(info=SimpleNamespace(run_id="run-123"))

    def log_params(self, params):
        self.runs[-1]["params"].update(params)

    def log_metrics(self, metrics):
        self.runs[-1]["metrics"].update(metrics)

    def log_text(self, text, artifact_file):
        self.runs[-1]["texts"][artifact_file] = text


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def tracking(monkeypatch) -> SimpleNamespace:
    """Replace MLflow and the per-organization experiment lookup; record how they were used."""
    fake_mlflow = FakeMlflow()
    entered: list[tuple[str | None, str]] = []
    state = SimpleNamespace(mlflow=fake_mlflow, entered=entered, unavailable=False)

    @contextmanager
    def fake_org_experiment(settings, tenant_id, name):
        entered.append((tenant_id, name))
        if state.unavailable:
            raise ExperimentUnavailableError(f"experiment {name!r} exists but is deleted")
        yield "org-workspace", "42"

    monkeypatch.setattr(routes_module, "mlflow", fake_mlflow)
    monkeypatch.setattr(routes_module, "org_experiment", fake_org_experiment)
    return state


@pytest.fixture
def client(llm, tracking, monkeypatch) -> TestClient:
    # The principal comes from dependency_overrides, so the session-verification middleware must
    # not depend on the developer's .env.
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides.clear()
    app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
        user_id="alice", tenant_id="org_test", role="member"
    )
    app.dependency_overrides[settings_dependency] = lambda: SETTINGS
    app.dependency_overrides[llm_client_dependency] = lambda: llm
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def test_runs_the_rendered_template_and_records_it(client, llm, tracking) -> None:
    response = client.post("/prompt-lab/run", json={**BODY, "run_name": "first try"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "A short summary."
    assert body["prompt_name"] == "summarize"
    assert body["model"] == "gateway-default"
    assert body["experiment"] == EXPERIMENT_PROMPT_LAB == "experiment-prompt-lab"
    assert body["total_tokens"] == 42  # the provider's count, not an estimate
    assert body["run_id"] == "run-123"
    assert "Alice met Bob." in body["rendered_prompt"]

    assert llm.calls == [
        {
            "model": "gateway-default",
            "messages": [{"role": "user", "content": body["rendered_prompt"]}],
        }
    ]
    (run,) = tracking.mlflow.runs
    assert run["start"]["experiment_id"] == "42"
    assert run["start"]["run_name"] == "first try"
    assert run["metrics"]["total_tokens"] == 42.0
    assert run["params"]["prompt_name"] == "summarize"
    assert set(run["texts"]) == {"prompt.txt", "response.txt"}


def test_the_experiment_is_checked_before_the_model_is_asked_and_again_to_record(
    client, tracking
) -> None:
    client.post("/prompt-lab/run", json=BODY)

    # No tenant without authentication (local development), so the default workspace is used.
    assert tracking.entered == [(None, EXPERIMENT_PROMPT_LAB), (None, EXPERIMENT_PROMPT_LAB)]


def test_a_deleted_experiment_stops_the_run_before_any_model_call(client, llm, tracking) -> None:
    tracking.unavailable = True

    response = client.post("/prompt-lab/run", json=BODY)

    assert response.status_code == 503
    assert response.json()["detail"].startswith("Experiment tracking is unavailable. Reference:")
    assert "deleted" not in response.text  # the reason stays in the log
    assert llm.calls == []
    assert tracking.mlflow.runs == []


def test_an_unknown_template_is_refused_without_a_model_call(client, llm) -> None:
    response = client.post("/prompt-lab/run", json={**BODY, "prompt_name": "no-such-prompt"})

    assert response.status_code == 404
    assert llm.calls == []


def test_a_template_that_cannot_be_rendered_is_a_422_without_a_model_call(client, llm, monkeypatch) -> None:
    from ai_engineer_lab.prompts.template import PromptTemplate

    hostile = PromptTemplate("summarize", "v9", "", "{{ ''.__class__.__mro__ }} {{ text }} {{ style }}")
    monkeypatch.setattr(routes_module.registry, "get", lambda name, version=None, tenant_id=None: hostile)

    response = client.post("/prompt-lab/run", json=BODY)

    assert response.status_code == 422
    assert "cannot be rendered" in response.json()["detail"]
    assert llm.calls == []


def test_a_listed_name_with_no_template_is_not_a_server_error(client, llm) -> None:
    # Unknown or unsupported prompt names are not exposed by the API.
    response = client.post("/prompt-lab/run", json={**BODY, "prompt_name": "persona_assistant"})

    assert response.status_code == 404
    assert llm.calls == []


@pytest.mark.parametrize(
    "name", ["../pyproject", "../../etc/passwd", "summarize/../qa", "/etc/passwd", "summarize_v1"]
)
def test_a_template_name_can_never_select_a_file_outside_the_registry(client, llm, name) -> None:
    response = client.post("/prompt-lab/run", json={**BODY, "prompt_name": name})

    assert response.status_code == 404
    assert llm.calls == []


def test_unknown_variables_are_refused(client, llm) -> None:
    response = client.post(
        "/prompt-lab/run", json={**BODY, "variables": {**BODY["variables"], "extra": "x"}}
    )

    assert response.status_code == 422
    assert "extra" in response.json()["detail"]
    assert llm.calls == []


@pytest.mark.parametrize(
    "variables", [{}, {"style": "brief"}, {"text": "", "style": "x"}, {"text": "   ", "style": "x"}]
)
def test_missing_or_blank_variables_are_refused(client, llm, variables) -> None:
    response = client.post("/prompt-lab/run", json={**BODY, "variables": variables})

    assert response.status_code == 422
    assert "text" in response.json()["detail"]
    assert llm.calls == []


def test_oversized_input_is_refused(client, llm) -> None:
    too_long = "x" * (routes_module.MAX_VARIABLE_CHARS + 1)
    too_many = {f"v{i}": "x" for i in range(routes_module.MAX_VARIABLES + 1)}

    assert (
        client.post(
            "/prompt-lab/run", json={**BODY, "variables": {"text": too_long, "style": "x"}}
        ).status_code
        == 422
    )
    assert client.post("/prompt-lab/run", json={**BODY, "variables": too_many}).status_code == 422
    assert llm.calls == []


def test_a_model_outside_the_configured_endpoints_is_refused(client, llm) -> None:
    refused = client.post("/prompt-lab/run", json={**BODY, "model": "somebody-elses-model"})
    allowed = client.post("/prompt-lab/run", json={**BODY, "model": "gateway-large"})

    assert refused.status_code == 422
    assert allowed.status_code == 200
    assert [call["model"] for call in llm.calls] == ["gateway-large"]


def test_a_failed_model_call_answers_with_a_reference_not_the_reason(client, llm, tracking) -> None:
    llm.fail = True

    response = client.post("/prompt-lab/run", json=BODY)

    assert response.status_code == 502
    assert response.json()["detail"].startswith("The model call failed. Reference:")
    assert "internal-host" not in response.text
    assert tracking.mlflow.runs == []  # nothing is recorded for a run that did not happen


def test_the_answer_is_still_returned_when_recording_fails(client, tracking, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise OSError("mlflow is down")

    monkeypatch.setattr(tracking.mlflow, "start_run", broken)

    response = client.post("/prompt-lab/run", json=BODY)

    assert response.status_code == 200
    assert response.json()["answer"] == "A short summary."
    assert response.json()["run_id"] is None


def test_a_response_without_usage_records_zero_tokens(client, llm, tracking) -> None:
    llm.usage = None

    response = client.post("/prompt-lab/run", json=BODY)

    assert response.json()["total_tokens"] == 0
    assert tracking.mlflow.runs[0]["metrics"]["total_tokens"] == 0.0


def test_stored_text_is_redacted_but_the_caller_gets_the_original(client, tracking) -> None:
    secret = "Contact alice@example.com about it."

    response = client.post(
        "/prompt-lab/run", json={**BODY, "variables": {"text": secret, "style": "brief"}}
    )

    assert "alice@example.com" in response.json()["rendered_prompt"]
    stored = tracking.mlflow.runs[0]["texts"]["prompt.txt"]
    assert "alice@example.com" not in stored
    assert "[REDACTED_" in stored


def test_the_run_is_recorded_in_the_callers_organization(tracking) -> None:
    run_id = routes_module._record_run(
        SETTINGS,
        "org_01ABC",
        run_name=None,
        prompt_name="summarize",
        prompt_version="v0",
        model="gateway-default",
        prompt="p",
        answer="a",
        latency_s=1.23456,
        total_tokens=7,
        request_id="req-1",
        user_id="alice",
    )

    assert run_id == "run-123"
    assert tracking.entered == [("org_01ABC", EXPERIMENT_PROMPT_LAB)]
    (run,) = tracking.mlflow.runs
    assert run["start"]["run_name"] == "summarize"  # defaults to the template name
    assert run["start"]["tags"]["user_id"] == "alice"
    assert run["metrics"]["latency_s"] == 1.235


def test_a_role_without_the_permission_is_refused_before_anything_runs(
    client, llm, tracking
) -> None:
    app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
        user_id="sam", tenant_id="org_test", role="student"
    )

    response = client.post("/prompt-lab/run", json=BODY)

    assert response.status_code == 403
    assert llm.calls == []
    assert tracking.entered == []


def run_directly(llm, tenant_id="org_test"):
    """Call the route function with the state the middleware sets for a signed-in person (the test client has none)."""
    request = SimpleNamespace(state=SimpleNamespace(tenant_id=tenant_id, user_id="alice", request_id="req-1"))
    return routes_module.run_prompt_template(
        routes_module.PromptRunRequest(**BODY), request, SETTINGS, llm, None
    )


def test_a_run_is_added_to_the_usage_ledger_with_the_providers_split(llm, tracking, usage_events) -> None:
    llm.usage = SimpleNamespace(prompt_tokens=30, completion_tokens=12, total_tokens=42)

    run_directly(llm)

    [event] = usage_events
    assert (event.tenant_id, event.user_id, event.source, event.model) == (
        "org_test", "alice", "prompt_lab", "gateway-default",
    )  # fmt: skip
    assert (event.input_tokens, event.output_tokens, event.total_tokens) == (30, 12, 42)
    assert event.project_id is None  # the prompt lab is not in a workspace
    assert event.cost_usd is None  # no price is configured for the model: unknown, not zero


def test_a_failed_model_call_adds_nothing_to_the_usage_ledger(llm, tracking, usage_events) -> None:
    llm.fail = True

    with pytest.raises(HTTPException):
        run_directly(llm)

    assert usage_events == []
