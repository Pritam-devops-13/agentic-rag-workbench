"""An unavailable experiment answers 503 with a reference, never the internal reason."""

from __future__ import annotations

import pytest
from ai_engineer_lab.api.errors import experiment_unavailable_handler
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError

pytestmark = pytest.mark.unit


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.add_exception_handler(ExperimentUnavailableError, experiment_unavailable_handler)

    @app.middleware("http")
    async def give_a_request_id(request, call_next):
        request.state.request_id = "req-42"
        return await call_next(request)

    @app.get("/deleted")
    def deleted() -> None:
        raise ExperimentUnavailableError("experiment 'experiment-rag' exists but is deleted")

    @app.get("/other")
    def other() -> None:
        raise ValueError("unrelated")

    return TestClient(app, raise_server_exceptions=False)


def test_a_deleted_experiment_is_a_503_with_a_reference(client) -> None:
    response = client.get("/deleted")

    assert response.status_code == 503
    assert "req-42" in response.json()["detail"]


def test_the_internal_reason_is_not_sent_to_the_client(client) -> None:
    body = client.get("/deleted").text

    for internal in ("experiment-rag", "deleted", "MLflow"):
        assert internal not in body


def test_other_errors_are_not_affected(client) -> None:
    assert client.get("/other").status_code == 500


def test_the_real_app_registers_the_handler() -> None:
    from ai_engineer_lab.api.main import app

    assert app.exception_handlers[ExperimentUnavailableError] is experiment_unavailable_handler
