"""The approval ledger and time-travel retention, through the real routes and the real graph (in-memory checkpointer,
in-memory ledger; the SQL itself is tested in tests/integration/test_hitl_ledger.py)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
import pytest
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import hitl_checkpointer_dependency, hitl_store_dependency
from ai_engineer_lab.api.main import app
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import ai_engineer_lab.graphs.hitl_retention as retention
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.ownership import record_thread_owner
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.graphs.hitl_agent import build_graph

pytestmark = pytest.mark.unit

SETTINGS = Settings(_env_file=None)
RISKY = "publish report"  # high risk: waits for a human
SAFE = "summarize the document"  # low risk: approved at once


def user(user_id: str, role: str = "member", tenant: str = "org_a") -> AuthenticatedUser:
    return AuthenticatedUser(user_id, tenant, role, email=f"{user_id}@example.com")


class Caller:
    def __init__(self) -> None:
        self.current = user("alice")
        app.dependency_overrides[current_user] = lambda: self.current

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.current = who
        return TestClient(app)


@pytest.fixture
def world(monkeypatch, hitl_ledger):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides.clear()
    saver, store = InMemorySaver(), InMemoryStore()
    app.dependency_overrides[hitl_checkpointer_dependency] = lambda: saver
    app.dependency_overrides[hitl_store_dependency] = lambda: store
    yield SimpleNamespace(caller=Caller(), saver=saver, store=store, ledger=hitl_ledger)
    app.dependency_overrides.clear()


def propose(client: TestClient, request: str = RISKY) -> dict:
    response = client.post("/agents/hitl/propose", json={"request": request})
    assert response.status_code == 200, response.text
    return response.json()


def decide(client: TestClient, thread_id: str, decision: str = "approve", **extra):
    return client.post(
        "/agents/hitl/resume", json={"thread_id": thread_id, "decision": decision, **extra}
    )


def row(world, thread_id: str, tenant: str = "org_a"):
    return world.ledger.threads[(tenant, thread_id)]


def events(world, thread_id: str) -> list[str]:
    return [e.event for _, t, e in world.ledger.events if t == thread_id]


# ── what the ledger records ──────────────────────────────────────────────────


def test_a_proposal_is_on_the_ledger_with_who_what_how_risky_and_how_long_time_travel_lasts(
    world,
) -> None:
    alice = world.caller.as_(user("alice"))

    thread_id = propose(alice)["thread_id"]

    thread = row(world, thread_id)
    assert (thread.owner_id, thread.owner_email, thread.owner_role) == (
        "alice",
        "alice@example.com",
        "member",
    )
    assert (thread.request, thread.proposed_action, thread.risk_level) == (RISKY, RISKY, "high")
    assert thread.status == "awaiting_approval" and thread.decision is None
    assert thread.time_travel_days == 7
    assert thread.days_left() == pytest.approx(7, abs=0.01)
    assert events(world, thread_id) == ["proposed"]


def test_a_low_risk_action_approved_automatically_is_recorded_as_run(world) -> None:
    thread_id = propose(world.caller.as_(user("alice")), SAFE)["thread_id"]

    thread = row(world, thread_id)
    assert (thread.status, thread.auto_approved, thread.decision) == (
        "completed",
        True,
        "auto_approved",
    )
    assert thread.executed_action == SAFE and thread.result
    assert events(world, thread_id) == ["proposed", "completed"]


def test_a_decision_records_who_decided_and_what_ran(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]

    assert (
        decide(
            alice, thread_id, "edit", edited_action="publish the draft report", reason="narrower"
        ).status_code
        == 200
    )

    thread = row(world, thread_id)
    assert (thread.status, thread.decision, thread.decided_by, thread.decided_by_role) == (
        "completed",
        "edit",
        "alice",
        "member",
    )
    assert (thread.edited_action, thread.decision_reason) == (
        "publish the draft report",
        "narrower",
    )
    assert thread.executed_action == "publish the draft report"
    assert events(world, thread_id) == ["proposed", "decision", "completed"]


def test_an_empty_edit_is_refused_before_anything_is_recorded(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]

    assert decide(alice, thread_id, "edit").status_code == 422

    assert events(world, thread_id) == ["proposed"] and row(world, thread_id).decision is None


def test_resuming_a_finished_thread_is_a_409_and_records_nothing(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    assert decide(alice, thread_id, "approve").status_code == 200

    again = decide(alice, thread_id, "reject", reason="too late")

    assert again.status_code == 409
    assert (
        "already completed" in again.json()["detail"]
        and "/agents/hitl/rewind" in again.json()["detail"]
    )
    assert (
        row(world, thread_id).decision == "approve"
        and events(world, thread_id).count("decision") == 1
    )


def test_a_rewind_is_recorded_with_its_actor_checkpoint_and_override(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    decide(alice, thread_id, "approve")
    waiting = next(
        c for c in alice.get("/agents/hitl/history", params={"thread_id": thread_id}).json()["checkpoints"]
        if c["next"] == ["request_approval"]
    )  # fmt: skip

    response = alice.post(
        "/agents/hitl/rewind",
        json={
            "thread_id": thread_id,
            "checkpoint_id": waiting["checkpoint_id"],
            "decision": "reject",
            "reason": "second thoughts",
        },
    )

    assert response.status_code == 200 and response.json()["status"] == "rejected"
    thread = row(world, thread_id)
    assert (thread.status, thread.rewind_count, thread.decision, thread.decided_by) == (
        "rejected",
        1,
        "reject",
        "alice",
    )
    rewound = next(e for _, t, e in world.ledger.events if t == thread_id and e.event == "rewound")
    assert (
        rewound.actor_id == "alice"
        and rewound.detail["from_checkpoint_id"] == waiting["checkpoint_id"]
    )
    assert rewound.detail["decision"] == "reject" and rewound.detail["status"] == "rejected"


def test_a_failed_rewind_is_recorded_too(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]

    assert (
        alice.post(
            "/agents/hitl/rewind", json={"thread_id": thread_id, "checkpoint_id": "nope"}
        ).status_code
        == 404
    )

    assert (
        events(world, thread_id) == ["proposed", "rewind_failed"]
        and row(world, thread_id).rewind_count == 0
    )


def test_the_history_shows_the_branches_a_rewind_made(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    decide(alice, thread_id, "approve")
    waiting = next(
        c for c in alice.get("/agents/hitl/history", params={"thread_id": thread_id}).json()["checkpoints"]
        if c["next"] == ["request_approval"]
    )  # fmt: skip
    alice.post(
        "/agents/hitl/rewind",
        json={
            "thread_id": thread_id,
            "checkpoint_id": waiting["checkpoint_id"],
            "decision": "reject",
        },
    )

    checkpoints = alice.get("/agents/hitl/history", params={"thread_id": thread_id}).json()[
        "checkpoints"
    ]

    parents = [c["parent_checkpoint_id"] for c in checkpoints]
    assert len(checkpoints) == 7 and parents.count(waiting["checkpoint_id"]) == 2, (
        "two branches leave the waiting point"
    )
    assert checkpoints[-1]["parent_checkpoint_id"] is None, "the first checkpoint has no parent"
    assert checkpoints[0]["status"] == "rejected", (
        "the newest entry is the tip the thread is at now"
    )


# ── nothing runs that is not on record ───────────────────────────────────────


def test_when_the_ledger_is_down_a_proposal_is_refused_and_nothing_is_executed(world) -> None:
    world.ledger.fail_with = psycopg.OperationalError("connection refused")

    response = world.caller.as_(user("alice")).post("/agents/hitl/propose", json={"request": SAFE})

    assert response.status_code == 503 and response.headers["retry-after"] == "5"
    assert "refused" not in response.text and list(world.saver.storage) == [], "the graph never ran"


def test_a_decision_that_cannot_be_recorded_is_not_applied(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    world.ledger.fail_with = psycopg.OperationalError("down")

    response = decide(alice, thread_id, "approve")

    assert response.status_code == 503
    world.ledger.fail_with = None
    assert (
        alice.get("/agents/hitl/history", params={"thread_id": thread_id}).json()["checkpoints"][0][
            "status"
        ]
        == "awaiting_approval"
    )


# ── who can see what ─────────────────────────────────────────────────────────


def test_each_person_lists_their_own_threads_and_an_administrator_the_whole_organization(
    world,
) -> None:
    a = propose(world.caller.as_(user("alice")))["thread_id"]
    b = propose(world.caller.as_(user("bob")), SAFE)["thread_id"]
    other_tenant = propose(world.caller.as_(user("zoe", tenant="org_b")))["thread_id"]

    mine = world.caller.as_(user("alice")).get("/agents/hitl/threads").json()
    everyone = world.caller.as_(user("root", "admin")).get("/admin/hitl/threads").json()

    assert [t["thread_id"] for t in mine] == [a]
    assert {t["thread_id"] for t in everyone} == {a, b} and other_tenant not in {
        t["thread_id"] for t in everyone
    }
    assert (
        everyone[0]["days_left"] == pytest.approx(7, abs=0.01)
        and everyone[0]["time_travel_days"] == 7
    )


def test_the_organization_wide_list_is_for_administrators_only(world) -> None:
    assert world.caller.as_(user("alice")).get("/admin/hitl/threads").status_code == 403


def test_the_administrator_list_filters_by_status_risk_and_owner(world) -> None:
    pending = propose(world.caller.as_(user("alice")))["thread_id"]
    propose(world.caller.as_(user("bob")), SAFE)
    admin = world.caller.as_(user("root", "admin"))

    assert [
        t["thread_id"]
        for t in admin.get("/admin/hitl/threads", params={"status": "awaiting_approval"}).json()
    ] == [pending]
    assert [
        t["owner_id"] for t in admin.get("/admin/hitl/threads", params={"owner_id": "bob"}).json()
    ] == ["bob"]
    assert len(admin.get("/admin/hitl/threads", params={"risk_level": "low"}).json()) == 1
    assert admin.get("/admin/hitl/threads", params={"status": "nonsense"}).status_code == 422


def test_an_administrator_can_read_a_thread_in_detail_with_its_events_but_not_decide_it(
    world,
) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    decide(alice, thread_id, "approve")
    admin = world.caller.as_(user("root", "admin"))

    detail = admin.get(f"/agents/hitl/threads/{thread_id}")

    assert detail.status_code == 200
    body = detail.json()
    assert body["thread"]["decided_by"] == "alice" and body["thread"]["status"] == "completed"
    assert [(e["event"], e["actor_id"]) for e in body["events"]] == [
        ("proposed", "alice"),
        ("decision", "alice"),
        ("completed", "alice"),
    ]
    assert decide(admin, thread_id, "reject").status_code == 404, (
        "view only: no deciding for someone else"
    )
    assert world.caller.as_(user("bob")).get(f"/agents/hitl/threads/{thread_id}").status_code == 404


# ── deleting a run ───────────────────────────────────────────────────────────


def test_an_owner_deletes_a_run_and_it_is_gone_for_them_and_cannot_be_decided(world) -> None:
    alice = world.caller.as_(user("alice"))
    kept = propose(alice, SAFE)["thread_id"]
    thread_id = propose(alice)["thread_id"]  # still waiting for approval

    assert alice.delete(f"/agents/hitl/threads/{thread_id}").status_code == 204

    mine = alice.get("/agents/hitl/threads").json()
    page = alice.get("/agents/hitl/threads/page").json()["items"]
    assert [t["thread_id"] for t in mine] == [kept] and [t["thread_id"] for t in page] == [kept]
    assert decide(alice, thread_id, "approve").status_code == 404, "no ownership record: not found"
    assert alice.get(f"/agents/hitl/threads/{thread_id}").status_code == 404
    assert row(world, thread_id).executed_action is None, "the pending action never ran"
    assert all(thread_id not in str(key) for key in world.saver.storage), "its checkpoints are gone"


def test_a_deleted_run_stays_on_the_organizations_record_for_administrators(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    alice.delete(f"/agents/hitl/threads/{thread_id}")

    everyone = world.caller.as_(user("root", "admin")).get("/admin/hitl/threads").json()

    deleted = next(t for t in everyone if t["thread_id"] == thread_id)
    assert deleted["deleted_at"] is not None and deleted["owner_id"] == "alice"


def test_only_the_owner_can_delete_a_run_not_another_member_nor_an_administrator(world) -> None:
    thread_id = propose(world.caller.as_(user("alice")))["thread_id"]

    assert (
        world.caller.as_(user("bob")).delete(f"/agents/hitl/threads/{thread_id}").status_code == 404
    )
    assert (
        world.caller.as_(user("root", "admin"))
        .delete(f"/agents/hitl/threads/{thread_id}")
        .status_code
        == 404
    )
    other_org = world.caller.as_(user("zoe", tenant="org_b"))
    assert other_org.delete(f"/agents/hitl/threads/{thread_id}").status_code == 404
    assert row(world, thread_id).deleted_at is None
    assert (
        world.caller.as_(user("alice")).get("/agents/hitl/threads").json()[0]["thread_id"]
        == thread_id
    )


def test_deleting_twice_is_not_found_the_second_time(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]

    assert alice.delete(f"/agents/hitl/threads/{thread_id}").status_code == 204
    assert alice.delete(f"/agents/hitl/threads/{thread_id}").status_code == 404


def test_a_delete_that_cannot_reach_the_ledger_is_refused_and_can_be_repeated(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    world.ledger.fail_with = psycopg.OperationalError("down")

    assert alice.delete(f"/agents/hitl/threads/{thread_id}").status_code == 503

    world.ledger.fail_with = None
    assert alice.get(f"/agents/hitl/threads/{thread_id}").status_code == 200, "still the owner's"
    assert alice.delete(f"/agents/hitl/threads/{thread_id}").status_code == 204


def test_a_run_whose_checkpoints_cannot_be_deleted_is_left_as_it_was(world, monkeypatch) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    monkeypatch.setattr(
        world.saver, "delete_thread", lambda _id: (_ for _ in ()).throw(OSError("x"))
    )

    assert alice.delete(f"/agents/hitl/threads/{thread_id}").status_code == 503
    assert row(world, thread_id).deleted_at is None
    assert alice.get("/agents/hitl/threads").json()[0]["thread_id"] == thread_id


def test_expiry_leaves_a_deleted_run_alone_and_the_ledger_retention_removes_it(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    alice.delete(f"/agents/hitl/threads/{thread_id}")
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)

    assert expire(world).expired == 0 and row(world, thread_id).status == "awaiting_approval"

    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=500)
    gone = retention.expire_due_threads(
        Settings(_env_file=None, hitl_ledger_retention_days=365),
        checkpointer=world.saver,
        store=world.store,
    )
    assert gone.ledger_rows_deleted == 1 and ("org_a", thread_id) not in world.ledger.threads


# ── time travel ends after the configured days ───────────────────────────────


def expire(world, **kw):
    return retention.expire_due_threads(SETTINGS, checkpointer=world.saver, store=world.store, **kw)


def test_after_seven_days_the_checkpoints_are_deleted_and_the_thread_is_expired(
    world, caplog
) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    assert list(world.saver.storage)
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)

    with caplog.at_level(logging.INFO, logger=retention.logger.name):
        report = expire(world)

    assert (report.days, report.expired, report.awaiting_approval) == (7.0, 1, 1)
    assert list(world.saver.storage) == [], "its checkpoints are gone"
    thread = row(world, thread_id)
    assert thread.status == "expired" and thread.days_left() == 0 and thread.expired_at is not None
    expired = next(e for _, t, e in world.ledger.events if t == thread_id and e.event == "expired")
    assert expired.detail["days"] == 7 and expired.detail["was"] == "awaiting_approval"
    assert "days=7.0 threads=1 awaiting_approval=1" in caplog.text, "the number of days is logged"


def test_an_expired_thread_answers_410_everywhere_and_a_pending_approval_never_ran(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)
    expire(world)
    world.ledger.now = lambda: datetime.now(UTC)

    resume = decide(alice, thread_id, "approve")
    history = alice.get("/agents/hitl/history", params={"thread_id": thread_id})
    rewind = alice.post("/agents/hitl/rewind", json={"thread_id": thread_id, "checkpoint_id": "x"})

    assert (resume.status_code, history.status_code, rewind.status_code) == (410, 410, 410)
    assert (
        "7 days" in resume.json()["detail"]
        and "Propose the action again" in resume.json()["detail"]
    )
    assert row(world, thread_id).executed_action is None, (
        "the approval was never given, so nothing ran"
    )
    detail = alice.get(f"/agents/hitl/threads/{thread_id}").json()["thread"]
    assert (detail["status"], detail["days_left"]) == ("expired", 0)


def test_activity_renews_the_window_so_only_idle_threads_expire(world) -> None:
    alice = world.caller.as_(user("alice"))
    busy, idle = propose(alice)["thread_id"], propose(alice)["thread_id"]
    start = datetime.now(UTC)
    world.ledger.now = lambda: start + timedelta(days=6)
    decide(alice, busy, "approve")  # day 6: touched again
    world.ledger.now = lambda: start + timedelta(days=8)

    report = expire(world)

    assert report.expired == 1
    assert row(world, idle).status == "expired" and row(world, busy).status == "completed"
    assert row(world, busy).days_left(start + timedelta(days=8)) == pytest.approx(5, abs=0.01)


def test_expiry_also_forgets_the_executed_marker_and_is_safe_to_run_twice(world) -> None:
    alice = world.caller.as_(user("alice"))
    thread_id = propose(alice)["thread_id"]
    decide(alice, thread_id, "approve")
    assert world.store.search(("idempotency", thread_id))
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)

    first, second = expire(world), expire(world)

    assert (first.expired, second.expired) == (1, 0)
    assert world.store.search(("idempotency", thread_id)) == []
    assert events(world, thread_id).count("expired") == 1


def test_a_thread_that_cannot_be_cleaned_is_left_for_the_next_pass(world, monkeypatch) -> None:
    thread_id = propose(world.caller.as_(user("alice")))["thread_id"]
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)

    with monkeypatch.context() as broken:
        broken.setattr(
            world.saver, "delete_thread", lambda _id: (_ for _ in ()).throw(RuntimeError("busy"))
        )
        report = expire(world)

    assert (report.expired, report.failed) == (0, 1) and row(
        world, thread_id
    ).status == "awaiting_approval"
    assert expire(world).expired == 1, "it is retried, and then ends"


def test_the_api_expires_old_threads_on_its_own_when_nothing_else_does(world) -> None:
    old = propose(world.caller.as_(user("alice")))["thread_id"]
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)
    retention._last_run = 0.0  # ten minutes later: the housekeeping interval has passed

    propose(world.caller.as_(user("bob")), SAFE)  # an ordinary request does the housekeeping

    assert row(world, old).status == "expired"


def test_housekeeping_inside_the_api_runs_at_most_once_per_interval(world, monkeypatch) -> None:
    runs = []
    monkeypatch.setattr(
        retention,
        "expire_due_threads",
        lambda *a, **k: runs.append(1) or retention.ExpiryReport(7.0),
    )
    retention._last_run = 0.0

    propose(world.caller.as_(user("alice")), SAFE)
    propose(world.caller.as_(user("alice")), SAFE)
    assert len(runs) == 1
    retention._last_run = 0.0
    propose(world.caller.as_(user("alice")), SAFE)
    assert len(runs) == 2


def test_housekeeping_never_breaks_a_request(world, monkeypatch) -> None:
    monkeypatch.setattr(
        retention, "expire_due_threads", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    retention._last_run = 0.0

    assert propose(world.caller.as_(user("alice")), SAFE)["thread_id"]


def test_the_ledger_can_be_kept_shorter_than_for_ever(world) -> None:
    thread_id = propose(world.caller.as_(user("alice")))["thread_id"]
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)
    expire(world)
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=500)

    keep = retention.expire_due_threads(
        Settings(_env_file=None, hitl_ledger_retention_days=0),
        checkpointer=world.saver,
        store=world.store,
    )
    drop = retention.expire_due_threads(
        Settings(_env_file=None, hitl_ledger_retention_days=365),
        checkpointer=world.saver,
        store=world.store,
    )

    assert (keep.ledger_rows_deleted, drop.ledger_rows_deleted) == (0, 1) and (
        "org_a",
        thread_id,
    ) not in world.ledger.threads


# ── threads that predate the ledger ──────────────────────────────────────────


def test_threads_that_predate_the_ledger_are_adopted_so_theirs_ends_too(world) -> None:
    graph = build_graph(checkpointer=world.saver, store=world.store)
    graph.invoke({"request": RISKY}, config={"configurable": {"thread_id": "old-1"}})
    record_thread_owner(world.store, tenant_id="org_a", thread_id="old-1", owner_id="alice")
    record_thread_owner(
        world.store, tenant_id="org_a", thread_id="gone", owner_id="alice"
    )  # no checkpoints left

    adopted = retention.adopt_legacy_threads(SETTINGS, checkpointer=world.saver, store=world.store)

    assert (
        adopted == 1
        and retention.adopt_legacy_threads(SETTINGS, checkpointer=world.saver, store=world.store)
        == 0
    )
    thread = row(world, "old-1")
    assert (thread.owner_id, thread.status, thread.risk_level) == (
        "alice",
        "awaiting_approval",
        "high",
    )
    assert ("org_a", "gone") not in world.ledger.threads
    mine = world.caller.as_(user("alice")).get("/agents/hitl/threads").json()
    assert [t["thread_id"] for t in mine] == ["old-1"]


def test_the_api_adopts_old_threads_by_itself_once_when_there_is_no_relay(world) -> None:
    graph = build_graph(checkpointer=world.saver, store=world.store)
    graph.invoke({"request": RISKY}, config={"configurable": {"thread_id": "old-2"}})
    record_thread_owner(world.store, tenant_id="org_a", thread_id="old-2", owner_id="alice")

    propose(world.caller.as_(user("bob")), SAFE)  # any proposal runs the housekeeping

    assert (
        row(world, "old-2").owner_id == "alice"
        and row(world, "old-2").status == "awaiting_approval"
    )
    assert retention._adopted_legacy is True


def test_a_failure_adopting_old_threads_does_not_stop_the_new_ones_from_expiring(
    world, monkeypatch
) -> None:
    old = propose(world.caller.as_(user("alice")))["thread_id"]
    world.ledger.now = lambda: datetime.now(UTC) + timedelta(days=8)
    retention._last_run = 0.0
    retention._adopted_legacy = False  # (the proposal above already ran the housekeeping once)

    def broken(*args, **kwargs):
        raise RuntimeError("store unreachable")

    monkeypatch.setattr(retention, "adopt_legacy_threads", broken)

    report = retention.maybe_expire(SETTINGS, checkpointer=world.saver, store=world.store)

    assert report is not None and report.expired == 1 and row(world, old).status == "expired"
    assert retention._adopted_legacy is False, "it is tried again at the next pass"
