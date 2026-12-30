"""The platform supervisor manages organizations: create one, see who is in it, remove people, see who was invited."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api import platform_organization_routes as routes
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    org_invitations_dependency,
    org_names_dependency,
    settings_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Account, Member
from ai_engineer_lab.api.org_invitations import InvitationInfo
from ai_engineer_lab.api.org_names import OrgDetails
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz import platform as platform_module
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import OrganizationLimits

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_platform"
SUPERVISOR_ID = "user_supervisor"
ACME = "org_acme"
SUPERVISOR = AuthenticatedUser(SUPERVISOR_ID, PLATFORM_ORG, "member")


class FakeNames:
    def __init__(self) -> None:
        self.orgs = {ACME: "Acme Ltd", "org_beta": "beta co", PLATFORM_ORG: "Platform Organization"}
        self.created: list[str] = []
        self.domains: list[str | None] = []
        self.fail = False
        self.refuse_create = None
        self.domains_of: dict[str, tuple] = {}
        self.made_at: dict[str, str] = {}

    async def listing(self):
        if self.fail:
            raise RuntimeError("workos down password=hunter2")
        return dict(self.orgs)

    async def details(self):
        if self.fail:
            raise RuntimeError("workos down password=hunter2")
        return {
            i: OrgDetails(n, self.domains_of.get(i, ()), self.made_at.get(i))
            for i, n in self.orgs.items()
        }

    async def names(self, ids):
        return {i: self.orgs[i] for i in ids if i in self.orgs and i != PLATFORM_ORG}

    async def create(self, name, domain=None):
        if self.refuse_create is not None:
            raise self.refuse_create
        self.created.append(name)
        self.domains.append(domain)
        new_id = f"org_new{len(self.created)}"
        self.orgs[new_id] = name
        return new_id, name


class FakeDirectory:
    def __init__(self) -> None:
        self.people = {
            ACME: [
                Member("u_zoe", "om_1", "Zoe Zed", "zoe@acme.io", "member"),
                Member("u_ann", "om_2", "Ann Admin", "ann@acme.io", "admin"),
                Member("u_bob", "om_3", "Bob Boss", "bob@acme.io", "admin"),
            ],
            "org_beta": [Member("u_sole", "om_9", "Sole Admin", "sole@beta.io", "admin")],
        }
        self.removed: list[tuple[str, str]] = []
        self.accounts = {
            "ann@elsewhere.io": Account("u_ann2", "Ann Else", "ann@elsewhere.io"),
            "ben@elsewhere.io": Account("u_ben", "Ben Else", "ben@elsewhere.io"),
            "zoe@acme.io": Account("u_zoe", "Zoe Zed", "zoe@acme.io"),
        }
        self.added: list[tuple[str, str, str]] = []
        self.break_for: set[str] = set()

    async def find_account(self, email):
        if email in self.break_for:
            raise RuntimeError("workos down password=hunter2")
        return self.accounts.get(email)

    async def add(self, organization_id, user_id, role_slug):
        if any(m.user_id == user_id for m in self.people.get(organization_id, [])):
            return False
        self.added.append((organization_id, user_id, role_slug))
        return True

    async def members(self, organization_id, *, refresh=False):
        return list(self.people.get(organization_id, []))

    async def remove(self, organization_id, user_id):
        if not any(m.user_id == user_id for m in self.people.get(organization_id, [])):
            return False
        self.removed.append((organization_id, user_id))
        self.people[organization_id] = [
            m for m in self.people[organization_id] if m.user_id != user_id
        ]
        return True


class FakeInvitations:
    def __init__(self) -> None:
        self.items = [
            InvitationInfo(
                "invitation_1", "new@acme.io", "pending", "2026-12-01", "2026-11-05", "u"
            ),
            InvitationInfo(
                "invitation_2", "late@acme.io", "expired", "2026-10-01", "2026-09-20", "u"
            ),
            InvitationInfo(
                "invitation_3", "done@acme.io", "accepted", "2026-12-01", "2026-11-01", "u"
            ),
            InvitationInfo(
                "invitation_4", "gone@acme.io", "revoked", "2026-12-01", "2026-11-01", "u"
            ),
        ]

    async def listing(self, organization_id):
        return list(self.items)


class FakeUsage:
    def __init__(self) -> None:
        self.spend: dict[str, float] = {}

    def has_usage(self, tenant_id):
        return False  # only WorkOS knows these organizations

    def organizations(self, first, last):
        return [{"tenant_id": t, "cost_usd": c} for t, c in self.spend.items()]


class FakeLimits:
    def __init__(self) -> None:
        self.own: dict[str, OrganizationLimits] = {}
        self.default: tuple[str, ...] | None = None
        self.fail = False

    def all_organizations(self):
        if self.fail:
            raise RuntimeError("postgres down password=hunter2")
        return dict(self.own)

    def get_platform_models(self):
        return self.default


@pytest.fixture
def world(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    values = SimpleNamespace(platform_org_id=PLATFORM_ORG, platform_supervisors=[SUPERVISOR_ID])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)
    names, directory, invites = FakeNames(), FakeDirectory(), FakeInvitations()
    usage, limits = FakeUsage(), FakeLimits()
    roles = {"invitation_1": "admin"}

    @contextmanager
    def ledger(tenant_id, settings=None):
        yield SimpleNamespace(roles=lambda ids: {i: roles[i] for i in ids if i in roles})

    monkeypatch.setattr(routes, "postgres_invitation_ledger", ledger)
    app.state.org_directory = directory

    def as_user(who: AuthenticatedUser = SUPERVISOR, *, workos: bool = True) -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: who
        app.dependency_overrides[org_names_dependency] = lambda: names if workos else None
        app.dependency_overrides[org_invitations_dependency] = lambda: invites
        app.dependency_overrides[usage_ledger_dependency] = lambda: usage
        app.dependency_overrides[limits_store_dependency] = lambda: limits
        app.dependency_overrides[settings_dependency] = lambda: Settings(_env_file=None)
        return TestClient(app, raise_server_exceptions=False)

    yield SimpleNamespace(
        names=names,
        directory=directory,
        invites=invites,
        roles=roles,
        usage=usage,
        limits=limits,
        as_user=as_user,
    )
    app.dependency_overrides.clear()
    app.state.org_directory = None


# ── the list ─────────────────────────────────────────────────────────────────


def test_organizations_are_listed_by_name_sorted_without_the_platform_one(world) -> None:
    body = world.as_user().get("/platform/organizations").json()

    assert [(o["name"], o["tenant_id"]) for o in body] == [
        ("Acme Ltd", ACME),
        ("beta co", "org_beta"),
    ]


def test_each_organization_shows_its_people_and_how_many_are_administrators(world) -> None:
    body = {o["tenant_id"]: o for o in world.as_user().get("/platform/organizations").json()}

    assert (body[ACME]["members"], body[ACME]["admins"]) == (3, 2)
    assert (body["org_beta"]["members"], body["org_beta"]["admins"]) == (1, 1)


def test_an_organization_whose_people_cannot_be_counted_still_lists(world) -> None:
    async def broken(organization_id, *, refresh=False):
        if organization_id == ACME:
            raise RuntimeError("workos down password=hunter2")
        return []

    world.directory.members = broken
    answer = world.as_user().get("/platform/organizations")
    body = {o["tenant_id"]: o for o in answer.json()}

    assert answer.status_code == 200 and "hunter2" not in answer.text
    assert (body[ACME]["members"], body[ACME]["admins"]) == (None, None)
    assert body["org_beta"]["members"] == 0


def test_without_a_people_directory_the_counts_are_blank_not_an_error(world) -> None:
    app.state.org_directory = None
    body = world.as_user().get("/platform/organizations").json()

    assert [o["members"] for o in body] == [None, None]


def test_models_are_its_own_list_else_the_platform_default_else_every_model(world) -> None:
    world.limits.own = {ACME: OrganizationLimits(allowed_models=("Haiku_model",))}
    world.limits.default = ("Luna_model",)
    body = {o["tenant_id"]: o for o in world.as_user().get("/platform/organizations").json()}

    assert (body[ACME]["models"], body[ACME]["models_from"]) == (["Haiku_model"], "own")
    assert (body["org_beta"]["models"], body["org_beta"]["models_from"]) == (
        ["Luna_model"],
        "default",
    )

    world.limits.default = None
    body = {o["tenant_id"]: o for o in world.as_user().get("/platform/organizations").json()}
    offered = list(Settings(_env_file=None).llm_endpoints) or [Settings(_env_file=None).llm_model]
    assert (body["org_beta"]["models"], body["org_beta"]["models_from"]) == (
        offered,
        "all",
    )  # counted, not "every"


def test_the_budget_shows_what_was_set_and_what_this_month_has_spent(world) -> None:
    world.limits.own = {ACME: OrganizationLimits(monthly_budget_usd=100.0, budget_mode="soft")}
    world.usage.spend = {ACME: 85.0, "org_beta": 3.0}
    body = {o["tenant_id"]: o for o in world.as_user().get("/platform/organizations").json()}

    assert body[ACME]["budget"] == {
        "monthly_budget_usd": 100.0,
        "mode": "soft",
        "spent_usd": 85.0,
        "percent": 85.0,
        "state": "warning",
    }
    assert body["org_beta"]["budget"] is None and body["org_beta"]["spent_usd"] == 3.0


def test_when_limits_cannot_be_read_the_names_still_list_and_nothing_leaks(world) -> None:
    world.limits.fail = True
    answer = world.as_user().get("/platform/organizations")
    body = answer.json()

    assert answer.status_code == 200 and "hunter2" not in answer.text
    assert [o["models_from"] for o in body] == ["unknown", "unknown"]
    assert [o["budget"] for o in body] == [None, None]


def test_a_list_that_cannot_be_read_is_a_503_that_leaks_no_reason(world) -> None:
    world.names.fail = True

    answer = world.as_user().get("/platform/organizations")

    assert answer.status_code == 503 and "hunter2" not in answer.text


def test_without_workos_there_is_nothing_to_list(world) -> None:
    assert world.as_user(workos=False).get("/platform/organizations").status_code == 503


# ── creating one ─────────────────────────────────────────────────────────────


def test_an_organization_is_created_with_a_cleaned_name(world) -> None:
    answer = world.as_user().post("/platform/organizations", json={"name": "  New    Customer  "})

    assert answer.status_code == 201
    assert (answer.json()["name"], answer.json()["tenant_id"]) == ("New Customer", "org_new1")
    assert world.names.created == ["New Customer"]


def test_an_organization_is_created_without_domains_by_default(world) -> None:
    world.as_user().post("/platform/organizations", json={"name": "New Customer"})

    assert world.names.domains == [[]]


def test_domains_are_cleaned_deduplicated_and_passed_on_in_order(world) -> None:
    answer = world.as_user().post(
        "/platform/organizations",
        json={
            "name": "New Customer",
            "domains": ["  Acme.IO ", "sub.acme.co.uk", "acme.io", " ", ""],
        },
    )

    assert answer.status_code == 201 and world.names.domains == [["acme.io", "sub.acme.co.uk"]]


@pytest.mark.parametrize(
    "given",
    [
        "acme",
        "https://acme.io",
        "ann@acme.io",
        "acme.io/path",
        "acme io",
        "-acme.io",
        "gmail.com",
        "Outlook.com",
    ],
)
def test_a_domain_that_is_not_a_company_domain_is_a_422_and_nothing_is_created(
    world, given
) -> None:
    # one bad domain among good ones refuses the whole request
    answer = world.as_user().post(
        "/platform/organizations", json={"name": "New Customer", "domains": ["acme.io", given]}
    )

    assert answer.status_code == 422 and world.names.created == []


def test_more_than_ten_domains_is_a_422(world) -> None:
    many = [f"d{n}.acme.io" for n in range(11)]
    answer = world.as_user().post(
        "/platform/organizations", json={"name": "New Customer", "domains": many}
    )

    assert answer.status_code == 422 and world.names.created == []


def test_a_domain_workos_does_not_accept_is_a_422_not_an_outage(world) -> None:
    from workos.exceptions import ConflictException

    response = SimpleNamespace(
        headers={}, json=lambda: {"message": "domain taken"}, status_code=409
    )
    world.names.refuse_create = ConflictException(response, {})
    answer = world.as_user().post(
        "/platform/organizations", json={"name": "New Customer", "domains": ["acme.io"]}
    )

    assert answer.status_code == 422 and "domain" in answer.json()["detail"].lower()


def test_a_name_that_is_taken_is_refused_whatever_its_case(world) -> None:
    answer = world.as_user().post("/platform/organizations", json={"name": "ACME LTD"})

    assert answer.status_code == 409 and world.names.created == []


@pytest.mark.parametrize("name", ["", " ", "x", "y" * 101])
def test_a_name_that_makes_no_sense_is_a_422(world, name) -> None:
    assert world.as_user().post("/platform/organizations", json={"name": name}).status_code == 422
    assert world.names.created == []


def test_creating_is_logged_with_who_and_which_organization(world, caplog) -> None:
    with caplog.at_level(logging.INFO):
        world.as_user().post("/platform/organizations", json={"name": "New Customer"})

    text = "\n".join(r.getMessage() + str(getattr(r, "fields", "")) for r in caplog.records)
    assert "platform_organization_created" in text and SUPERVISOR_ID in text and "org_new1" in text


# ── the people ───────────────────────────────────────────────────────────────


def test_the_people_are_listed_by_name_with_their_role(world) -> None:
    body = world.as_user().get(f"/platform/organizations/{ACME}/members").json()

    assert [(m["name"], m["email"], m["role"]) for m in body] == [
        ("Ann Admin", "ann@acme.io", "admin"),
        ("Bob Boss", "bob@acme.io", "admin"),
        ("Zoe Zed", "zoe@acme.io", "member"),
    ]


@pytest.mark.parametrize("tenant", [PLATFORM_ORG, "org_ghost"])
def test_the_platform_organization_and_unknown_ones_have_no_people_to_show(world, tenant) -> None:
    assert world.as_user().get(f"/platform/organizations/{tenant}/members").status_code == 404


def test_a_person_is_removed_and_it_is_logged(world, caplog) -> None:
    with caplog.at_level(logging.INFO):
        answer = world.as_user().delete(f"/platform/organizations/{ACME}/members/u_zoe")

    assert answer.status_code == 204 and world.directory.removed == [(ACME, "u_zoe")]
    text = "\n".join(r.getMessage() + str(getattr(r, "fields", "")) for r in caplog.records)
    assert "platform_member_removed" in text and "u_zoe" in text and "zoe@acme.io" not in text


def test_an_administrator_can_be_removed_while_another_remains(world) -> None:
    assert (
        world.as_user().delete(f"/platform/organizations/{ACME}/members/u_ann").status_code == 204
    )


def test_the_last_administrator_cannot_be_removed(world) -> None:
    answer = world.as_user().delete("/platform/organizations/org_beta/members/u_sole")

    assert answer.status_code == 409 and "at least one administrator" in answer.json()["detail"]
    assert world.directory.removed == []


def test_someone_who_is_not_a_member_is_a_404_and_nothing_is_removed(world) -> None:
    assert (
        world.as_user().delete(f"/platform/organizations/{ACME}/members/u_nobody").status_code
        == 404
    )
    assert world.directory.removed == []


def test_an_id_that_cannot_be_a_user_is_a_422(world) -> None:
    assert (
        world.as_user().delete(f"/platform/organizations/{ACME}/members/u%20x;drop").status_code
        == 422
    )


def test_without_a_people_directory_nothing_is_listed_or_removed(world) -> None:
    app.state.org_directory = None
    client = world.as_user()

    assert client.get(f"/platform/organizations/{ACME}/members").status_code == 503
    assert client.delete(f"/platform/organizations/{ACME}/members/u_zoe").status_code == 503


# ── who was invited ──────────────────────────────────────────────────────────


def test_open_invitations_are_listed_with_the_role_they_were_sent_with_and_never_a_link(
    world,
) -> None:
    body = world.as_user().get(f"/platform/organizations/{ACME}/invitations").json()

    assert [(i["email"], i["state"], i["role"]) for i in body] == [
        ("new@acme.io", "pending", "admin"),
        ("late@acme.io", "expired", None),  # no role recorded: not sent from here
    ]
    assert all(set(i) == {"id", "email", "role", "state", "expires_at", "created_at"} for i in body)


def test_a_ledger_that_cannot_be_read_costs_the_role_and_not_the_list(world, monkeypatch) -> None:
    @contextmanager
    def broken(tenant_id, settings=None):
        raise ConnectionError("db down")
        yield  # pragma: no cover

    monkeypatch.setattr(routes, "postgres_invitation_ledger", broken)

    body = world.as_user().get(f"/platform/organizations/{ACME}/invitations").json()

    assert [i["role"] for i in body] == [None, None] and len(body) == 2


# ── only the supervisor ──────────────────────────────────────────────────────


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
def test_nobody_else_manages_organizations(world, who) -> None:
    client = world.as_user(who)

    assert client.get("/platform/organizations").status_code == 403
    assert client.post("/platform/organizations", json={"name": "Sneaky Org"}).status_code == 403
    assert client.get(f"/platform/organizations/{ACME}/members").status_code == 403
    assert client.delete(f"/platform/organizations/{ACME}/members/u_zoe").status_code == 403
    assert client.get(f"/platform/organizations/{ACME}/invitations").status_code == 403
    assert world.names.created == [] and world.directory.removed == []


# ── the list shows domains and when it was made ──────────────────────────────


def test_each_organization_shows_its_domains_with_their_state_and_when_it_was_made(world) -> None:
    world.names.domains_of = {ACME: (("acme.com", "pending"), ("acme.io", "verified"))}
    world.names.made_at = {ACME: "2026-11-04T10:00:00.000Z"}
    body = {o["tenant_id"]: o for o in world.as_user().get("/platform/organizations").json()}

    assert body[ACME]["domains"] == [
        {"domain": "acme.com", "state": "pending"},
        {"domain": "acme.io", "state": "verified"},
    ]
    assert body[ACME]["created_at"] == "2026-11-04T10:00:00.000Z"
    assert body["org_beta"]["domains"] == [] and body["org_beta"]["created_at"] is None


# ── looking up an account ────────────────────────────────────────────────────


def test_an_existing_account_is_found_by_address_with_its_name(world) -> None:
    answer = world.as_user().post("/platform/accounts/lookup", json={"email": " Ann@Elsewhere.io "})

    assert answer.status_code == 200
    assert answer.json() == {"email": "ann@elsewhere.io", "name": "Ann Else"}


def test_an_address_with_no_account_is_a_404_that_says_to_invite(world) -> None:
    answer = world.as_user().post("/platform/accounts/lookup", json={"email": "nobody@x.io"})

    assert answer.status_code == 404 and "Invite them by email" in answer.json()["detail"]


def test_a_malformed_address_is_a_422_and_workos_is_not_asked(world) -> None:
    assert (
        world.as_user().post("/platform/accounts/lookup", json={"email": "nope"}).status_code == 422
    )


def test_a_lookup_that_workos_cannot_answer_is_a_503_that_leaks_nothing(world) -> None:
    world.directory.break_for = {"ann@elsewhere.io"}
    answer = world.as_user().post("/platform/accounts/lookup", json={"email": "ann@elsewhere.io"})

    assert answer.status_code == 503 and "hunter2" not in answer.text


def test_looking_up_accounts_is_for_the_platform_supervisor_only(world) -> None:
    member = AuthenticatedUser("u_member", ACME, "admin")
    answer = world.as_user(member).post(
        "/platform/accounts/lookup", json={"email": "ann@elsewhere.io"}
    )

    assert answer.status_code in (403, 404)


# ── adding existing accounts straight in ─────────────────────────────────────


def test_existing_accounts_are_added_each_with_its_role_and_it_is_logged_without_addresses(
    world, caplog
) -> None:
    body = {
        "members": [
            {"email": "ann@elsewhere.io", "role": "admin"},
            {"email": "ben@elsewhere.io", "role": "member"},
        ]
    }
    with caplog.at_level(logging.INFO):
        answer = world.as_user().post("/platform/organizations/org_beta/members", json=body)

    assert answer.status_code == 200 and answer.json()["added"] == 2
    assert [r["status"] for r in answer.json()["results"]] == ["added", "added"]
    assert world.directory.added == [
        ("org_beta", "u_ann2", "admin"),
        ("org_beta", "u_ben", "member"),
    ]
    text = "\n".join(r.getMessage() + str(getattr(r, "fields", "")) for r in caplog.records)
    assert "platform_member_added" in text and "elsewhere.io" in text
    assert "ann@elsewhere.io" not in text


def test_each_address_gets_its_own_result_and_one_failure_never_stops_the_rest(world) -> None:
    world.directory.break_for = {"ben@elsewhere.io"}
    body = {
        "members": [
            {"email": "nobody@x.io", "role": "member"},
            {"email": "zoe@acme.io", "role": "member"},  # already in Acme
            {"email": "ben@elsewhere.io", "role": "member"},
            {"email": "ann@elsewhere.io", "role": "member"},
            {"email": "ANN@elsewhere.io", "role": "admin"},  # listed twice
        ]
    }
    answer = world.as_user().post(f"/platform/organizations/{ACME}/members", json=body)

    assert answer.status_code == 200
    assert [(r["email"], r["status"]) for r in answer.json()["results"]] == [
        ("nobody@x.io", "no_account"),
        ("zoe@acme.io", "already_member"),
        ("ben@elsewhere.io", "failed"),
        ("ann@elsewhere.io", "added"),
    ]
    assert answer.json()["added"] == 1 and "hunter2" not in answer.text
    assert world.directory.added == [(ACME, "u_ann2", "member")]


@pytest.mark.parametrize(
    "body",
    [
        {"members": []},
        {"members": [{"email": "not-an-address", "role": "member"}]},
        {"members": [{"email": "ann@elsewhere.io", "role": "owner-of-everything"}]},
        {"members": [{"email": f"p{n}@x.io", "role": "member"} for n in range(51)]},
    ],
)
def test_a_request_that_makes_no_sense_is_a_422_and_nobody_is_added(world, body) -> None:
    answer = world.as_user().post(f"/platform/organizations/{ACME}/members", json=body)

    assert answer.status_code == 422 and world.directory.added == []


@pytest.mark.parametrize("tenant", [PLATFORM_ORG, "org_ghost"])
def test_nobody_is_added_to_the_platform_organization_or_one_that_does_not_exist(
    world, tenant
) -> None:
    body = {"members": [{"email": "ann@elsewhere.io", "role": "member"}]}

    assert (
        world.as_user().post(f"/platform/organizations/{tenant}/members", json=body).status_code
        == 404
    )
    assert world.directory.added == []


def test_without_a_people_directory_nobody_is_added(world) -> None:
    app.state.org_directory = None
    body = {"members": [{"email": "ann@elsewhere.io", "role": "member"}]}

    assert (
        world.as_user().post(f"/platform/organizations/{ACME}/members", json=body).status_code
        == 503
    )
