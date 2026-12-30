"""An owner's request for an agent, and the agent an administrator builds or deletes for it.

An owner asks (``create_agent`` / ``delete_agent``), an administrator approves, then builds or deletes the agent naming the
request (``request_id``): the request is marked done with the agent and the time. A request that is not approved, is of the
other kind, is for another workspace, names another agent, or was already carried out is refused before anything changes.
"""

from __future__ import annotations

import contextlib

import pytest
from test_workspace_agents import lab  # noqa: F401
from test_workspace_routes import ALICE, BOB, DAN, ORG, h  # noqa: F401

from ai_engineer_lab.api import agent_routes
from ai_engineer_lab.api.dependencies import (
    access_request_store_dependency,
    invitation_ledger_dependency,
    org_invitations_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.persistence.access_requests import AccessRequestStore

pytestmark = pytest.mark.integration


@pytest.fixture
def req(lab, monkeypatch):  # noqa: F811
    store = AccessRequestStore(lab.h.chat.connection, ORG)
    store.setup()

    @contextlib.contextmanager
    def same_database(tenant, settings=None, conn_string=None):
        yield store

    monkeypatch.setattr(agent_routes, "postgres_access_requests", same_database)
    app.dependency_overrides[access_request_store_dependency] = lambda: store
    app.dependency_overrides[org_invitations_dependency] = lambda: None
    app.dependency_overrides[invitation_ledger_dependency] = lambda: None
    lab.requests = store
    return lab


def ask(env, pid, kind, **fields):
    body = {"kind": kind, "reason": "The team needs this every month", **fields}
    made = env.as_(DAN).post(f"/projects/{pid}/access-requests", json=body)
    assert made.status_code == 201, made.text
    return made.json()["id"]


def approve(env, request_id):
    done = env.as_(ALICE).post(f"/access-requests/{request_id}/approve")
    assert done.status_code == 200, done.text


def ask_for_agent(env, pid):
    return ask(
        env,
        pid,
        "create_agent",
        agent_name="Ledger helper",
        agent_purpose="Answers the month-end close checklist questions.",
    )


def test_building_the_agent_for_an_approved_request_marks_it_done(req) -> None:
    pid = req.workspace()
    request_id = ask_for_agent(req, pid)
    approve(req, request_id)
    made = req.create("ledger", pid, request_id=request_id)
    assert made.status_code == 201, made.text
    row = req.requests.get(request_id)
    assert (row.status, row.fulfilled_agent) == ("approved", "ledger") and row.fulfilled_at
    seen = req.as_(DAN).get("/access-requests/mine").json()[0]
    assert (seen["fulfilled_agent"], seen["outcome"]) == ("ledger", "agent_to_build")
    assert seen["fulfilled_at"] is not None
    # Members of the workspace now run it.
    assert "ledger" in req.names(BOB)


def test_a_request_that_does_not_fit_is_refused_before_anything_is_built(req) -> None:
    pid = req.workspace()
    other = req.h.project("Legal")
    pending = ask_for_agent(req, pid)
    before = req.names(ALICE)
    refused = req.create("ledger", pid, request_id=pending)
    assert refused.status_code == 409 and "approved" in refused.json()["detail"]
    approved = ask(
        req, pid, "create_agent", agent_name="Other", agent_purpose="Does something else."
    )
    approve(req, approved)
    assert req.create("ledger", other, request_id=approved).status_code == 422  # another workspace
    assert (
        req.create("ledger", None, request_id=approved).status_code == 422
    )  # not in the workspace at all
    assert req.create("ledger", pid, request_id="req_" + "0" * 16).status_code == 404
    assert req.names(ALICE) == before  # nothing was built, no WorkOS resource left behind


def test_a_request_is_carried_out_once(req) -> None:
    pid = req.workspace()
    request_id = ask_for_agent(req, pid)
    approve(req, request_id)
    assert req.create("ledger", pid, request_id=request_id).status_code == 201
    again = req.create("second", pid, request_id=request_id)
    assert again.status_code == 409 and "already" in again.json()["detail"]
    assert "second" not in req.names(ALICE)


def test_creating_without_a_request_still_works_as_before(req) -> None:
    pid = req.workspace()
    assert req.create("ledger", pid).status_code == 201
    # A workspace is part of every agent now: with none it is refused, whatever the request.
    assert req.create("shared").status_code == 422


def test_deleting_the_agent_for_an_approved_request_marks_it_done(req) -> None:
    pid = req.workspace()
    assert req.create("ledger", pid).status_code == 201
    request_id = ask(req, pid, "delete_agent", agent_name="ledger")
    approve(req, request_id)
    gone = req.as_(ALICE).delete(f"/agents/ledger?confirm=ledger&request_id={request_id}")
    assert gone.status_code == 200, gone.text
    row = req.requests.get(request_id)
    assert (row.fulfilled_agent, row.kind) == ("ledger", "delete_agent") and row.fulfilled_at
    assert "ledger" not in req.names(ALICE)


def test_a_deletion_request_for_another_agent_or_of_the_other_kind_deletes_nothing(req) -> None:
    pid = req.workspace()
    assert req.create("ledger", pid).status_code == 201
    assert req.create("payroll", pid).status_code == 201
    request_id = ask(req, pid, "delete_agent", agent_name="payroll")
    approve(req, request_id)
    wrong = req.as_(ALICE).delete(f"/agents/ledger?confirm=ledger&request_id={request_id}")
    assert wrong.status_code == 422
    creation = ask_for_agent(req, pid)
    approve(req, creation)
    kind = req.as_(ALICE).delete(f"/agents/ledger?confirm=ledger&request_id={creation}")
    assert kind.status_code == 422
    assert "ledger" in req.names(ALICE)
    pending = ask(req, pid, "delete_agent", agent_name="ledger")
    unapproved = req.as_(ALICE).delete(f"/agents/ledger?confirm=ledger&request_id={pending}")
    assert unapproved.status_code == 409 and "ledger" in req.names(ALICE)


def test_only_administrators_build_or_delete_agents_even_with_an_approved_request(req) -> None:
    pid = req.workspace()
    request_id = ask_for_agent(req, pid)
    approve(req, request_id)
    body = {
        "name": "ledger",
        "description": "Answers questions about ledger",
        "instructions": "You are the ledger agent.",
        "project_id": pid,
        "request_id": request_id,
    }
    assert (
        req.as_(DAN).post("/agents", json=body).status_code == 403
    )  # the requesting owner cannot build it
    assert req.requests.get(request_id).fulfilled_at is None
