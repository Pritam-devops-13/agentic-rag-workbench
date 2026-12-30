"""Requests an owner makes of an administrator, over HTTP: the real routes and PostgreSQL store, with the fake WorkOS of the
workspace tests (docs/access_requests.md).

What these pin down: only an owner of the workspace (or an administrator) can ask; everyone sees only their own requests;
only an administrator sees all and decides; approving carries the request out (a role for a member, an invitation plus a
role at first sign-in for a newcomer, the end of a role, a note about an agent to build); rejecting changes nothing; a
request is decided once; the decision and who made it stay on the row; and a decision whose effect fails goes back to
pending.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
from test_workspace_routes import ALICE, BOB, CARA, DAN, EVE, ORG, h  # noqa: F401

from ai_engineer_lab.api import access_request_routes
from ai_engineer_lab.api.dependencies import (
    access_request_store_dependency,
    invitation_ledger_dependency,
    org_invitations_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_invitations import InvitationInfo, InvitationRefused
from ai_engineer_lab.persistence.access_requests import AccessRequestStore

pytestmark = pytest.mark.integration


class FakeInvitations:
    def __init__(self) -> None:
        self.sent: list[InvitationInfo] = []
        self.roles: list[str] = []
        self.fail: Exception | None = None
        self.accounts: set[str] | None = None  # who has a WorkOS account; None: everyone does

    async def account_exists(self, email: str) -> bool:
        return self.accounts is None or email in self.accounts

    async def send(self, organization_id: str, email: str, role: str, inviter_user_id: str):
        if self.fail is not None:
            raise self.fail
        info = InvitationInfo(
            f"invitation_{len(self.sent) + 1:04d}", email, "pending", "2030-01-01", "2026-11-03"
        )
        self.sent.append(info)
        self.roles.append(role)
        return info

    async def listing(self, organization_id: str):
        return list(self.sent)


@pytest.fixture
def r(h):  # noqa: F811
    """The workspace harness plus the request store and a fake invitation service."""
    store = AccessRequestStore(h.chat.connection, ORG)
    store.setup()
    h.requests = store
    h.invitations = FakeInvitations()
    app.dependency_overrides[access_request_store_dependency] = lambda: store
    app.dependency_overrides[org_invitations_dependency] = lambda: h.invitations
    app.dependency_overrides[invitation_ledger_dependency] = lambda: None
    return h


def workspace(r, owner=DAN, members=(BOB,)) -> str:
    """A workspace where ``owner`` is its owner and ``members`` are plain members."""
    pid = r.project("Finance", editor=members)
    made = r.as_(ALICE).post(
        f"/projects/{pid}/members", json={"user_id": owner.user_id, "role": "owner"}
    )
    assert made.status_code == 200, made.text
    return pid


def ask(r, pid, who=DAN, **body):
    payload = {"reason": "Cara joins the audit this quarter", **body}
    return r.as_(who).post(f"/projects/{pid}/access-requests", json=payload)


def add(r, pid, email="cara@x.io", **extra):
    return ask(r, pid, kind="add_member", subject_email=email, **extra)


# ── asking ───────────────────────────────────────────────────────────────────


def test_an_owner_asks_and_it_waits_for_an_administrator(r) -> None:
    pid = workspace(r)
    made = add(r, pid)
    assert made.status_code == 201, made.text
    body = made.json()
    assert (body["kind"], body["status"], body["project_name"]) == (
        "add_member",
        "pending",
        "Finance",
    )
    assert body["requester_id"] == "dan" and body["subject_email"] == "cara@x.io"
    assert body["decided_by"] is None and body["outcome"] is None
    # Asking changed nobody's access.
    assert r.w.roles[("project", pid)].get("om_cara") is None


def test_a_member_or_a_stranger_cannot_ask(r) -> None:
    pid = workspace(r)
    assert add(r, pid, who=BOB).status_code == 403  # a member of the workspace, not an owner
    assert add(r, pid, who=EVE).status_code == 404  # no role: the workspace is not theirs to know
    assert r.requests.list_all() == []


def test_an_owner_cannot_ask_about_another_teams_workspace(r) -> None:
    mine = workspace(r)
    other = r.project("Legal")
    assert add(r, mine).status_code == 201
    assert add(r, other).status_code == 404


def test_a_reason_is_required_and_each_kind_needs_its_details(r) -> None:
    pid = workspace(r)
    post = lambda **b: r.as_(DAN).post(f"/projects/{pid}/access-requests", json=b)  # noqa: E731
    assert post(kind="add_member", subject_email="cara@x.io").status_code == 422  # no reason
    assert post(kind="add_member", subject_email="cara@x.io", reason="no").status_code == 422
    assert post(kind="add_member", reason="Needs access please").status_code == 422  # no one named
    assert (
        post(kind="add_member", subject_email="nonsense", reason="Needs access please").status_code
        == 422
    )
    assert post(kind="remove_member", reason="Left the team").status_code == 422
    assert post(kind="create_agent", agent_name="Ledger", reason="We need it").status_code == 422
    assert post(kind="something_else", reason="Needs access please").status_code == 422


def test_the_same_open_request_is_not_taken_twice(r) -> None:
    pid = workspace(r)
    assert add(r, pid).status_code == 201
    again = add(r, pid)
    assert again.status_code == 409
    assert len(r.requests.list_all()) == 1


def test_a_person_who_already_has_a_role_is_not_asked_for_again(r) -> None:
    pid = workspace(r, members=(BOB,))
    assert add(r, pid, email="bob@x.io").status_code == 409


# ── seeing ───────────────────────────────────────────────────────────────────


def test_everyone_sees_only_their_own_requests(r) -> None:
    pid = workspace(r, owner=DAN)
    assert add(r, pid).status_code == 201
    mine = r.as_(DAN).get("/access-requests/mine")
    assert [x["requester_id"] for x in mine.json()] == ["dan"]
    assert r.as_(BOB).get("/access-requests/mine").json() == []
    assert r.as_(CARA).get("/access-requests/mine").json() == []


def test_only_an_administrator_sees_all_and_decides(r) -> None:
    pid = workspace(r)
    made = add(r, pid).json()
    assert r.as_(DAN).get("/access-requests").status_code == 403
    assert r.as_(BOB).get("/access-requests").status_code == 403
    for verb in ("approve", "reject"):
        assert r.as_(DAN).post(f"/access-requests/{made['id']}/{verb}").status_code == 403
    listed = r.as_(ALICE).get("/access-requests").json()
    assert [x["id"] for x in listed] == [made["id"]]
    assert r.as_(ALICE).get("/access-requests?status=approved").json() == []
    assert r.as_(ALICE).get("/access-requests?status=bogus").status_code == 422


# ── approving ────────────────────────────────────────────────────────────────


def test_approving_adds_a_person_already_in_the_organization_as_a_member(r) -> None:
    pid = workspace(r)
    made = add(r, pid, email="cara@x.io").json()
    done = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve", json={"note": "Fine"})
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["status"], body["outcome"], body["decided_by"]) == ("approved", "granted", "alice")
    assert body["decided_at"] is not None and body["decision_note"] == "Fine"
    assert body["waiting_for_sign_in"] is False
    # The role is the member role, not owner, and only in the approved workspace.
    assert r.w.roles[("project", pid)]["om_cara"] == "member"
    assert r.invitations.sent == []
    # The requester sees the decision.
    assert r.as_(DAN).get("/access-requests/mine").json()[0]["status"] == "approved"


def test_approving_for_a_newcomer_sends_an_invitation_and_waits_for_sign_in(r, monkeypatch) -> None:
    pid = workspace(r)
    made = add(r, pid, email="new.hire@x.io", subject_name="New Hire").json()
    done = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").json()
    assert (done["status"], done["outcome"], done["waiting_for_sign_in"]) == (
        "approved",
        "invited",
        True,
    )
    # An organization member, never an administrator, whatever the request said.
    assert r.invitations.roles == ["member"]
    assert [i.email for i in r.invitations.sent] == ["new.hire@x.io"]

    # They accept and sign in for the first time: the approved workspace role is applied, once.
    @contextlib.contextmanager
    def same_database(tenant, settings=None, conn_string=None):
        yield r.requests

    monkeypatch.setattr(access_request_routes, "postgres_access_requests", same_database)
    record = {"email": "New.Hire@x.io", "membership_id": "om_newhire", "tenant_id": ORG}
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(project_access=r.projects)))
    import asyncio

    asyncio.run(access_request_routes.apply_pending_grants(request, record))
    assert r.w.roles[("project", pid)]["om_newhire"] == "member"
    assert r.requests.get(made["id"]).applied_at is not None
    assert r.as_(DAN).get("/access-requests/mine").json()[0]["waiting_for_sign_in"] is False
    # Nothing left to apply: a second sign-in changes nothing.
    r.w.roles[("project", pid)].pop("om_newhire")
    asyncio.run(access_request_routes.apply_pending_grants(request, record))
    assert "om_newhire" not in r.w.roles[("project", pid)]


def test_a_pending_grant_is_only_for_the_person_named(r, monkeypatch) -> None:
    pid = workspace(r)
    made = add(r, pid, email="new.hire@x.io").json()
    r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")

    @contextlib.contextmanager
    def same_database(tenant, settings=None, conn_string=None):
        yield r.requests

    monkeypatch.setattr(access_request_routes, "postgres_access_requests", same_database)
    import asyncio

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(project_access=r.projects)))
    other = {"email": "someone.else@x.io", "membership_id": "om_else", "tenant_id": ORG}
    asyncio.run(access_request_routes.apply_pending_grants(request, other))
    assert "om_else" not in r.w.roles[("project", pid)]
    assert r.requests.get(made["id"]).applied_at is None


def test_an_open_invitation_is_reused_not_sent_again(r) -> None:
    pid = workspace(r)
    r.invitations.sent.append(
        InvitationInfo("invitation_9999", "new.hire@x.io", "pending", "2030-01-01", "2026-11-03")
    )
    made = add(r, pid, email="new.hire@x.io").json()
    done = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").json()
    assert done["outcome"] == "invited"
    assert len(r.invitations.sent) == 1


def test_approving_cannot_bring_in_a_person_who_has_no_account_and_the_request_stays_open(
    r,
) -> None:
    pid = workspace(r)
    r.invitations.accounts = {"someone.else@x.io"}  # cara has no WorkOS account
    made = add(r, pid, email="cara@x.io").json()

    refused = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")

    assert refused.status_code == 409 and "Ask the platform supervisor" in refused.json()["detail"]
    assert r.invitations.sent == []  # nothing was sent
    assert r.requests.get(made["id"]).status == "pending"  # the administrator can still reject it


def test_approving_invites_a_person_who_already_has_an_account(r) -> None:
    pid = workspace(r)
    r.invitations.accounts = {"cara@x.io"}
    made = add(r, pid, email="cara@x.io").json()

    done = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").json()

    assert done["outcome"] == "invited" and len(r.invitations.sent) == 1


def test_approving_a_removal_ends_the_persons_role_in_that_workspace_only(r) -> None:
    pid = workspace(r, members=(BOB, CARA))
    other = r.project("Legal", editor=(BOB,))
    made = ask(r, pid, kind="remove_member", subject_user_id="bob", reason="Moved to Legal").json()
    assert made["subject_email"] == "bob@x.io"
    done = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").json()
    assert (done["status"], done["outcome"]) == ("approved", "removed")
    assert "om_bob" not in r.w.roles[("project", pid)]
    assert r.w.roles[("project", pid)]["om_cara"] == "member"
    assert r.w.roles[("project", other)]["om_bob"] == "member"


def test_an_owner_cannot_ask_to_remove_an_owner_or_a_stranger(r) -> None:
    pid = workspace(r, owner=DAN, members=(BOB,))
    r.as_(ALICE).post(f"/projects/{pid}/members", json={"user_id": "cara", "role": "owner"})
    assert (
        ask(r, pid, kind="remove_member", subject_user_id="cara", reason="Step down").status_code
        == 422
    )
    assert (
        ask(r, pid, kind="remove_member", subject_user_id="eve", reason="Not here").status_code
        == 422
    )


def test_a_member_promoted_to_owner_after_the_request_is_not_removed(r) -> None:
    pid = workspace(r, members=(BOB,))
    made = ask(
        r, pid, kind="remove_member", subject_user_id="bob", reason="Leaving the team"
    ).json()
    r.as_(ALICE).post(f"/projects/{pid}/members", json={"user_id": "bob", "role": "owner"})
    refused = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")
    assert refused.status_code == 409
    assert r.w.roles[("project", pid)]["om_bob"] == "owner"
    assert r.requests.get(made["id"]).status == "pending"


def test_an_agent_request_builds_nothing_and_tells_the_administrator_what_to_build(r) -> None:
    pid = workspace(r)
    made = ask(
        r,
        pid,
        kind="create_agent",
        agent_name="Ledger helper",
        agent_purpose="Answers questions about the month-end close checklist.",
        reason="The team asks the same ten questions every month",
    ).json()
    assert (made["agent_name"], made["status"]) == ("Ledger helper", "pending")
    done = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").json()
    assert (done["status"], done["outcome"]) == ("approved", "agent_to_build")
    assert r.w.roles[("project", pid)] == {
        "om_alice": "owner",
        "om_bob": "member",
        "om_dan": "owner",
    }


# ── rejecting, and deciding once ─────────────────────────────────────────────


def test_rejecting_grants_nothing_and_keeps_who_and_why(r) -> None:
    pid = workspace(r)
    made = add(r, pid).json()
    done = r.as_(ALICE).post(
        f"/access-requests/{made['id']}/reject", json={"note": "Not this quarter"}
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["status"], body["decided_by"], body["decision_note"]) == (
        "rejected",
        "alice",
        "Not this quarter",
    )
    assert body["decided_at"] is not None and body["outcome"] is None
    assert "om_cara" not in r.w.roles[("project", pid)]
    assert r.invitations.sent == []
    seen = r.as_(DAN).get("/access-requests/mine").json()[0]
    assert (seen["status"], seen["decision_note"]) == ("rejected", "Not this quarter")


def test_a_request_is_decided_once(r) -> None:
    pid = workspace(r)
    made = add(r, pid).json()
    assert r.as_(ALICE).post(f"/access-requests/{made['id']}/reject").status_code == 200
    assert r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").status_code == 409
    assert r.as_(ALICE).post(f"/access-requests/{made['id']}/reject").status_code == 409
    assert "om_cara" not in r.w.roles[("project", pid)]
    unknown = "req_" + "0" * 16
    assert r.as_(ALICE).post(f"/access-requests/{unknown}/approve").status_code == 404
    assert r.as_(ALICE).post(f"/access-requests/{unknown}/reject").status_code == 404


def test_a_rejected_request_can_be_asked_again(r) -> None:
    pid = workspace(r)
    made = add(r, pid).json()
    r.as_(ALICE).post(f"/access-requests/{made['id']}/reject")
    assert add(r, pid).status_code == 201


def test_a_request_for_a_deleted_workspace_cannot_be_approved(r) -> None:
    pid = workspace(r)
    made = add(r, pid).json()
    r.store.connection.execute(
        "DELETE FROM tenant_projects WHERE tenant_id = %s AND id = %s", (ORG, pid)
    )
    gone = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")
    assert gone.status_code == 409
    assert r.requests.get(made["id"]).status == "pending"
    assert r.as_(ALICE).post(f"/access-requests/{made['id']}/reject").status_code == 200


# ── when carrying it out fails ───────────────────────────────────────────────


def test_a_failed_invitation_puts_the_request_back_to_pending(r) -> None:
    pid = workspace(r)
    made = add(r, pid, email="new.hire@x.io").json()
    r.invitations.fail = RuntimeError("boom")
    failed = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")
    assert failed.status_code == 503
    row = r.requests.get(made["id"])
    assert (row.status, row.decided_by, row.outcome) == ("pending", None, None)
    # Once WorkOS is back, the same request can be approved.
    r.invitations.fail = None
    assert r.as_(ALICE).post(f"/access-requests/{made['id']}/approve").status_code == 200


def test_a_refused_invitation_is_explained_and_leaves_the_request_pending(r) -> None:
    pid = workspace(r)
    made = add(r, pid, email="new.hire@x.io").json()
    r.invitations.fail = InvitationRefused("already belongs")
    refused = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")
    assert refused.status_code == 409
    assert r.requests.get(made["id"]).status == "pending"


def test_a_workos_outage_while_adding_leaves_the_request_pending(r) -> None:
    pid = workspace(r)
    made = add(r, pid, email="cara@x.io").json()
    r.w.fail = TimeoutError()
    failed = r.as_(ALICE).post(f"/access-requests/{made['id']}/approve")
    assert failed.status_code == 503
    assert r.requests.get(made["id"]).status == "pending"


def test_an_agent_deletion_request_names_the_agent_and_deletes_nothing(r) -> None:
    pid = workspace(r)
    post = lambda **b: r.as_(DAN).post(f"/projects/{pid}/access-requests", json=b)  # noqa: E731
    assert post(kind="delete_agent", reason="It is no longer used").status_code == 422
    made = post(kind="delete_agent", agent_name="Ledger helper", reason="It is no longer used")
    assert made.status_code == 201, made.text
    assert made.json()["agent_name"] == "Ledger helper"
    done = r.as_(ALICE).post(f"/access-requests/{made.json()['id']}/approve").json()
    assert (done["status"], done["outcome"]) == ("approved", "agent_to_delete")
