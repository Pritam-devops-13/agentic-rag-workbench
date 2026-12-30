"""Setting limits: the supervisor sets an organization's, the organization's administrator splits the budget, nobody else."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    org_names_dependency,
    settings_dependency,
    tenant_document_store_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz import platform as platform_module
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import LimitError, OrganizationLimits, TenantLimits

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_platform"
SUPERVISOR_ID = "user_supervisor"
ACME = "org_acme"
SETTINGS = Settings(_env_file=None, llm_model="luna", llm_endpoints=["haiku", "luna"])


class FakeStore:
    """The limits store, in memory: what the routes ask of it, and what it was told to change."""

    def __init__(self) -> None:
        self.current = TenantLimits(
            organization=OrganizationLimits(monthly_budget_usd=100.0), shares={"p1": 30.0}
        )
        self.set_calls: list[tuple] = []
        self.share_calls: list[tuple] = []
        self.default_calls: list[tuple] = []
        self.default_models: tuple[str, ...] | None = None
        self.refuse: str | None = None

    def get(self, tenant_id):
        return self.current

    def set_organization(self, tenant_id, limits, *, actor_id, request_id=None):
        if self.refuse:
            raise LimitError(self.refuse)
        self.set_calls.append((tenant_id, limits, actor_id))
        self.current = TenantLimits(organization=limits, shares=self.current.shares)
        return self.current

    def replace_shares(self, tenant_id, shares, *, actor_id, valid_projects, request_id=None):
        if self.refuse:
            raise LimitError(self.refuse)
        self.share_calls.append((tenant_id, dict(shares), actor_id, list(valid_projects)))
        self.current = TenantLimits(organization=self.current.organization, shares=dict(shares))
        return self.current

    def get_platform_models(self):
        return self.default_models

    def set_platform_models(self, models, *, actor_id, request_id=None):
        if self.refuse:
            raise LimitError(self.refuse)
        self.default_calls.append((None if models is None else tuple(models), actor_id))
        self.default_models = None if models is None else tuple(models)
        return self.default_models

    def all_organizations(self):
        return {
            ACME: self.current.organization,
            "org_beta": OrganizationLimits(allowed_models=("haiku",)),
        }

    def audit(self, tenant_id, *, limit=50, before=None):
        return [
            {
                "id": 7,
                "at": datetime(2026, 11, 5, 9, 0, tzinfo=UTC),
                "actor_id": SUPERVISOR_ID,
                "actor_role": "supervisor",
                "subject": "organization",
                "field": "monthly_budget_usd",
                "before": None,
                "after": 100.0,
                "request_id": "r1",
            },
            {
                "id": 6,
                "at": datetime(2026, 11, 5, 8, 0, tzinfo=UTC),
                "actor_id": "user_admin",
                "actor_role": "admin",
                "subject": "workspace:p1",
                "field": "monthly_budget_usd",
                "before": None,
                "after": 30.0,
                "request_id": "r0",
            },
        ]


class FakeLedger:
    def __init__(self, known=(ACME,)) -> None:
        self.known = set(known)

    def has_usage(self, tenant_id):
        return tenant_id in self.known

    def month_spend(self, tenant_id, first, last):
        return {"p1": 24.0, "": 40.0}

    def workspace_names(self, tenant_id):
        return {"p1": "Finance"}


class FakeNames:
    def __init__(self, known=()) -> None:
        self.known = dict.fromkeys(known, "Known Co")

    async def names(self, ids):
        return {i: self.known[i] for i in ids if i in self.known}


class FakeDocs:
    def list_projects(self):
        return [
            SimpleNamespace(project_id="p1", name="Finance"),
            SimpleNamespace(project_id="p2", name="Legal"),
        ]


SUPERVISOR = AuthenticatedUser(SUPERVISOR_ID, PLATFORM_ORG, "member")
ADMIN = AuthenticatedUser("user_admin", ACME, "admin")


@pytest.fixture
def world(limits, monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    values = SimpleNamespace(platform_org_id=PLATFORM_ORG, platform_supervisors=[SUPERVISOR_ID])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)
    store, ledger, names = FakeStore(), FakeLedger(), FakeNames()
    invalidated: list[str] = []
    monkeypatch.setattr(limits.enforcer, "invalidate", invalidated.append)

    def as_user(who: AuthenticatedUser) -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: who
        app.dependency_overrides[limits_store_dependency] = lambda: store
        app.dependency_overrides[usage_ledger_dependency] = lambda: ledger
        app.dependency_overrides[org_names_dependency] = lambda: names
        app.dependency_overrides[settings_dependency] = lambda: SETTINGS
        app.dependency_overrides[tenant_document_store_dependency] = lambda: FakeDocs()
        return TestClient(app, raise_server_exceptions=False)

    people = {
        PLATFORM_ORG: [SimpleNamespace(user_id=SUPERVISOR_ID, name="Pritam Prachurya")],
        ACME: [SimpleNamespace(user_id="user_admin", name="Ada Admin")],
    }
    directory = SimpleNamespace(fail=False)

    async def members(organization_id, *, refresh=False):
        if directory.fail:
            raise RuntimeError("workos down password=hunter2")
        return people.get(organization_id, [])

    directory.members = members
    app.state.org_directory = directory
    yield SimpleNamespace(
        store=store,
        ledger=ledger,
        names=names,
        invalidated=invalidated,
        as_user=as_user,
        directory=directory,
    )
    app.state.org_directory = None
    app.dependency_overrides.clear()


# ── the supervisor sets an organization's limits ─────────────────────────────


def test_the_supervisor_reads_an_organizations_limits_status_shares_and_changes(world) -> None:
    response = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits")

    assert response.status_code == 200
    body = response.json()
    assert body["limits"] == {
        "monthly_budget_usd": 100.0,
        "budget_mode": "hard",
        "tokens_per_minute": None,
        "allowed_models": None,
    }
    assert body["status"] == {"spent_usd": 64.0, "percent": 64.0, "state": "ok"}
    assert [(s["name"], s["share_usd"], s["state"]) for s in body["shares"]] == [
        ("Finance", 30.0, "warning"),  # 24 of 30 is 80%
        (None, None, "none"),  # everything else: no share
    ]
    assert (body["allocated_usd"], body["over_allocated"]) == (30.0, False)
    assert body["available_models"] == ["haiku", "luna"]
    assert [a["actor_role"] for a in body["audit"]] == ["supervisor", "admin"]


def test_the_supervisor_saves_limits_and_the_change_is_attributed_and_takes_effect(world) -> None:
    body = {
        "monthly_budget_usd": 250.5,
        "budget_mode": "soft",
        "tokens_per_minute": 20000,
        "allowed_models": ["haiku"],
    }

    response = world.as_user(SUPERVISOR).put(f"/platform/organizations/{ACME}/limits", json=body)

    assert response.status_code == 200
    tenant, saved, actor = world.store.set_calls[0]
    assert (tenant, actor) == (ACME, SUPERVISOR_ID)
    assert saved == OrganizationLimits(
        monthly_budget_usd=250.5,
        budget_mode="soft",
        tokens_per_minute=20000,
        allowed_models=("haiku",),
    )
    assert world.invalidated == [ACME]  # enforced here at once, not after the cache runs out
    assert response.json()["limits"]["allowed_models"] == ["haiku"]


def test_leaving_a_field_out_is_no_limit_for_it(world) -> None:
    world.as_user(SUPERVISOR).put(f"/platform/organizations/{ACME}/limits", json={})

    assert world.store.set_calls[0][1] == OrganizationLimits()


@pytest.mark.parametrize(
    "body",
    [
        {"monthly_budget_usd": -1},
        {"budget_mode": "maybe"},
        {"tokens_per_minute": 0},
        {"allowed_models": []},
        {"allowed_models": ["gpt-9"]},  # not a model the platform offers
    ],
)
def test_a_limit_that_makes_no_sense_is_a_422_and_changes_nothing(world, body) -> None:
    response = world.as_user(SUPERVISOR).put(f"/platform/organizations/{ACME}/limits", json=body)

    assert response.status_code == 422 and world.store.set_calls == [] and world.invalidated == []


def test_the_stores_own_refusal_is_a_422_with_its_message(world) -> None:
    world.store.refuse = "The monthly budget must be between 0 and 1,000,000,000 dollars."

    response = world.as_user(SUPERVISOR).put(f"/platform/organizations/{ACME}/limits", json={})

    assert response.status_code == 422 and "monthly budget" in response.json()["detail"]
    assert world.invalidated == []


def test_the_supervisor_sees_when_a_lowered_budget_leaves_the_shares_over_the_budget(world) -> None:
    world.store.current = TenantLimits(
        organization=OrganizationLimits(monthly_budget_usd=20.0), shares={"p1": 30.0}
    )

    body = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits").json()

    assert (
        body["over_allocated"] is True
    )  # nothing was changed for the administrator; they are told


def test_limits_can_be_set_for_an_organization_that_has_not_used_anything_yet_if_workos_knows_it(
    world,
) -> None:
    world.names.known = {"org_new": "New Co"}

    assert (
        world.as_user(SUPERVISOR)
        .put("/platform/organizations/org_new/limits", json={"monthly_budget_usd": 10})
        .status_code
        == 200
    )
    assert (
        world.as_user(SUPERVISOR)
        .put("/platform/organizations/org_ghost/limits", json={})
        .status_code
        == 404
    )


@pytest.mark.parametrize("tenant", [PLATFORM_ORG, "org_ghost"])
def test_there_are_no_limits_for_the_platform_organization_or_one_that_does_not_exist(
    world, tenant
) -> None:
    assert (
        world.as_user(SUPERVISOR).get(f"/platform/organizations/{tenant}/limits").status_code == 404
    )


@pytest.mark.parametrize(
    "who",
    [
        AuthenticatedUser("user_admin", ACME, "admin"),
        AuthenticatedUser("user_member", ACME, "member"),
        AuthenticatedUser(
            SUPERVISOR_ID, ACME, "admin"
        ),  # a listed supervisor, signed in under a customer
        AuthenticatedUser(
            "user_other", PLATFORM_ORG, "admin"
        ),  # in the platform organization, not listed
    ],
)
def test_nobody_else_reads_or_sets_an_organizations_limits(world, who) -> None:
    client = world.as_user(who)

    assert client.get(f"/platform/organizations/{ACME}/limits").status_code == 403
    assert (
        client.put(
            f"/platform/organizations/{ACME}/limits", json={"monthly_budget_usd": 1}
        ).status_code
        == 403
    )
    assert client.get(f"/platform/organizations/{ACME}/limits/audit").status_code == 403
    assert world.store.set_calls == []


def test_older_changes_are_read_a_page_at_a_time(world) -> None:
    response = world.as_user(SUPERVISOR).get(
        f"/platform/organizations/{ACME}/limits/audit", params={"before": 8, "limit": 10}
    )

    assert response.status_code == 200 and [a["id"] for a in response.json()] == [7, 6]
    assert (
        world.as_user(SUPERVISOR)
        .get(f"/platform/organizations/{ACME}/limits/audit", params={"limit": 500})
        .status_code
        == 422
    )


# ── the administrator splits the budget ──────────────────────────────────────


def test_an_administrator_reads_the_budget_the_platform_set_and_their_own_split(world) -> None:
    response = world.as_user(ADMIN).get("/org/budget")

    assert response.status_code == 200
    body = response.json()
    assert body["limits"]["monthly_budget_usd"] == 100.0
    assert [(s["name"], s["share_usd"]) for s in body["shares"]] == [
        ("Finance", 30.0),
        ("Legal", None),
        (None, None),
    ]
    assert (body["allocated_usd"], body["unallocated_usd"], body["over_allocated"]) == (
        30.0,
        70.0,
        False,
    )


def test_an_administrator_saves_the_split_and_it_is_attributed_to_them(world) -> None:
    body = {
        "shares": [{"project_id": "p1", "amount_usd": 40}, {"project_id": None, "amount_usd": 10.5}]
    }

    response = world.as_user(ADMIN).put("/org/budget/shares", json=body)

    assert response.status_code == 200
    tenant, shares, actor, valid = world.store.share_calls[0]
    assert (tenant, actor) == (
        ACME,
        "user_admin",
    )  # the organization is the session's, never the request's
    assert shares == {"p1": 40.0, "": 10.5}  # everything else is the empty id
    assert valid == ["p1", "p2"]  # only the organization's own workspaces
    assert world.invalidated == [ACME]


def test_a_split_that_adds_up_to_more_than_the_budget_is_a_422_with_the_reason(world) -> None:
    world.store.refuse = (
        "The shares add up to $150.00, more than the organization's monthly budget of $100.00."
    )

    response = world.as_user(ADMIN).put(
        "/org/budget/shares", json={"shares": [{"project_id": "p1", "amount_usd": 150}]}
    )

    assert response.status_code == 422 and "more than the organization" in response.json()["detail"]
    assert world.invalidated == []


def test_a_workspace_given_two_shares_is_refused(world) -> None:
    body = {
        "shares": [{"project_id": "p1", "amount_usd": 1}, {"project_id": "p1", "amount_usd": 2}]
    }

    assert world.as_user(ADMIN).put("/org/budget/shares", json=body).status_code == 422
    assert world.store.share_calls == []


def test_an_empty_split_removes_every_share(world) -> None:
    assert world.as_user(ADMIN).put("/org/budget/shares", json={"shares": []}).status_code == 200
    assert world.store.share_calls[0][1] == {}


def test_an_administrator_cannot_change_the_budget_itself(world) -> None:
    client = world.as_user(ADMIN)

    assert (
        client.put("/org/budget", json={"monthly_budget_usd": 1_000_000}).status_code == 405
    )  # no such route
    assert (
        client.put("/org/budget/shares", json={"shares": [], "monthly_budget_usd": 5}).status_code
        == 200
    )
    assert (
        world.store.set_calls == []
    )  # the extra field changed nothing: the budget is the supervisor's


@pytest.mark.parametrize(
    "who",
    [
        AuthenticatedUser("user_member", ACME, "member"),
        SUPERVISOR,  # a platform session is refused every tenant action
    ],
)
def test_nobody_but_an_administrator_reads_or_splits_a_budget(world, who) -> None:
    client = world.as_user(who)

    assert client.get("/org/budget").status_code == 403
    assert client.put("/org/budget/shares", json={"shares": []}).status_code == 403
    assert world.store.share_calls == []


# ── the models organizations get unless they have a list of their own ────────


def test_the_supervisor_reads_the_default_models_and_how_many_organizations_have_their_own_list(
    world,
) -> None:
    world.store.default_models = ("haiku",)

    body = world.as_user(SUPERVISOR).get("/platform/limits/defaults").json()

    assert body["default_models"] == ["haiku"]
    assert body["available_models"] == ["haiku", "luna"]
    assert body["organizations_with_own_list"] == 1  # org_beta; Acme follows the default
    assert isinstance(body["audit"], list)
    # each model comes with its details, in the same order, so the page can show provider and price
    assert [m["name"] for m in body["models"]] == ["haiku", "luna"]
    assert set(body["models"][0]) == {
        "name",
        "model_id",
        "provider",
        "input_per_million_usd",
        "output_per_million_usd",
    }


def test_the_supervisor_sets_the_default_models_and_it_takes_effect_at_once(world, limits) -> None:
    invalidated = []
    limits.enforcer.invalidate_platform = lambda: invalidated.append(True)

    response = world.as_user(SUPERVISOR).put(
        "/platform/limits/defaults", json={"default_models": ["haiku"]}
    )

    assert response.status_code == 200 and response.json()["default_models"] == ["haiku"]
    assert world.store.default_calls == [(("haiku",), SUPERVISOR_ID)]
    assert invalidated == [True]


def test_setting_the_default_to_null_means_every_model(world) -> None:
    world.store.default_models = ("haiku",)

    world.as_user(SUPERVISOR).put("/platform/limits/defaults", json={"default_models": None})

    assert world.store.default_calls == [(None, SUPERVISOR_ID)]


@pytest.mark.parametrize("body", [{"default_models": []}, {"default_models": ["gpt-9"]}])
def test_a_default_that_makes_no_sense_is_a_422_and_changes_nothing(world, body) -> None:
    response = world.as_user(SUPERVISOR).put("/platform/limits/defaults", json=body)

    assert response.status_code == 422 and world.store.default_calls == []


@pytest.mark.parametrize(
    "who",
    [
        AuthenticatedUser("user_admin", ACME, "admin"),
        AuthenticatedUser("user_member", ACME, "member"),
        AuthenticatedUser(SUPERVISOR_ID, ACME, "admin"),
        AuthenticatedUser("user_other", PLATFORM_ORG, "admin"),
    ],
)
def test_nobody_else_reads_or_sets_the_default_models(world, who) -> None:
    client = world.as_user(who)

    assert client.get("/platform/limits/defaults").status_code == 403
    assert (
        client.put("/platform/limits/defaults", json={"default_models": ["haiku"]}).status_code
        == 403
    )
    assert world.store.default_calls == []


def test_an_organization_shows_the_models_it_actually_gets(world) -> None:
    world.store.default_models = ("haiku",)

    follows = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits").json()
    assert (
        follows["limits"]["allowed_models"],
        follows["platform_default_models"],
        follows["effective_models"],
    ) == (None, ["haiku"], ["haiku"])

    world.store.current = TenantLimits(organization=OrganizationLimits(allowed_models=("luna",)))
    own = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits").json()
    assert own["effective_models"] == ["luna"]  # its own list wins over the default

    world.store.default_models = None
    world.store.current = TenantLimits()
    every = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits").json()
    assert every["effective_models"] is None  # no list and no default: every model


def test_the_administrator_is_told_which_models_the_organization_gets(world) -> None:
    world.store.default_models = ("haiku",)

    assert world.as_user(ADMIN).get("/org/budget").json()["effective_models"] == ["haiku"]


# ── who made a change, by name, on the supervisor's screens ──────────────────


def test_the_changes_of_an_organization_name_the_supervisor_and_the_administrator(world) -> None:
    body = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits").json()

    names = {line["actor_id"]: line["actor_name"] for line in body["audit"]}
    assert names == {SUPERVISOR_ID: "Pritam Prachurya", "user_admin": "Ada Admin"}


def test_older_changes_are_named_too(world) -> None:
    body = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits/audit").json()

    assert {line["actor_name"] for line in body} == {"Pritam Prachurya", "Ada Admin"}


def test_the_default_models_changes_name_the_supervisor(world) -> None:
    body = world.as_user(SUPERVISOR).get("/platform/limits/defaults").json()

    assert {line["actor_id"]: line["actor_name"] for line in body["audit"]}[SUPERVISOR_ID] == (
        "Pritam Prachurya"
    )


def test_a_person_workos_no_longer_has_stays_unnamed_and_the_id_is_never_passed_off_as_a_name(
    world,
) -> None:
    world.ledger.known.add("org_beta")
    body = world.as_user(SUPERVISOR).get("/platform/organizations/org_beta/limits").json()

    admin = next(line for line in body["audit"] if line["actor_id"] == "user_admin")
    assert admin["actor_name"] is None  # not in org_beta's directory


def test_a_directory_that_cannot_be_read_costs_the_names_and_never_the_changes(world) -> None:
    world.directory.fail = True
    answer = world.as_user(SUPERVISOR).get(f"/platform/organizations/{ACME}/limits")

    assert answer.status_code == 200 and "hunter2" not in answer.text
    assert len(answer.json()["audit"]) == 2
    assert all(line["actor_name"] is None for line in answer.json()["audit"])
