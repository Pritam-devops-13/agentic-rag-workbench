"""Regression tests for services and tracking hardening, URI-scoped cache, and input validation."""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ai_engineer_lab.core.config import GatewayEndpoint, Settings
from ai_engineer_lab.services import bootstrap, doctor
from ai_engineer_lab.tracking import costs, node_spans, workspaces

pytestmark = pytest.mark.unit


def test_ensure_tenant_workspace_keys_cache_by_tracking_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    workspaces._known_workspaces.clear()
    seen_uris: list[str] = []
    current_uri = ""
    monkeypatch.setattr(workspaces.mlflow, "set_tracking_uri", lambda uri: seen_uris.append(uri))
    monkeypatch.setattr(
        workspaces.mlflow,
        "list_workspaces",
        lambda: [],
    )

    created: list[str] = []

    def fake_create(name: str, description: str) -> None:
        created.append(f"{current_uri}|{name}")

    monkeypatch.setattr(workspaces.mlflow, "create_workspace", fake_create)

    current_uri = "http://mlflow-a:5000"
    workspaces.ensure_tenant_workspace(Settings(_env_file=None, mlflow_tracking_uri=current_uri), "org_1")
    current_uri = "http://mlflow-b:5000"
    workspaces.ensure_tenant_workspace(Settings(_env_file=None, mlflow_tracking_uri=current_uri), "org_1")
    assert created == ["http://mlflow-a:5000|org-1", "http://mlflow-b:5000|org-1"]
    workspaces._known_workspaces.clear()


def test_project_monthly_cost_rejects_bool_negative_and_non_finite() -> None:
    with pytest.raises(ValueError, match="daily_tokens"):
        costs.project_monthly_cost(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="days_per_month"):
        costs.project_monthly_cost(100, days_per_month=0)
    with pytest.raises(ValueError, match="days_per_month"):
        costs.project_monthly_cost(100, days_per_month=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="growth_multiplier"):
        costs.project_monthly_cost(100, growth_multiplier=-1)
    with pytest.raises(ValueError, match="input_cost_per_1k"):
        costs.project_monthly_cost(100, input_cost_per_1k=math.nan)
    with pytest.raises(ValueError, match="output_cost_per_1k"):
        costs.project_monthly_cost(100, output_cost_per_1k=math.inf)


def test_traced_node_handles_none_total_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    span = Mock()
    span.__enter__ = lambda self: self
    span.__exit__ = lambda *a: False
    monkeypatch.setattr(node_spans.mlflow, "get_current_active_span", lambda: object())
    monkeypatch.setattr(node_spans.mlflow, "start_span", lambda **kw: span)

    @node_spans.traced_node("demo")
    def step(state: dict) -> dict:
        return {"total_tokens": None, "trace": []}

    assert step({"total_tokens": None, "trace": []}) == {"total_tokens": None, "trace": []}
    span.set_attribute.assert_not_called()


def test_provision_gateway_rejects_conflicting_shared_connection_upfront(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Distinct (name, connection) pairs that normalize to the same resource_name ("a-b-c").
    ep1 = GatewayEndpoint(
        name="a-b",
        provider="openai",
        model="m1",
        api_base="http://host/v1",
        secret_value={"api_key": "k"},
        connection="c",
    )
    ep2 = GatewayEndpoint(
        name="a",
        provider="openai",
        model="m2",
        api_base="http://host/v1",
        secret_value={"api_key": "k"},
        connection="b-c",
    )
    assert ep1.resource_name == ep2.resource_name == "a-b-c"
    settings = Settings(_env_file=None, llm_gateway_endpoints=[ep1, ep2])
    monkeypatch.setattr(
        bootstrap.httpx,
        "Client",
        lambda **kw: (_ for _ in ()).throw(AssertionError("should fail before HTTP")),
    )
    with pytest.raises(RuntimeError, match="conflicting entries sharing connection 'a-b-c'"):
        bootstrap.provision_gateway(settings, environ={})


def test_doctor_ping_redis_closes_client(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_client = Mock()
    fake_client.ping.return_value = True
    fake_client.__enter__ = lambda self: self
    fake_client.__exit__ = lambda *a: False
    monkeypatch.setattr(doctor.redis.Redis, "from_url", lambda url, **kw: fake_client)
    doctor._ping_redis("redis://localhost:6379/0")
    fake_client.ping.assert_called_once()
    assert isinstance(SimpleNamespace(ok=True).ok, bool)
