"""Approving an "add this person" request cannot bring a person with no account to the platform: the supervisor's job."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_engineer_lab.api import access_request_routes as routes
from ai_engineer_lab.api.org_invitations import InvitationInfo, InvitationRefused
from ai_engineer_lab.authz import AuthenticatedUser

pytestmark = pytest.mark.unit

ORG = "org_a"
ADMIN = AuthenticatedUser("root", ORG, "admin")


class Invitations:
    def __init__(self, accounts: set[str] | None = None) -> None:
        self.accounts, self.sent, self.existing = accounts, [], []
        self.lookup_fails = self.refuse = False

    async def account_exists(self, email):
        if self.lookup_fails:
            raise ConnectionError("workos down password=hunter2")
        return self.accounts is None or email in self.accounts

    async def listing(self, organization_id):
        return list(self.existing)

    async def send(self, organization_id, email, role, inviter_user_id):
        if self.refuse:
            raise InvitationRefused("BadRequestException")
        self.sent.append((email, role))
        return InvitationInfo(
            "invitation_1", email, "pending", "2030-01-01", "2026-11-05", inviter_user_id
        )


class Directory:
    def __init__(self, members=()) -> None:
        self.members_ = list(members)

    async def members(self, organization_id, *, refresh=False):
        return self.members_


def approve(invitations, *, email="cara@x.io", members=()):
    request = SimpleNamespace(
        kind="add_member", subject_email=email, project_id="p1", subject_user_id=None
    )
    return routes._carry_out(request, ADMIN, None, Directory(members), invitations, None)  # type: ignore[arg-type]


def test_a_person_with_no_account_cannot_be_invited_by_approving_and_nothing_is_sent() -> None:
    invitations = Invitations(accounts={"someone.else@x.io"})

    with pytest.raises(HTTPException) as refused:
        approve(invitations)

    assert refused.value.status_code == 409
    assert (
        "Ask the platform supervisor" in refused.value.detail
        and "reject the request" in refused.value.detail
    )
    assert invitations.sent == []


def test_a_person_who_already_has_an_account_is_invited() -> None:
    invitations = Invitations(accounts={"cara@x.io"})

    outcome, invitation_id, applied = approve(invitations)

    assert (outcome, invitation_id, applied) == ("invited", "invitation_1", False)
    assert invitations.sent == [("cara@x.io", routes.ORG_MEMBER_ROLE)]


def test_when_workos_cannot_say_nothing_is_sent_and_it_is_a_503_that_leaks_no_reason() -> None:
    invitations = Invitations()
    invitations.lookup_fails = True

    with pytest.raises(HTTPException) as refused:
        approve(invitations)

    assert refused.value.status_code == 503 and "hunter2" not in refused.value.detail
    assert invitations.sent == []


def test_an_open_invitation_is_reused_without_asking_about_the_account() -> None:
    invitations = Invitations(accounts=set())
    invitations.existing = [
        InvitationInfo("invitation_9", "cara@x.io", "pending", "2030-01-01", "2026-11-01", "u")
    ]

    assert approve(invitations)[:2] == ("invited", "invitation_9")
    assert invitations.sent == []
