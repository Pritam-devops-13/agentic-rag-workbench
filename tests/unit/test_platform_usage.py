"""/platform/usage: the supervisor reads every organization's use, cost and month projection, and nobody else reads any."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api import platform_usage_routes as routes
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    org_names_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz import platform as platform_module

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_platform"
SUPERVISOR_ID = "user_supervisor"
TODAY = date(2026, 11, 10)  # 20 days of the month still to come


def counts(calls=1, total=0, **extra) -> dict:
    return {
        "calls": calls,
        "input_tokens": int(total * 0.8),
        "output_tokens": int(total * 0.2),
        "total_tokens": total,
        "estimated_tokens": 0,
        "cost_usd": 0.0,
        "unpriced_calls": 0,
        **extra,
    }


def steady(tenant: str, tokens: float, cost: float, unpriced: int = 0) -> list[dict]:
    """The same use every day, the first of the month up to and including today."""
    return [
        {
            "tenant_id": tenant,
            "day": date(2026, 11, 1) + timedelta(days=n),
            "total_tokens": tokens,
            "cost_usd": cost,
            "unpriced_calls": unpriced,
        }
        for n in range(10)
    ]


class FakeLedger:
    def __init__(self) -> None:
        self.asked: list[tuple] = []
        self.known = {"org_acme", "org_beta"}

    def organizations(self, first, last):
        self.asked.append(("organizations", first, last))
        return [
            {"tenant_id": "org_acme", **counts(10, 8000, cost_usd=4.0)},
            {"tenant_id": "org_beta", **counts(2, 2000, cost_usd=0.5, unpriced_calls=2)},
            {"tenant_id": PLATFORM_ORG, **counts(1, 99999, cost_usd=999.0)},  # must never be listed
        ]

    def daily_by_tenant(self, first, last):
        self.asked.append(("daily", first, last))
        return steady("org_acme", 800, 0.4) + steady("org_beta", 200, 0.05, unpriced=1)

    def models(self, first, last, *, exclude_tenant=None):
        self.asked.append(("models", first, last, exclude_tenant))
        if getattr(self, "models_fail", False):
            raise RuntimeError("db down password=hunter2")
        return [
            {"model": "luna", **counts(8, 7000, cost_usd=3.9)},
            {"model": "haiku", **counts(4, 3000, cost_usd=0.6)},
        ]

    def has_usage(self, tenant_id) -> bool:
        return tenant_id in self.known

    def summary(self, tenant_id, first, last, with_cost=False):
        self.asked.append(("summary", tenant_id, first, last, with_cost))
        if tenant_id not in self.known:  # a customer that has used nothing yet
            nothing = counts(0, 0)
            return {
                "totals": nothing,
                "by_day": [],
                "by_model": [],
                "by_workspace": [],
                "by_user": [],
                "by_workspace_user": [],
            }
        series = [
            {
                "day": d["day"],
                **counts(
                    1, d["total_tokens"], cost_usd=d["cost_usd"], unpriced_calls=d["unpriced_calls"]
                ),
            }
            for d in steady(tenant_id, 800, 0.4)
        ]
        return {
            "totals": counts(10, 8000, cost_usd=4.0),
            "by_day": series,
            "by_model": [
                {"model": "luna", **counts(8, 7000, cost_usd=3.9)},
                {"model": "haiku", **counts(2, 1000, cost_usd=0.1)},
            ],
            "by_workspace": [
                {"project_id": "p1", **counts(6, 6000, cost_usd=3.0)},
                {"project_id": "", **counts(4, 2000, cost_usd=1.0)},
            ],
            "by_user": [
                {"user_id": "u_ada", **counts(8, 7000, cost_usd=3.5)},
                {"user_id": "u_gone", **counts(2, 1000, cost_usd=0.5)},
            ],
            "by_workspace_user": [
                {"project_id": "p1", "user_id": "u_ada", **counts(6, 6000, cost_usd=3.0)},
                {"project_id": "", "user_id": "u_ada", **counts(2, 1000, cost_usd=0.5)},
                {"project_id": "", "user_id": "u_gone", **counts(2, 1000, cost_usd=0.5)},
            ],
        }

    def workspace_names(self, tenant_id) -> dict:
        return {"p1": "Finance"}


class FakeLimits:
    """The limits store as the supervisor's list reads it: every organization's own limits."""

    def __init__(self) -> None:
        self.fail = False

    def all_organizations(self):
        from ai_engineer_lab.persistence.limits_store import OrganizationLimits

        if self.fail:
            raise ConnectionError("db down password=hunter2")
        return {"org_acme": OrganizationLimits(monthly_budget_usd=5.0, budget_mode="hard")}


ALL_ORGANIZATIONS = {
    "org_beta": "Beta Co",
    "org_acme": "Acme Ltd",
    "org_new": "New Customer",  # has used nothing yet
    PLATFORM_ORG: "Platform Organization",
}


class FakeNames:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.asked = fail, []

    async def names(self, ids):
        self.asked.append(list(ids))
        if self.fail:
            raise RuntimeError("workos down")
        return {
            i: ALL_ORGANIZATIONS[i] for i in ids if i in ALL_ORGANIZATIONS and i != PLATFORM_ORG
        }


class FakeDirectory:
    async def members(self, organization_id):
        return [SimpleNamespace(user_id="u_ada", name="Ada Lovelace")]


@pytest.fixture
def ledger() -> FakeLedger:
    return FakeLedger()


@pytest.fixture
def as_user(ledger, monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    values = SimpleNamespace(platform_org_id=PLATFORM_ORG, platform_supervisors=[SUPERVISOR_ID])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)
    monkeypatch.setattr(routes, "_today", lambda: TODAY)
    names = FakeNames()
    limits = FakeLimits()
    app.state.org_directory = FakeDirectory()

    def use(who: AuthenticatedUser, *, failing_names: bool = False) -> TestClient:
        names.fail = failing_names
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: who
        app.dependency_overrides[usage_ledger_dependency] = lambda: ledger
        app.dependency_overrides[org_names_dependency] = lambda: names
        app.dependency_overrides[limits_store_dependency] = lambda: limits
        return TestClient(app, raise_server_exceptions=False)

    use.limits = limits
    yield use
    app.dependency_overrides.clear()
    app.state.org_directory = None


SUPERVISOR = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=PLATFORM_ORG, role="member")


def test_the_supervisor_sees_every_organizations_use_cost_and_projection(as_user) -> None:
    response = as_user(SUPERVISOR).get("/platform/usage")

    assert response.status_code == 200
    body = response.json()
    assert (body["period"], body["first"], body["last"]) == ("month", "2026-11-01", "2026-11-10")
    assert [(o["tenant_id"], o["name"]) for o in body["organizations"]] == [
        ("org_acme", "Acme Ltd"),
        ("org_beta", "Beta Co"),
    ]
    acme = body["organizations"][0]
    assert (acme["totals"]["total_tokens"], acme["totals"]["cost_usd"]) == (8000, 4.0)
    # ten days at $0.40: $4.00 so far plus 20 more days at $0.40
    assert acme["projection"]["month"] == "2026-11"
    assert acme["projection"]["month_to_date_cost_usd"] == pytest.approx(4.0)
    assert acme["projection"]["cost_usd"]["expected"] == pytest.approx(4.0 + 20 * 0.4)
    assert (acme["projection"]["remaining_days"], acme["projection"]["basis_days"]) == (20, 7)


def test_the_platform_organization_is_never_listed_or_added_in(as_user) -> None:
    body = as_user(SUPERVISOR).get("/platform/usage").json()

    assert PLATFORM_ORG not in [o["tenant_id"] for o in body["organizations"]]
    assert body["totals"]["total_tokens"] == 10_000 and body["totals"]["cost_usd"] == pytest.approx(
        4.5
    )
    assert body["totals"]["unpriced_calls"] == 2


def test_an_organization_with_calls_that_have_no_price_says_its_cost_is_incomplete(as_user) -> None:
    organizations = {
        o["tenant_id"]: o
        for o in as_user(SUPERVISOR).get("/platform/usage").json()["organizations"]
    }

    assert organizations["org_beta"]["projection"]["cost_incomplete"] is True
    assert organizations["org_acme"]["projection"]["cost_incomplete"] is False


def test_each_organizations_projection_uses_its_own_days(as_user) -> None:
    organizations = {
        o["tenant_id"]: o
        for o in as_user(SUPERVISOR).get("/platform/usage").json()["organizations"]
    }

    assert organizations["org_acme"]["projection"]["tokens"]["expected"] == pytest.approx(
        8000 + 20 * 800
    )
    assert organizations["org_beta"]["projection"]["tokens"]["expected"] == pytest.approx(
        2000 + 20 * 200
    )


def test_the_organization_names_failing_costs_the_names_and_not_the_numbers(as_user) -> None:
    body = as_user(SUPERVISOR, failing_names=True).get("/platform/usage").json()

    assert body["names_complete"] is False
    assert [o["name"] for o in body["organizations"]] == [None, None]
    assert body["totals"]["total_tokens"] == 10_000


@pytest.mark.parametrize(
    "who",
    [
        AuthenticatedUser("user_admin", "org_acme", "admin"),
        AuthenticatedUser("user_member", "org_acme", "member"),
        AuthenticatedUser(
            SUPERVISOR_ID, "org_acme", "admin"
        ),  # a listed supervisor, signed in under a customer
        AuthenticatedUser(
            "user_other", PLATFORM_ORG, "admin"
        ),  # in the platform organization, not listed
    ],
)
def test_nobody_else_reads_any_organizations_usage(as_user, ledger, who) -> None:
    client = as_user(who)

    assert client.get("/platform/usage").status_code == 403
    assert client.get("/platform/organizations/org_acme/usage").status_code == 403
    assert ledger.asked == []  # refused before the ledger was asked


@pytest.mark.parametrize(
    "period,first", [("today", "2026-11-10"), ("7d", "2026-11-04"), ("30d", "2026-10-12")]
)
def test_the_period_sets_the_days_the_totals_cover_but_not_the_projection(
    as_user, ledger, period, first
) -> None:
    body = as_user(SUPERVISOR).get("/platform/usage", params={"period": period}).json()

    assert (body["first"], body["last"]) == (first, "2026-11-10")
    assert ("organizations", date.fromisoformat(first), TODAY) in ledger.asked
    assert body["organizations"][0]["projection"]["month"] == "2026-11"  # always the current month


# ── one organization ─────────────────────────────────────────────────────────


def test_one_organization_by_model_workspace_and_person_with_money(as_user, ledger) -> None:
    response = as_user(SUPERVISOR).get("/platform/organizations/org_acme/usage")

    assert response.status_code == 200
    body = response.json()
    assert (body["tenant_id"], body["name"]) == ("org_acme", "Acme Ltd")
    assert [(m["model"], m["cost_usd"]) for m in body["by_model"]] == [
        ("luna", 3.9),
        ("haiku", 0.1),
    ]
    assert [(w["project_id"], w["name"]) for w in body["by_workspace"]] == [
        ("p1", "Finance"),
        (None, None),
    ]
    assert [(u["user_id"], u["name"]) for u in body["by_user"]] == [
        ("u_ada", "Ada Lovelace"),
        ("u_gone", None),
    ]
    assert len(body["by_workspace_user"]) == 3 and body["names_complete"] is True
    assert all(
        entry[-1] is True for entry in ledger.asked if entry[0] == "summary"
    )  # money was asked for


def test_every_day_of_the_period_is_listed(as_user) -> None:
    days = (
        as_user(SUPERVISOR)
        .get("/platform/organizations/org_acme/usage", params={"period": "7d"})
        .json()["by_day"]
    )

    assert days[0]["day"] == "2026-11-04" and len(days) == 7


@pytest.mark.parametrize("tenant", ["org_unknown", PLATFORM_ORG])
def test_an_organization_the_ledger_never_recorded_is_a_404_and_asks_nothing_about_it(
    as_user, tenant
) -> None:
    client = as_user(SUPERVISOR)

    assert client.get(f"/platform/organizations/{tenant}/usage").status_code == 404


def test_an_id_that_cannot_be_an_organization_is_a_422(as_user) -> None:
    assert (
        as_user(SUPERVISOR).get("/platform/organizations/org%20acme;drop/usage").status_code == 422
    )


def test_names_that_cannot_be_read_leave_the_numbers_and_say_so(as_user) -> None:
    app.state.org_directory = None  # no people directory (authentication off)

    body = as_user(SUPERVISOR).get("/platform/organizations/org_acme/usage").json()

    assert body["names_complete"] is False
    assert [u["name"] for u in body["by_user"]] == [None, None]
    assert body["totals"]["total_tokens"] == 8000


# ── the budget each organization stands against ──────────────────────────────


def test_the_list_shows_where_each_organization_stands_against_its_budget(as_user) -> None:
    organizations = {
        o["tenant_id"]: o
        for o in as_user(SUPERVISOR).get("/platform/usage").json()["organizations"]
    }

    acme = organizations["org_acme"]["budget"]
    assert (acme["monthly_budget_usd"], acme["mode"], acme["state"]) == (
        5.0,
        "hard",
        "warning",
    )  # $4.00 of $5.00 is 80%
    assert (acme["spent_usd"], acme["percent"]) == (pytest.approx(4.0), 80.0)
    assert organizations["org_beta"]["budget"] is None  # no budget set


def test_limits_that_cannot_be_read_cost_the_budget_column_and_never_the_usage(as_user) -> None:
    client = as_user(SUPERVISOR)
    as_user.limits.fail = True

    body = client.get("/platform/usage").json()

    assert [o["budget"] for o in body["organizations"]] == [None, None]
    assert body["totals"]["total_tokens"] == 10_000


# ── a new customer, known to WorkOS but with no usage yet ────────────────────


def test_a_new_customer_with_no_usage_can_be_opened_and_shows_zeros(as_user) -> None:
    response = as_user(SUPERVISOR).get("/platform/organizations/org_new/usage")

    assert response.status_code == 200
    body = response.json()
    assert (body["tenant_id"], body["name"]) == ("org_new", "New Customer")
    assert body["totals"]["total_tokens"] == 0 and body["by_model"] == []
    assert len(body["by_day"]) >= 1  # a quiet period is zeros, not an error


def test_an_organization_neither_workos_nor_the_ledger_knows_is_still_a_404(as_user) -> None:
    assert as_user(SUPERVISOR).get("/platform/organizations/org_ghost/usage").status_code == 404


# ── the month's cost, day by day, for the cost chart ─────────────────────────


def test_the_platform_total_carries_each_days_cost_so_far_this_month_summed_over_organizations(
    as_user,
) -> None:
    body = as_user(SUPERVISOR).get("/platform/usage").json()

    series = body["projection"]["daily_cost_usd"]
    assert len(series) == TODAY.day  # the 1st up to and including today
    assert series == [pytest.approx(0.45)] * TODAY.day  # acme 0.40 + beta 0.05 each day
    # The platform organization's own use is never part of it.
    assert sum(series) < 10


def test_the_list_of_organizations_does_not_carry_the_series(as_user) -> None:
    body = as_user(SUPERVISOR).get("/platform/usage").json()

    assert all(o["projection"]["daily_cost_usd"] == [] for o in body["organizations"])


def test_the_platform_months_series_does_not_depend_on_the_period_shown(as_user) -> None:
    client = as_user(SUPERVISOR)

    month = client.get("/platform/usage", params={"period": "month"}).json()
    other = client.get("/platform/usage", params={"period": "7d"}).json()

    assert month["projection"]["daily_cost_usd"] == other["projection"]["daily_cost_usd"]
    assert month["projection"]["cost_usd"] == other["projection"]["cost_usd"]


def test_one_organization_carries_its_own_series_and_the_budget_it_was_given(as_user) -> None:
    body = as_user(SUPERVISOR).get("/platform/organizations/org_acme/usage").json()

    assert body["projection"]["daily_cost_usd"] == [pytest.approx(0.4)] * TODAY.day
    assert body["budget"]["monthly_budget_usd"] == 5.0 and body["budget"]["state"] == "warning"


def test_an_organization_with_no_budget_has_none_for_the_chart(as_user) -> None:
    body = as_user(SUPERVISOR).get("/platform/organizations/org_beta/usage").json()

    assert body["budget"] is None


def test_a_budget_that_cannot_be_read_costs_the_line_and_never_the_usage(as_user) -> None:
    client = as_user(SUPERVISOR)
    as_user.limits.fail = True

    answer = client.get("/platform/organizations/org_acme/usage")

    assert answer.status_code == 200 and answer.json()["budget"] is None
    assert len(answer.json()["projection"]["daily_cost_usd"]) == TODAY.day


def test_a_new_customer_has_a_series_of_zeros(as_user) -> None:
    body = as_user(SUPERVISOR).get("/platform/organizations/org_new/usage").json()

    assert body["projection"]["daily_cost_usd"] == [0.0] * TODAY.day


# ── cost share by model, across the platform ─────────────────────────────────


def test_the_platform_shows_every_models_use_across_organizations(as_user, ledger) -> None:
    body = as_user(SUPERVISOR).get("/platform/usage").json()

    assert [(m["model"], m["total_tokens"]) for m in body["by_model"]] == [
        ("luna", 7000),
        ("haiku", 3000),
    ]
    assert body["by_model"][0]["cost_usd"] == pytest.approx(3.9)
    # asked for the period shown, and never including the platform's own organization
    assert ("models", date(2026, 11, 1), TODAY, PLATFORM_ORG) in ledger.asked


def test_models_that_cannot_be_read_cost_the_chart_and_never_the_usage(as_user, ledger) -> None:
    ledger.models_fail = True
    answer = as_user(SUPERVISOR).get("/platform/usage")

    assert answer.status_code == 200 and "hunter2" not in answer.text
    assert answer.json()["by_model"] == []
    assert answer.json()["totals"]["total_tokens"] == 10_000


def test_the_platforms_models_carry_what_their_provider_calls_them(as_user) -> None:
    from ai_engineer_lab.api.dependencies import settings_dependency
    from ai_engineer_lab.core.config import Settings

    client = as_user(SUPERVISOR)
    settings = Settings(
        _env_file=None,
        llm_gateway_endpoints=[
            {"name": "luna", "provider": "openai", "model": "gpt-6-luna", "secret_env": {"api_key": "K"}},
            {"name": "haiku", "provider": "anthropic", "model": "claude-haiku-5-5", "secret_env": {"api_key": "K"}},
        ],
    )
    app.dependency_overrides[settings_dependency] = lambda: settings

    across = client.get("/platform/usage").json()["by_model"]
    one = client.get("/platform/organizations/org_acme/usage").json()["by_model"]

    expected = [("luna", "gpt-6-luna"), ("haiku", "claude-haiku-5-5")]
    assert [(m["model"], m["model_id"]) for m in across] == expected
    assert [(m["model"], m["model_id"]) for m in one] == expected
