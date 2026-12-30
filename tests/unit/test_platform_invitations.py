"""The platform supervisor invites a person to an organization of their choosing, including a person with no account."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api import platform_invitation_routes as routes
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    org_invitations_dependency,
    org_names_dependency,
    settings_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Member
from ai_engineer_lab.api.org_invitations import InvitationInfo, InvitationRefused
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz import platform as platform_module
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_platform"
SUPERVISOR_ID = "user_supervisor"
ACME, BETA = "org_acme", "org_beta"
SUPERVISOR = AuthenticatedUser(SUPERVISOR_ID, PLATFORM_ORG, "member")


class FakeInvitations:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, str]] = []  # organization, email, role, inviter
        self.existing: dict[str, list[InvitationInfo]] = {}
        self.accounts_checked: list[str] = []
        self.refuse: set[str] = set()

    async def account_exists(self, email):
        self.accounts_checked.append(email)
        return False  # nobody has an account: the supervisor must not care

    async def listing(self, organization_id):
        return list(self.existing.get(organization_id, []))

    async def send(self, organization_id, email, role, inviter_user_id):
        if email in self.refuse:
            raise InvitationRefused("BadRequestException")
        self.sent.append((organization_id, email, role, inviter_user_id))
        n = len(self.sent)
        return InvitationInfo(
            f"invitation_{n}",
            email,
            "pending",
            "2026-12-01T00:00:00Z",
            "2026-11-05T00:00:00Z",
            inviter_user_id,
        )


class FakeUsage:
    def __init__(self) -> None:
        self.known = {ACME, BETA}

    def has_usage(self, tenant_id):
        return tenant_id in self.known


class FakeNames:
    def __init__(self) -> None:
        self.known: dict[str, str] = {}

    async def names(self, ids):
        return {i: self.known[i] for i in ids if i in self.known}


class FakeDirectory:
    def __init__(self) -> None:
        self.people = {ACME: [Member("u1", "om_1", "Ann", "ann@acme.io", "member")], BETA: []}
        self.asked: list[str] = []

    async def members(self, organization_id, *, refresh=False):
        self.asked.append(organization_id)
        return list(self.people.get(organization_id, []))


class FakeLedger:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def record(self, invitation_id, email, role, invited_by):
        self.rows.append((invitation_id, email, role, invited_by))


@pytest.fixture
def world(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    values = SimpleNamespace(platform_org_id=PLATFORM_ORG, platform_supervisors=[SUPERVISOR_ID])
    monkeypatch.setattr(platform_module, "_settings", lambda: values)
    invites, usage, names, directory, ledgers = (
        FakeInvitations(),
        FakeUsage(),
        FakeNames(),
        FakeDirectory(),
        {},
    )

    @contextmanager
    def ledger_for(tenant_id, settings=None):
        yield ledgers.setdefault(tenant_id, FakeLedger())

    monkeypatch.setattr(routes, "postgres_invitation_ledger", ledger_for)
    app.state.org_directory = directory

    def as_user(who: AuthenticatedUser = SUPERVISOR) -> TestClient:
        app.dependency_overrides.clear()
        app.dependency_overrides[current_user] = lambda: who
        app.dependency_overrides[org_invitations_dependency] = lambda: invites
        app.dependency_overrides[usage_ledger_dependency] = lambda: usage
        app.dependency_overrides[org_names_dependency] = lambda: names
        app.dependency_overrides[settings_dependency] = lambda: Settings(_env_file=None)
        return TestClient(app, raise_server_exceptions=False)

    yield SimpleNamespace(
        invites=invites,
        usage=usage,
        names=names,
        directory=directory,
        ledgers=ledgers,
        as_user=as_user,
    )
    app.dependency_overrides.clear()
    app.state.org_directory = None


def invite(client, tenant, *pairs):
    return client.post(
        f"/platform/organizations/{tenant}/invitations",
        json={"invitations": [{"email": e, "role": r} for e, r in pairs]},
    )


def test_the_supervisor_chooses_the_organization_and_the_invitation_goes_to_it_and_to_no_other(
    world,
) -> None:
    client = world.as_user()

    to_acme = invite(client, ACME, ("new.person@acme.io", "admin"))
    to_beta = invite(client, BETA, ("other@beta.io", "member"))

    assert to_acme.status_code == to_beta.status_code == 200
    assert world.invites.sent == [
        (ACME, "new.person@acme.io", "admin", SUPERVISOR_ID),
        (BETA, "other@beta.io", "member", SUPERVISOR_ID),
    ]
    assert world.directory.asked == [
        ACME,
        BETA,
    ]  # who is already a member is read for the chosen organization only


def test_a_person_with_no_account_is_invited_without_asking_whether_they_have_one(world) -> None:
    answer = invite(world.as_user(), ACME, ("brand.new@acme.io", "member"))

    assert [r["status"] for r in answer.json()["results"]] == ["sent"]
    assert (
        world.invites.accounts_checked == []
    )  # the account rule is the administrators', not the supervisor's


def test_the_supervisor_can_make_the_first_administrator_of_an_organization(world) -> None:
    assert (
        invite(world.as_user(), ACME, ("first.admin@acme.io", "admin")).json()["results"][0]["role"]
        == "admin"
    )


def test_each_address_gets_its_own_result(world) -> None:
    world.invites.refuse = {"bounce@acme.io"}
    world.invites.existing[ACME] = [
        InvitationInfo(
            "invitation_90", "waiting@acme.io", "pending", "2026-12-01", "2026-11-01", "u"
        )
    ]

    answer = invite(
        world.as_user(),
        ACME,
        ("ann@acme.io", "member"),  # already a member
        ("waiting@acme.io", "member"),  # already invited
        ("bounce@acme.io", "member"),  # WorkOS refuses
        ("fine@acme.io", "member"),
        ("FINE@acme.io", "member"),  # the same again
    )

    assert [r["status"] for r in answer.json()["results"]] == [
        "already_member",
        "already_invited",
        "failed",
        "sent",
        "duplicate",
    ]
    assert answer.json()["sent"] == 1


def test_the_role_shown_next_to_the_pending_invitation_is_kept_for_that_organization(world) -> None:
    invite(world.as_user(), ACME, ("a@acme.io", "admin"))

    assert world.ledgers[ACME].rows == [("invitation_1", "a@acme.io", "admin", SUPERVISOR_ID)]
    assert BETA not in world.ledgers


def test_a_new_customer_that_has_used_nothing_yet_can_be_invited_to_if_workos_knows_it(
    world,
) -> None:
    world.names.known = {"org_newcustomer": "New Customer"}

    assert (
        invite(world.as_user(), "org_newcustomer", ("founder@new.io", "admin")).status_code == 200
    )
    assert invite(world.as_user(), "org_ghost", ("x@y.io", "admin")).status_code == 404


@pytest.mark.parametrize("tenant", [PLATFORM_ORG, "org_ghost"])
def test_nobody_is_invited_to_the_platform_organization_or_one_that_does_not_exist(
    world, tenant
) -> None:
    answer = invite(world.as_user(), tenant, ("a@b.io", "member"))

    assert answer.status_code == 404 and world.invites.sent == []


@pytest.mark.parametrize(
    "body",
    [
        {"invitations": [{"email": "not an address", "role": "member"}]},
        {"invitations": [{"email": "a@b.io", "role": "owner-of-everything"}]},
        {"invitations": []},
    ],
)
def test_a_request_that_makes_no_sense_is_refused_whole(world, body) -> None:
    answer = world.as_user().post(f"/platform/organizations/{ACME}/invitations", json=body)

    assert answer.status_code == 422 and world.invites.sent == []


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
def test_nobody_but_the_supervisor_invites_through_this_route(world, who) -> None:
    answer = invite(world.as_user(who), ACME, ("a@b.io", "member"))

    assert answer.status_code == 403 and world.invites.sent == []


def test_the_log_names_who_invited_to_which_organization_and_the_domain_never_the_address(
    world, caplog
) -> None:
    with caplog.at_level(logging.INFO):
        invite(world.as_user(), ACME, ("secret.person@private-domain.io", "admin"))

    text = "\n".join(r.getMessage() + str(getattr(r, "fields", "")) for r in caplog.records)
    assert (
        "platform_invitation_sent" in text
        and SUPERVISOR_ID in text
        and ACME in text
        and "private-domain.io" in text
    )
    assert "secret.person" not in text


def test_without_workos_authentication_there_is_nobody_to_ask_and_it_says_so(world) -> None:
    app.state.org_directory = None

    assert invite(world.as_user(), ACME, ("a@b.io", "member")).status_code == 503
