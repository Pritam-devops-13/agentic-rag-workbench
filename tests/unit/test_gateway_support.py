"""Support changes that make the API safe to run behind a gateway on 2 replicas."""

from __future__ import annotations

import re
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INTERNAL_ERROR, RESOURCE_ALREADY_EXISTS

import ai_engineer_lab.api.middleware as middleware
import ai_engineer_lab.api.schema_warmup as warmup
import ai_engineer_lab.authentication.middleware as auth_middleware
from ai_engineer_lab.api.main import app
from ai_engineer_lab.clients.http_errors import error_detail
from ai_engineer_lab.tracking import workspaces

pytestmark = pytest.mark.unit

UUID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@pytest.fixture
def client(monkeypatch) -> TestClient:
    """A client whose middlewares see auth as enabled, independent of the developer's .env.

    Auth being *on* is the interesting case for probes: /livez must stay
    reachable without a session.
    """
    on = lambda: SimpleNamespace(  # noqa: E731
        auth_enabled=True, environment="local", api_instance_name="api-test"
    )
    monkeypatch.setattr(middleware, "get_settings", on)
    monkeypatch.setattr(auth_middleware, "get_settings", on)
    app.dependency_overrides.clear()
    yield TestClient(app)
    app.dependency_overrides.clear()


# ── /livez ───────────────────────────────────────────────────────────────────


def test_livez_is_public_and_cheap(client, monkeypatch) -> None:
    import ai_engineer_lab.api.routes as routes

    def must_not_be_called(*args, **kwargs):
        raise AssertionError("/livez must not touch MLflow")

    monkeypatch.setattr(routes.mlflow, "search_experiments", must_not_be_called)

    response = client.get("/livez")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_livez_is_not_written_to_the_request_log(client, monkeypatch) -> None:
    logged: list[dict] = []
    monkeypatch.setattr(middleware, "log_request", lambda **fields: logged.append(fields))

    client.get("/livez")

    assert logged == []


def test_other_routes_are_still_logged(client, monkeypatch) -> None:
    logged: list[dict] = []
    monkeypatch.setattr(middleware, "log_request", lambda **fields: logged.append(fields))

    client.get("/health")  # exempt from auth, and not one of the unlogged probe paths

    assert [entry["path"] for entry in logged] == ["/health"]


# ── request id passthrough ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "inbound", ["req-12345678", "a" * 64, "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"]
)
def test_valid_inbound_request_id_is_honoured_and_echoed(client, inbound) -> None:
    response = client.get("/livez", headers={"X-Request-Id": inbound})
    assert response.headers["x-request-id"] == inbound


@pytest.mark.parametrize(
    "inbound",
    [
        "short",  # under 8 chars
        "a" * 65,  # over 64 chars
        "has space inside",
        "semi;colon;inject",
    ],
)
def test_unsafe_inbound_request_id_is_replaced(client, inbound) -> None:
    response = client.get("/livez", headers={"X-Request-Id": inbound})
    assert UUID_PATTERN.match(response.headers["x-request-id"])


def test_missing_request_id_gets_a_fresh_uuid(client) -> None:
    first = client.get("/livez").headers["x-request-id"]
    second = client.get("/livez").headers["x-request-id"]
    assert UUID_PATTERN.match(first)
    assert first != second


def test_resolve_request_id_rejects_log_injection_values() -> None:
    assert (
        middleware.resolve_request_id("good-id-1234\nfake-log-line")
        != "good-id-1234\nfake-log-line"
    )
    assert middleware.resolve_request_id("id-1234567\r") != "id-1234567\r"
    assert middleware.resolve_request_id(None) != middleware.resolve_request_id(None)
    # httpx cannot even send a non-ASCII header value, but a raw client can.
    assert middleware.resolve_request_id("unicode-éééé") != "unicode-éééé"


# ── replica identification ───────────────────────────────────────────────────


def test_responses_name_the_replica_that_served_them(client) -> None:
    assert client.get("/livez").headers["x-served-by"] == "api-test"


def test_no_served_by_header_when_the_replica_is_unnamed(client, monkeypatch) -> None:
    unnamed = lambda: SimpleNamespace(  # noqa: E731
        auth_enabled=True, environment="local", api_instance_name=None
    )
    monkeypatch.setattr(middleware, "get_settings", unnamed)

    assert "x-served-by" not in client.get("/livez").headers


# ── readable errors for non-JSON gateway responses ───────────────────────────


def test_error_detail_prefers_the_api_detail_field() -> None:
    assert error_detail(httpx.Response(429, json={"detail": "daily token budget exceeded"})) == (
        "daily token budget exceeded"
    )


def test_error_detail_understands_a_gateway_json_shape() -> None:
    assert error_detail(httpx.Response(503, json={"error_msg": "upstream unavailable"})) == (
        "upstream unavailable"
    )


def test_error_detail_flattens_validation_error_lists() -> None:
    text = error_detail(httpx.Response(422, json={"detail": [{"loc": ["body", "question"]}]}))
    assert "question" in text


def test_error_detail_reads_a_guardrail_refusal_as_a_sentence_not_as_json() -> None:
    refusal = {
        "blocked": True,
        "reason": "prompt_injection",
        "message": "I can't help with that request.",
        "explanation": "matched 1 injection pattern(s)",
    }

    assert error_detail(httpx.Response(422, json={"detail": refusal})) == (
        "I can't help with that request. (matched 1 injection pattern(s))"
    )
    assert error_detail(httpx.Response(422, json={"detail": {"message": "No."}})) == "No."


def test_error_detail_never_shows_an_html_error_page() -> None:
    html = "<html><body><h1>502 Bad Gateway</h1></body></html>"
    assert error_detail(httpx.Response(502, text=html)) == "HTTP 502 Bad Gateway"


def test_error_detail_handles_empty_and_plain_text_bodies() -> None:
    assert error_detail(httpx.Response(504)) == "HTTP 504 Gateway Timeout"
    assert (
        error_detail(httpx.Response(413, text="Request Entity Too Large"))
        == "Request Entity Too Large"
    )
    assert len(error_detail(httpx.Response(500, text="x" * 5000))) <= 200


# ── experiment creation across replicas ──────────────────────────────────────


def _patch_experiments(monkeypatch, lookups, create):
    remaining = list(lookups)
    monkeypatch.setattr(workspaces.mlflow, "get_experiment_by_name", lambda name: remaining.pop(0))
    monkeypatch.setattr(workspaces.mlflow, "create_experiment", create)


def test_experiment_created_by_another_replica_is_reused(monkeypatch) -> None:
    def lost_the_race(name):
        raise MlflowException("already exists", error_code=RESOURCE_ALREADY_EXISTS)

    _patch_experiments(monkeypatch, [None, SimpleNamespace(experiment_id="42")], lost_the_race)

    assert workspaces.workspace_experiment_id("document-rag") == "42"


def test_existing_experiment_is_returned_without_creating(monkeypatch) -> None:
    def never(name):
        raise AssertionError("must not create")

    _patch_experiments(monkeypatch, [SimpleNamespace(experiment_id="7")], never)

    assert workspaces.workspace_experiment_id("document-rag") == "7"


def test_new_experiment_is_created(monkeypatch) -> None:
    _patch_experiments(monkeypatch, [None], lambda name: "99")
    assert workspaces.workspace_experiment_id("document-rag") == "99"


def test_other_mlflow_errors_still_propagate(monkeypatch) -> None:
    def broken(name):
        raise MlflowException("database down", error_code=INTERNAL_ERROR)

    _patch_experiments(monkeypatch, [None], broken)

    with pytest.raises(MlflowException, match="database down"):
        workspaces.workspace_experiment_id("document-rag")


def test_an_already_exists_error_with_no_experiment_to_reuse_is_not_swallowed(monkeypatch) -> None:
    def lost_the_race(name):
        raise MlflowException("already exists", error_code=RESOURCE_ALREADY_EXISTS)

    _patch_experiments(monkeypatch, [None, None], lost_the_race)

    with pytest.raises(MlflowException):
        workspaces.workspace_experiment_id("document-rag")


def _experiment(experiment_id: str, stage: str = "active") -> SimpleNamespace:
    return SimpleNamespace(experiment_id=experiment_id, lifecycle_stage=stage)


def test_a_deleted_experiment_is_restored_and_reused(monkeypatch) -> None:
    restored: list[str] = []
    monkeypatch.setattr(workspaces.mlflow, "restore_experiment", restored.append, raising=False)
    _patch_experiments(monkeypatch, [_experiment("5", "deleted")], lambda name: "never")

    assert workspaces.workspace_experiment_id("experiment-chat") == "5"
    assert restored == ["5"]


def test_a_deleted_experiment_found_after_losing_the_creation_race_is_restored(monkeypatch) -> None:
    restored: list[str] = []
    monkeypatch.setattr(workspaces.mlflow, "restore_experiment", restored.append, raising=False)

    def lost_the_race(name):
        raise MlflowException("already exists", error_code=RESOURCE_ALREADY_EXISTS)

    _patch_experiments(monkeypatch, [None, _experiment("5", "deleted")], lost_the_race)

    assert workspaces.workspace_experiment_id("experiment-chat") == "5"
    assert restored == ["5"]


def test_an_active_experiment_with_a_lifecycle_stage_is_returned(monkeypatch) -> None:
    _patch_experiments(monkeypatch, [_experiment("8")], lambda name: "never")
    assert workspaces.workspace_experiment_id("experiment-chat") == "8"


def test_a_read_only_lookup_never_creates_and_ignores_missing_or_deleted(monkeypatch) -> None:
    def never(name):
        raise AssertionError("a read must not create")

    _patch_experiments(monkeypatch, [None, _experiment("5", "deleted"), _experiment("8")], never)

    assert workspaces.find_experiment_id("experiment-chat") is None  # missing
    assert workspaces.find_experiment_id("experiment-chat") is None  # deleted
    assert workspaces.find_experiment_id("experiment-chat") == "8"  # active


# ── schema warm-up ───────────────────────────────────────────────────────────


class FakeLockConnection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params: tuple = ()):
        self.statements.append((sql, params))
        return self  # the warm-up reads the answer of pg_try_advisory_lock

    def fetchone(self):
        return (True,)  # the lock is free

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _install_fakes(monkeypatch, factories):
    lock = FakeLockConnection()
    monkeypatch.setattr(warmup.psycopg, "connect", lambda *a, **k: lock)
    monkeypatch.setattr(warmup, "_warmups", lambda: factories)
    return lock


def _store(name: str, calls: list[str], *, fail: bool = False):
    @contextmanager
    def factory():
        calls.append(name)
        if fail:
            raise RuntimeError("extension missing")
        yield object()

    return name, factory


def test_warmup_runs_every_store_between_lock_and_unlock(monkeypatch) -> None:
    calls: list[str] = []
    lock = _install_fakes(monkeypatch, [_store("a", calls), _store("b", calls)])

    failed = warmup.warm_up_schemas()

    assert failed == []
    assert calls == ["a", "b"]
    sql = [statement for statement, _ in lock.statements]
    assert "pg_try_advisory_lock" in sql[0]  # polled, never blocking
    assert "pg_advisory_unlock" in sql[-1]
    assert all(params == (warmup.WARMUP_LOCK_ID,) for _, params in lock.statements)


def test_warmup_keeps_going_after_one_store_fails_and_still_unlocks(monkeypatch) -> None:
    calls: list[str] = []
    lock = _install_fakes(
        monkeypatch,
        [_store("a", calls), _store("bad", calls, fail=True), _store("c", calls)],
    )

    failed = warmup.warm_up_schemas()

    assert failed == ["bad"]
    assert calls == ["a", "bad", "c"]
    assert "pg_advisory_unlock" in lock.statements[-1][0]


def test_warmup_never_raises_when_the_database_is_down(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(warmup.psycopg, "connect", refuse)

    assert warmup.warm_up_schemas() == ["database"]


def test_warmup_lock_id_does_not_collide_with_existing_setup_locks() -> None:
    # 714028691: auth store setup, 714028692: tenant store setup. Holding either
    # here while those run on another connection would deadlock.
    assert warmup.WARMUP_LOCK_ID not in {714028691, 714028692}


def test_startup_warmup_can_be_switched_off() -> None:
    from ai_engineer_lab.core.config import Settings

    assert (
        Settings(_env_file=None, schema_warmup_on_startup=False).schema_warmup_on_startup is False
    )
    assert Settings(_env_file=None).schema_warmup_on_startup is True
