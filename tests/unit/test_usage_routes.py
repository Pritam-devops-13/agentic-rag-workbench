"""GET /org/usage: an organization's administrators read its token use, and nobody else reads anything."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import ai_engineer_lab.api.dependencies as dependencies
from ai_engineer_lab.api import usage_routes
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import usage_ledger_dependency
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser

pytestmark = pytest.mark.unit

TODAY = date(2026, 11, 4)


def measures(calls=1, input_tokens=0, output_tokens=0, total_tokens=0, estimated_tokens=0) -> dict:
    return {
        "calls": calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "estimated_tokens": estimated_tokens,
    }


class FakeLedger:
    """What ``UsageLedger.summary`` answers, and which organization and days it was asked for."""

    def __init__(self) -> None:
        self.asked: list[tuple] = []

    def summary(self, tenant_id, first, last) -> dict:
        self.asked.append((tenant_id, first, last))
        return {
            "totals": measures(calls=3, input_tokens=2100, output_tokens=450, total_tokens=2550),
            "by_day": [
                {"day": date(2026, 11, 2), **measures(total_tokens=1000)},
                {"day": date(2026, 11, 4), **measures(total_tokens=1550)},
            ],
            "by_model": [
                {"model": "luna", **measures(total_tokens=2000)},
                {"model": "haiku", **measures(total_tokens=550)},
            ],
            "by_workspace": [
                {"project_id": "p1", **measures(total_tokens=1800)},
                {"project_id": "", **measures(total_tokens=750)},
            ],
            "by_user": [
                {"user_id": "alice", **measures(total_tokens=2000)},
                {"user_id": "bob", **measures(total_tokens=550)},
            ],
            "by_workspace_user": [
                {"project_id": "p1", "user_id": "alice", **measures(total_tokens=1800)},
                {"project_id": "", "user_id": "alice", **measures(total_tokens=200)},
                {"project_id": "", "user_id": "bob", **measures(total_tokens=550)},
            ],
        }


@pytest.fixture
def ledger() -> FakeLedger:
    return FakeLedger()


@pytest.fixture
def as_role(ledger, monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    monkeypatch.setattr(usage_routes, "_today", lambda: TODAY)

    def use(role: str, tenant: str = "org_a") -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
            user_id="u1", tenant_id=tenant, role=role
        )
        app.dependency_overrides[usage_ledger_dependency] = lambda: ledger
        return TestClient(app, raise_server_exceptions=False)

    yield use
    app.dependency_overrides.clear()


def test_an_administrator_reads_the_organizations_use_per_model_workspace_and_person(
    as_role, ledger
) -> None:
    response = as_role("admin").get("/org/usage")

    assert response.status_code == 200
    body = response.json()
    assert body["period"] == "month" and (body["first"], body["last"]) == (
        "2026-11-01",
        "2026-11-04",
    )
    assert body["totals"]["total_tokens"] == 2550
    assert [(m["model"], m["total_tokens"]) for m in body["by_model"]] == [
        ("luna", 2000),
        ("haiku", 550),
    ]
    assert [u["user_id"] for u in body["by_user"]] == ["alice", "bob"]
    assert len(body["by_workspace_user"]) == 3
    assert ledger.asked == [("org_a", date(2026, 11, 1), TODAY)]


def test_spend_in_no_workspace_is_null_not_an_empty_name(as_role) -> None:
    body = as_role("admin").get("/org/usage").json()

    assert [w["project_id"] for w in body["by_workspace"]] == ["p1", None]
    assert {(r["project_id"], r["user_id"]) for r in body["by_workspace_user"]} == {
        ("p1", "alice"),
        (None, "alice"),
        (None, "bob"),
    }


def test_every_day_of_the_period_is_listed_and_a_quiet_one_is_zero(as_role) -> None:
    days = as_role("admin").get("/org/usage").json()["by_day"]

    assert [d["day"] for d in days] == ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"]
    assert [d["total_tokens"] for d in days] == [0, 1000, 0, 1550]


@pytest.mark.parametrize(
    "period,first",
    [("today", "2026-11-04"), ("7d", "2026-10-29"), ("30d", "2026-10-06"), ("month", "2026-11-01")],
)
def test_the_period_sets_the_days_asked_for_and_ends_today(as_role, ledger, period, first) -> None:
    body = as_role("admin").get("/org/usage", params={"period": period}).json()

    assert (body["first"], body["last"]) == (first, "2026-11-04")
    assert ledger.asked[-1][1:] == (date.fromisoformat(first), TODAY)


def test_an_unknown_period_is_a_422(as_role) -> None:
    assert as_role("admin").get("/org/usage", params={"period": "forever"}).status_code == 422


def test_the_organization_is_the_callers_never_a_parameter(as_role, ledger) -> None:
    as_role("admin", tenant="org_b").get(
        "/org/usage", params={"tenant_id": "org_a", "tenant": "org_a"}
    )

    assert [asked[0] for asked in ledger.asked] == ["org_b"]


def test_a_member_cannot_read_it(as_role, ledger) -> None:
    assert as_role("member").get("/org/usage").status_code == 403
    assert ledger.asked == []  # refused before the ledger was asked


def test_a_platform_session_cannot_read_an_organizations_page(as_role, ledger, monkeypatch) -> None:
    from ai_engineer_lab.authz import platform as platform_module

    values = SimpleNamespace(platform_org_id="org_platform", platform_supervisors=["u1"])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)

    assert as_role("admin", tenant="org_platform").get("/org/usage").status_code == 403
    assert ledger.asked == []


def test_an_unreachable_database_is_a_503_with_a_retry_hint(monkeypatch) -> None:
    import psycopg

    @contextmanager
    def unreachable(settings=None, conn_string=None):
        raise psycopg.OperationalError("password=hunter2")
        yield  # pragma: no cover

    monkeypatch.setattr(dependencies, "pooled_usage_ledger", unreachable)
    generator = dependencies.usage_ledger_dependency(SimpleNamespace())

    with pytest.raises(HTTPException) as refused:
        next(generator)

    assert refused.value.status_code == 503 and refused.value.headers == {"Retry-After": "5"}
    assert "hunter2" not in str(refused.value.detail)


def test_an_organizations_own_page_never_carries_money(as_role, ledger) -> None:
    response = as_role("admin").get("/org/usage")

    assert response.status_code == 200
    assert (
        "cost" not in response.text and "unpriced" not in response.text
    )  # dollars are the supervisor's alone


def _with_models(settings_dependency, *names_and_ids: tuple[str, str]) -> None:
    """The deployment's models: each a gateway endpoint named for this app and the provider's own id."""
    from ai_engineer_lab.core.config import Settings

    settings = Settings(
        _env_file=None,
        llm_gateway_endpoints=[
            {"name": name, "provider": "openai", "model": model_id, "secret_env": {"api_key": "K"}}
            for name, model_id in names_and_ids
        ],
    )
    app.dependency_overrides[settings_dependency] = lambda: settings


def test_each_models_use_carries_what_its_provider_calls_it(as_role) -> None:
    from ai_engineer_lab.api.dependencies import settings_dependency

    client = as_role("admin")
    _with_models(settings_dependency, ("luna", "gpt-6-luna"))

    by_model = client.get("/org/usage").json()["by_model"]

    # haiku is in the ledger but no longer configured: shown by its name, never dropped
    assert [(m["model"], m["model_id"]) for m in by_model] == [("luna", "gpt-6-luna"), ("haiku", None)]
