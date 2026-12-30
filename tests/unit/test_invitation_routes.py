"""Inviting people from the app, each with their own role: the routes, and the WorkOS adapter behind them."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from workos.exceptions import BadRequestException, NotFoundException

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    invitation_ledger_dependency,
    org_directory_dependency,
    org_invitations_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Member
from ai_engineer_lab.api.org_invitations import (
    InvitationInfo,
    InvitationRefused,
    WorkOSOrgInvitations,
)
from ai_engineer_lab.authz import AuthenticatedUser, RoleBackend, set_backend

pytestmark = pytest.mark.unit

ORG = "org_01ABC"
ADMIN = AuthenticatedUser("root", ORG, "admin", membership_id="om_root")
MEMBER = AuthenticatedUser("bob", ORG, "member", membership_id="om_bob")


def info(n: int, email: str, state: str = "pending", org: str = ORG) -> InvitationInfo:
    return InvitationInfo(
        f"invitation_{n}", email, state, "2026-12-01T00:00:00Z", f"2026-11-0{n}T00:00:00Z", "root"
    )


class FakeInvitations:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.existing: list[InvitationInfo] = []
        self.foreign: set[str] = set()  # invitation ids that belong to another organization
        self.refuse: set[str] = set()
        self.fail: Exception | None = None
        self.revoked: list[str] = []
        self.resent: list[str] = []
        self.resend_refused = False
        self.accounts: set[str] | None = None  # who has a WorkOS account; None: everyone does
        self.lookup_fails = False

    async def account_exists(self, email):
        if self.lookup_fails:
            raise ConnectionError("workos down password=hunter2")
        return self.accounts is None or email in self.accounts

    async def send(self, organization_id, email, role, inviter_user_id):
        if self.fail:
            raise self.fail
        if email in self.refuse:
            raise InvitationRefused("BadRequestException")
        self.sent.append((email, role, inviter_user_id))
        return info(len(self.sent) + 50, email)

    async def listing(self, organization_id):
        if self.fail:
            raise self.fail
        return list(self.existing)

    async def revoke(self, organization_id, invitation_id):
        if invitation_id in self.foreign:
            return None
        self.revoked.append(invitation_id)
        return info(1, "x@y.io", "revoked")

    async def resend(self, organization_id, invitation_id):
        if invitation_id in self.foreign:
            return None
        if self.resend_refused:
            raise InvitationRefused("BadRequestException")
        self.resent.append(invitation_id)
        return info(1, "x@y.io")


class FakeLedger:
    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, str, str]] = {}

    def record(self, invitation_id, email, role, invited_by):
        self.rows[invitation_id] = (email, role, invited_by)

    def roles(self, ids):
        return {i: self.rows[i][1] for i in ids if i in self.rows}


class FakeDirectory:
    def __init__(self) -> None:
        self.people = [Member("u1", "om_1", "Ann", "ann@acme.io", "member")]
        self.fail: Exception | None = None

    async def members(self, organization_id, *, refresh=False):
        if self.fail:
            raise self.fail
        return list(self.people)


class Harness:
    def __init__(self) -> None:
        self.who = ADMIN
        self.invites = FakeInvitations()
        self.ledger: FakeLedger | None = FakeLedger()
        self.directory = FakeDirectory()
        app.dependency_overrides[current_user] = lambda: self.who
        app.dependency_overrides[tenant_id_dependency] = lambda: ORG
        app.dependency_overrides[org_invitations_dependency] = lambda: self.invites
        app.dependency_overrides[invitation_ledger_dependency] = lambda: self.ledger
        app.dependency_overrides[org_directory_dependency] = lambda: self.directory
        set_backend(RoleBackend())
        self.http = TestClient(app)

    def as_(self, who):
        self.who = who
        return self.http

    def invite(self, *pairs: tuple[str, str], who=ADMIN):
        return self.as_(who).post(
            "/org/invitations", json={"invitations": [{"email": e, "role": r} for e, r in pairs]}
        )


@pytest.fixture
def h(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    def off():
        return SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)

    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    harness = Harness()
    yield harness
    app.dependency_overrides.clear()


# ── sending ──────────────────────────────────────────────────────────────────


def test_several_people_are_invited_at_once_each_with_their_own_role(h) -> None:
    answer = h.invite(("a@acme.io", "admin"), ("b@acme.io", "member"), ("c@acme.io", "member"))

    assert answer.status_code == 200 and answer.json()["sent"] == 3
    assert h.invites.sent == [
        ("a@acme.io", "admin", "root"),
        ("b@acme.io", "member", "root"),
        ("c@acme.io", "member", "root"),
    ]  # the inviter is recorded, and every role is its own
    assert [(r["email"], r["role"], r["status"]) for r in answer.json()["results"]] == [
        ("a@acme.io", "admin", "sent"),
        ("b@acme.io", "member", "sent"),
        ("c@acme.io", "member", "sent"),
    ]
    assert {v[1] for v in h.ledger.rows.values()} == {
        "admin",
        "member",
    }  # remembered, so the list can show it


def test_every_address_gets_its_own_result_and_one_bad_one_costs_the_others_nothing(h) -> None:
    h.invites.existing = [info(1, "pending@acme.io")]
    h.invites.refuse = {"bounce@acme.io"}

    answer = h.invite(
        ("ann@acme.io", "member"),  # already a member
        ("pending@acme.io", "member"),  # already invited
        ("bounce@acme.io", "member"),  # WorkOS refuses
        ("new@acme.io", "admin"),
        ("NEW@acme.io", "member"),  # the same address again, in another case
    )

    assert [(r["email"], r["status"]) for r in answer.json()["results"]] == [
        ("ann@acme.io", "already_member"),
        ("pending@acme.io", "already_invited"),
        ("bounce@acme.io", "failed"),
        ("new@acme.io", "sent"),
        ("new@acme.io", "duplicate"),
    ]
    assert h.invites.sent == [
        ("new@acme.io", "admin", "root")
    ]  # the first role wins, nothing is sent twice
    assert answer.json()["sent"] == 1


def test_an_expired_invitation_does_not_block_a_new_one(h) -> None:
    h.invites.existing = [info(1, "late@acme.io", "expired")]
    assert h.invite(("late@acme.io", "member")).json()["results"][0]["status"] == "sent"


def test_addresses_are_cleaned_and_a_bad_request_is_refused_whole(h) -> None:
    assert (
        h.invite(("  Mixed.Case@Acme.IO ", "member")).json()["results"][0]["email"]
        == "mixed.case@acme.io"
    )
    assert h.invite(("not-an-email", "member")).status_code == 422
    assert h.invite(("a@b", "member")).status_code == 422
    assert (
        h.invite(("a@acme.io, b@acme.io", "member")).status_code == 422
    )  # a pasted list is not one address
    assert h.invite(("a@acme.io", "student")).status_code == 422  # a role the app has no rules for
    assert h.invite(("a@acme.io", "owner")).status_code == 422
    assert h.http.post("/org/invitations", json={"invitations": []}).status_code == 422
    many = [{"email": f"p{n}@acme.io", "role": "member"} for n in range(51)]
    assert h.http.post("/org/invitations", json={"invitations": many}).status_code == 422
    assert len(h.invites.sent) == 1  # only the first, valid request sent anything


def test_only_an_administrator_may_use_any_of_it(h) -> None:
    assert h.invite(("a@acme.io", "admin"), who=MEMBER).status_code == 403
    assert h.as_(MEMBER).get("/org/invitations").status_code == 403
    assert h.as_(MEMBER).post("/org/invitations/invitation_1/resend").status_code == 403
    assert h.as_(MEMBER).delete("/org/invitations/invitation_1").status_code == 403
    assert h.invites.sent == [] and h.invites.revoked == []


def test_an_invitation_still_goes_out_when_the_record_of_it_cannot_be_kept(h) -> None:
    h.ledger = None  # the database is unreachable
    answer = h.invite(("a@acme.io", "admin"))
    assert answer.json()["sent"] == 1 and h.invites.sent

    class Broken(FakeLedger):
        def record(self, *a):
            raise RuntimeError("disk")

    h.ledger = Broken()
    assert h.invite(("b@acme.io", "member")).json()["sent"] == 1


def test_a_workos_outage_is_a_503_not_a_partial_success_and_sends_nothing(h) -> None:
    h.directory.fail = TimeoutError()
    assert h.invite(("a@acme.io", "member")).status_code == 503
    h.directory.fail = None
    h.invites.fail = TimeoutError()
    assert h.invite(("a@acme.io", "member")).status_code == 503
    assert h.invites.sent == []


def test_a_failure_while_sending_is_reported_for_that_address_only(h) -> None:
    class Flaky(FakeInvitations):
        async def send(self, organization_id, email, role, inviter_user_id):
            if email.startswith("bad"):
                raise TimeoutError()
            return await super().send(organization_id, email, role, inviter_user_id)

    h.invites = Flaky()
    answer = h.invite(("bad@acme.io", "member"), ("good@acme.io", "member"))
    assert [r["status"] for r in answer.json()["results"]] == ["failed", "sent"]


def test_the_log_names_the_domain_never_the_address(h, caplog) -> None:
    with caplog.at_level(logging.INFO):
        h.invite(("secret.person@acme.io", "member"))
    text = "\n".join(r.getMessage() + str(getattr(r, "fields", "")) for r in caplog.records)
    assert "secret.person" not in text and "org_invitation_sent" in text and "acme.io" in text


# ── the open invitations ─────────────────────────────────────────────────────


def test_the_list_shows_open_and_expired_invitations_with_the_role_and_never_the_link(h) -> None:
    h.invites.existing = [
        info(1, "a@acme.io"),
        info(2, "b@acme.io", "expired"),
        info(3, "c@acme.io", "accepted"),
        info(4, "d@acme.io", "revoked"),
    ]
    h.ledger.rows["invitation_1"] = (
        "a@acme.io",
        "admin",
        "root",
    )  # sent from here; invitation_2 was not

    body = h.as_(ADMIN).get("/org/invitations").json()

    assert [(i["email"], i["state"], i["role"]) for i in body] == [
        ("b@acme.io", "expired", None),
        ("a@acme.io", "pending", "admin"),
    ]
    assert all(
        set(i) == {"id", "email", "role", "state", "expires_at", "created_at", "invited_by"}
        for i in body
    )


def test_resend_and_revoke_work_on_the_organizations_own_invitations_only(h) -> None:
    assert h.as_(ADMIN).post("/org/invitations/invitation_7/resend").status_code == 200
    assert h.invites.resent == ["invitation_7"]
    assert h.as_(ADMIN).delete("/org/invitations/invitation_7").status_code == 204
    assert h.invites.revoked == ["invitation_7"]

    h.invites.foreign = {
        "invitation_9"
    }  # another organization's: indistinguishable from one that does not exist
    assert h.as_(ADMIN).post("/org/invitations/invitation_9/resend").status_code == 404
    assert h.as_(ADMIN).delete("/org/invitations/invitation_9").status_code == 404
    assert h.as_(ADMIN).delete("/org/invitations/../../org").status_code in (404, 405, 422)
    assert h.as_(ADMIN).delete("/org/invitations/not_an_id").status_code == 422


def test_an_invitation_that_cannot_be_resent_says_to_send_a_new_one(h) -> None:
    h.invites.resend_refused = True
    answer = h.as_(ADMIN).post("/org/invitations/invitation_7/resend")
    assert answer.status_code == 409 and "new one" in answer.json()["detail"]


# ── the WorkOS adapter ───────────────────────────────────────────────────────


class FakeUsers:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.owner: dict[str, str] = {"invitation_mine": ORG, "invitation_other": "org_OTHER"}
        self.bad = False

    def _inv(self, id_: str, org: str, email="x@acme.io", state="pending"):
        return SimpleNamespace(
            id=id_,
            email=email,
            state=state,
            expires_at="e",
            created_at="c",
            organization_id=org,
            inviter_user_id="u",
        )

    async def send_invitation(self, **kwargs):
        self.calls.append(("send", kwargs))
        if self.bad:
            raise BadRequestException(httpx.Response(400), {"message": "already a member"})
        return self._inv("invitation_new", ORG, kwargs["email"])

    async def list_invitations(self, **kwargs):
        self.calls.append(("list", kwargs))
        data = [self._inv("invitation_mine", ORG), self._inv("invitation_other", "org_OTHER")]
        return SimpleNamespace(data=data, list_metadata=SimpleNamespace(after=None))

    async def get_invitation(self, invitation_id):
        if invitation_id not in self.owner:
            raise NotFoundException(httpx.Response(404), {"message": "no"})
        return self._inv(invitation_id, self.owner[invitation_id])

    async def revoke_invitation(self, invitation_id):
        self.calls.append(("revoke", invitation_id))
        return self._inv(invitation_id, ORG, state="revoked")

    async def resend_invitation(self, invitation_id):
        self.calls.append(("resend", invitation_id))
        return self._inv(invitation_id, ORG)


def adapter():
    users = FakeUsers()
    return WorkOSOrgInvitations(SimpleNamespace(user_management=users), timeout=0.5), users


def test_the_adapter_sends_with_the_role_the_inviter_and_an_expiry() -> None:
    inv, users = adapter()
    sent = asyncio.run(inv.send(ORG, "a@acme.io", "admin", "user_1"))
    assert sent.id == "invitation_new"
    _, kwargs = users.calls[0]
    assert kwargs == {
        "email": "a@acme.io",
        "organization_id": ORG,
        "expires_in_days": 7,
        "inviter_user_id": "user_1",
        "role_slug": "admin",
    }
    assert not hasattr(sent, "token") and not hasattr(
        sent, "accept_invitation_url"
    )  # the link is never carried along


def test_the_adapter_turns_a_refusal_into_one_exception_without_the_detail() -> None:
    inv, users = adapter()
    users.bad = True
    with pytest.raises(InvitationRefused) as raised:
        asyncio.run(inv.send(ORG, "a@acme.io", "member", "u"))
    assert "already a member" not in str(raised.value)


def test_the_adapter_lists_only_this_organizations_invitations() -> None:
    inv, _ = adapter()
    assert [i.id for i in asyncio.run(inv.listing(ORG))] == ["invitation_mine"]


def test_the_adapter_never_touches_another_organizations_invitation() -> None:
    inv, users = adapter()
    assert asyncio.run(inv.revoke(ORG, "invitation_other")) is None
    assert asyncio.run(inv.resend(ORG, "invitation_other")) is None
    assert asyncio.run(inv.revoke(ORG, "invitation_missing")) is None
    assert not [c for c in users.calls if c[0] in ("revoke", "resend")]  # not even attempted
    assert asyncio.run(inv.revoke(ORG, "invitation_mine")).state == "revoked"


# ── only the platform supervisor brings in a person who has no account ───────


def test_an_administrator_cannot_invite_a_person_who_has_no_account_and_nothing_is_sent_for_them(
    h,
) -> None:
    h.invites.accounts = {"known@elsewhere.io"}

    answer = h.invite(("known@elsewhere.io", "member"), ("brand.new@acme.io", "admin"))

    results = {r["email"]: r for r in answer.json()["results"]}
    assert results["known@elsewhere.io"]["status"] == "sent"
    assert results["brand.new@acme.io"]["status"] == "no_account"
    assert "Ask the platform supervisor" in results["brand.new@acme.io"]["detail"]
    assert [email for email, _, _ in h.invites.sent] == ["known@elsewhere.io"]
    assert answer.json()["sent"] == 1


def test_a_person_already_in_the_organization_is_still_just_a_member_not_a_missing_account(
    h,
) -> None:
    h.invites.accounts = set()  # WorkOS knows nobody

    answer = h.invite(("ann@acme.io", "member"))  # Ann is already a member

    assert answer.json()["results"][0]["status"] == "already_member"


def test_an_address_that_is_new_stays_refused_whatever_role_is_asked_for(h) -> None:
    h.invites.accounts = set()

    answer = h.invite(("a@new.io", "admin"), ("b@new.io", "member"))

    assert [r["status"] for r in answer.json()["results"]] == ["no_account", "no_account"]
    assert h.invites.sent == []


def test_when_workos_cannot_say_whether_an_account_exists_nothing_is_sent_and_the_reason_stays_out_of_the_answer(
    h,
) -> None:
    h.invites.lookup_fails = True

    answer = h.invite(("a@new.io", "member"))

    assert [r["status"] for r in answer.json()["results"]] == [
        "failed"
    ]  # fail closed: not "no account", and not sent
    assert h.invites.sent == [] and "hunter2" not in answer.text


def test_the_refusal_is_logged_with_the_domain_and_never_the_address(h, caplog) -> None:
    h.invites.accounts = set()
    with caplog.at_level(logging.INFO):
        h.invite(("secret.person@private-domain.io", "member"))

    text = "\n".join(r.getMessage() + str(getattr(r, "fields", "")) for r in caplog.records)
    assert "org_invitation_refused_no_account" in text and "private-domain.io" in text
    assert "secret.person" not in text
