"""The approval ledger and the end of time travel against a real PostgreSQL, with the real LangGraph checkpointer.

The disposable stack (see tests/integration/conftest.py) gives each test a database of its own. The unit tests cover the
routes with an in-memory fake; this file is for what only PostgreSQL can say: the SQL, the parameter types, the lock,
and that ``PostgresSaver.delete_thread`` really removes everything a thread left behind.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from datetime import timedelta
from functools import partial

import pytest

import ai_engineer_lab.graphs.hitl_retention as retention
from ai_engineer_lab.authz.ownership import record_thread_owner
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.graphs.hitl_agent import build_graph
from ai_engineer_lab.persistence.hitl_ledger import Actor, HitlLedger
from ai_engineer_lab.persistence.long_term_store import postgres_long_term_store
from ai_engineer_lab.persistence.postgres_checkpointer import postgres_checkpointer

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")

ALICE = Actor("alice", "alice@example.com", "member")
ADMIN = Actor("root", "root@example.com", "admin")
RISKY = "publish report"  # high risk: waits for a human


@pytest.fixture
def dsn(it_postgres) -> Iterator[str]:
    from psycopg.conninfo import make_conninfo

    name = f"hitl_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(it_postgres, dbname=name)
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def open_ledger(dsn: str, tenant: str | None = "org_a", days: float = 7.0) -> HitlLedger:
    from psycopg.rows import dict_row

    connection = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
    ledger = HitlLedger(connection, tenant, time_travel_days=days)
    ledger.setup()
    return ledger


def new_thread(ledger: HitlLedger, owner: Actor = ALICE, request: str = RISKY) -> str:
    thread_id = uuid.uuid4().hex
    ledger.record_proposal(thread_id, owner, request)
    return thread_id


def awaiting(ledger: HitlLedger, thread_id: str, request: str = RISKY) -> None:
    ledger.record_proposed(
        thread_id,
        proposed_action=request,
        risk_level="high",
        risk_explanation="publishes outside the organization",
        status="awaiting_approval",
    )


def age(ledger: HitlLedger, thread_id: str, days: float) -> None:
    """Make a thread look ``days`` older: its window then ends that much earlier."""
    ledger.connection.execute(
        "UPDATE hitl_threads SET last_activity_at = last_activity_at - (%s * interval '1 day'), "
        "time_travel_expires_at = time_travel_expires_at - (%s * interval '1 day'), "
        "updated_at = updated_at - (%s * interval '1 day') WHERE thread_id = %s",
        (days, days, days, thread_id),
    )


# ── the schema ───────────────────────────────────────────────────────────────


def test_setup_is_idempotent_and_safe_when_replicas_start_together(dsn) -> None:
    errors: list[BaseException] = []

    def start() -> None:
        try:
            open_ledger(dsn)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert errors == []
    open_ledger(dsn)  # and once more, long after


# ── recording ────────────────────────────────────────────────────────────────


def test_a_thread_is_recorded_from_proposal_to_completion_with_who_did_what(dsn) -> None:
    ledger = open_ledger(dsn)
    thread_id = new_thread(ledger)
    first = ledger.get(thread_id)
    assert (first.status, first.owner_id, first.owner_email, first.owner_role) == (
        "proposed", "alice", "alice@example.com", "member",
    )  # fmt: skip
    assert first.time_travel_days == 7 and first.days_left() == pytest.approx(7, abs=0.01)

    awaiting(ledger, thread_id)
    ledger.record_decision(
        thread_id, ALICE, "edit", reason="narrower", edited_action="publish draft"
    )
    ledger.record_outcome(
        thread_id, status="completed", executed_action="publish draft", result="done", actor=ALICE
    )

    done = ledger.get(thread_id)
    assert (done.status, done.decision, done.decided_by, done.decided_by_role) == (
        "completed", "edit", "alice", "member",
    )  # fmt: skip
    assert (done.proposed_action, done.edited_action, done.executed_action, done.result) == (
        RISKY, "publish draft", "publish draft", "done",
    )  # fmt: skip
    assert done.risk_level == "high" and done.decided_at is not None
    events = ledger.events(thread_id)
    assert [e.event for e in events] == ["proposed", "decision", "completed"]
    assert events[0].detail["days"] == 7 and events[1].detail["decision"] == "edit"
    assert [e.id for e in events] == sorted(e.id for e in events)


def test_a_low_risk_action_approved_by_the_graph_is_recorded_as_run(dsn) -> None:
    ledger = open_ledger(dsn)
    thread_id = new_thread(ledger, request="summarize the document")

    ledger.record_proposed(
        thread_id, proposed_action="summarize the document", risk_level="low",
        risk_explanation="reads only", status="completed", auto_approved=True,
        executed_action="summarize the document", result="a summary",
    )  # fmt: skip

    thread = ledger.get(thread_id)
    assert (thread.status, thread.auto_approved, thread.decision) == (
        "completed", True, "auto_approved",
    )  # fmt: skip
    assert thread.decision_reason == "reads only" and thread.decided_at is not None
    assert [e.event for e in ledger.events(thread_id)] == ["proposed", "completed"]


def test_a_rewind_is_counted_and_its_override_recorded_whichever_way_it_was_given(dsn) -> None:
    """Optional values go through ``%s IS NULL`` in the SQL: PostgreSQL must be able to type every one of them."""
    ledger = open_ledger(dsn)
    thread_id = new_thread(ledger)
    awaiting(ledger, thread_id)

    # No override at all (an unchanged replay): nothing about the decision may be touched.
    ledger.record_rewind(thread_id, ADMIN, from_checkpoint_id="cp-1", decision=None)
    plain = ledger.get(thread_id)
    assert (plain.rewind_count, plain.decision, plain.decided_by) == (1, None, None)

    # An override: who decided and when are now the rewinder's.
    ledger.record_rewind(
        thread_id, ALICE, from_checkpoint_id="cp-2", decision="reject", reason="changed my mind",
        status="rejected", result="not executed",
    )  # fmt: skip
    changed = ledger.get(thread_id)
    assert (changed.rewind_count, changed.decision, changed.decided_by, changed.status) == (
        2, "reject", "alice", "rejected",
    )  # fmt: skip
    assert changed.decision_reason == "changed my mind" and changed.decided_at is not None

    # A rewind that failed is on the record, and is not counted as one.
    ledger.record_rewind(
        thread_id, ALICE, from_checkpoint_id="cp-3", decision="approve", error="boom"
    )
    assert ledger.get(thread_id).rewind_count == 2
    assert [e.event for e in ledger.events(thread_id)] == [
        "proposed", "rewound", "rewound", "rewind_failed",
    ]  # fmt: skip
    failed = ledger.events(thread_id)[-1]
    assert failed.detail["from_checkpoint_id"] == "cp-3" and failed.detail["error"] == "boom"


def test_long_text_is_clipped_not_refused(dsn) -> None:
    ledger = open_ledger(dsn)
    thread_id = new_thread(ledger, request="x" * 100_000)

    assert len(ledger.get(thread_id).request) <= 4000


def test_a_failed_thread_is_marked_and_an_expired_one_is_never_revived(dsn) -> None:
    ledger = open_ledger(dsn)
    failed, gone = new_thread(ledger), new_thread(ledger)
    ledger.record_failed(failed, "the graph raised")
    assert ledger.get(failed).status == "failed" and ledger.get(failed).result == "the graph raised"

    age(ledger, gone, 8)
    (due,) = ledger.due_for_expiry()
    assert ledger.mark_expired(due, days=7)
    ledger.record_outcome(gone, status="completed", result="late")
    ledger.record_failed(gone, "late failure")
    assert ledger.get(gone).status == "expired" and ledger.get(gone).result is None


# ── who can see what ─────────────────────────────────────────────────────────


def test_organizations_never_see_each_others_threads_even_with_the_same_thread_id(dsn) -> None:
    a, b = open_ledger(dsn, "org_a"), open_ledger(dsn, "org_b")
    mine = new_thread(a)
    b.record_proposal(mine, Actor("bob", None, "admin"), "same id, other organization")

    assert a.get(mine).owner_id == "alice" and b.get(mine).owner_id == "bob"
    assert (
        {t.thread_id for t in a.list_threads()} == {mine} == {t.thread_id for t in b.list_threads()}
    )
    assert b.get(mine).request == "same id, other organization"
    other = new_thread(a)
    assert b.find(other) is None
    with pytest.raises(KeyError):
        b.get(other)
    assert [e.event for e in b.events(other)] == []


def test_a_ledger_without_an_organization_cannot_read_or_write_a_thread(dsn) -> None:
    maintenance = open_ledger(dsn, None)

    for call in (
        lambda: maintenance.list_threads(),
        lambda: maintenance.get("t"),
        lambda: maintenance.record_proposal("t", ALICE, "x"),
    ):
        with pytest.raises(ValueError, match="not bound to an organization"):
            call()
    assert maintenance.due_for_expiry() == []  # the one thing it is for


def test_listing_filters_orders_and_pages(dsn) -> None:
    ledger = open_ledger(dsn)
    ids = []
    for i, (owner, status) in enumerate(
        [(ALICE, "awaiting_approval"), (ALICE, "completed"), (Actor("bob"), "awaiting_approval")]
    ):
        thread_id = new_thread(ledger, owner, f"request {i}")
        ledger.record_proposed(
            thread_id, proposed_action=f"request {i}", risk_level="high" if i != 1 else "low",
            risk_explanation=None, status=status,
        )  # fmt: skip
        ids.append(thread_id)

    assert [t.thread_id for t in ledger.list_threads()] == ids[::-1], "newest first"
    assert {t.thread_id for t in ledger.list_threads(owner_id="alice")} == {ids[0], ids[1]}
    assert {t.thread_id for t in ledger.list_threads(status="awaiting_approval")} == {
        ids[0],
        ids[2],
    }
    assert [t.thread_id for t in ledger.list_threads(risk_level="low")] == [ids[1]]
    assert [t.thread_id for t in ledger.list_threads(owner_id="alice", status="completed")] == [
        ids[1]
    ]
    assert len(ledger.list_threads(limit=2)) == 2
    assert len(ledger.list_threads(limit=0)) == 1, "a limit below one still returns one"
    after = ledger.get(ids[1]).created_at
    assert [t.thread_id for t in ledger.list_threads(before=after)] == [ids[0]]


# ── the window ───────────────────────────────────────────────────────────────


def test_activity_renews_the_window_and_records_the_days_in_force(dsn) -> None:
    ledger = open_ledger(dsn, days=7)
    thread_id = new_thread(ledger)
    awaiting(ledger, thread_id)
    age(ledger, thread_id, 6)
    assert ledger.get(thread_id).days_left() == pytest.approx(1, abs=0.01)

    shorter = open_ledger(dsn, days=3)  # the setting was changed meanwhile
    shorter.record_decision(thread_id, ALICE, "approve")

    renewed = ledger.get(thread_id)
    assert renewed.time_travel_days == 3 and renewed.days_left() == pytest.approx(3, abs=0.01)
    proposed = next(e for e in ledger.events(thread_id) if e.event == "proposed")
    assert proposed.detail["days"] == 7


def test_only_threads_past_their_window_are_due_and_the_oldest_come_first(dsn) -> None:
    ledger = open_ledger(dsn)
    fresh, old, older = new_thread(ledger), new_thread(ledger), new_thread(ledger)
    age(ledger, old, 8)
    age(ledger, older, 30)

    maintenance = open_ledger(dsn, None)
    assert [t.thread_id for t in maintenance.due_for_expiry()] == [older, old]
    assert [t.thread_id for t in maintenance.due_for_expiry(limit=1)] == [older]
    assert fresh not in {t.thread_id for t in maintenance.due_for_expiry()}


def test_two_processes_expiring_the_same_thread_record_it_once(dsn) -> None:
    ledger = open_ledger(dsn)
    thread_id = new_thread(ledger)
    awaiting(ledger, thread_id)
    age(ledger, thread_id, 8)
    (thread,) = open_ledger(dsn, None).due_for_expiry()
    results: list[bool] = []

    def expire() -> None:
        results.append(open_ledger(dsn, None).mark_expired(thread, days=7))

    workers = [threading.Thread(target=expire) for _ in range(6)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)

    assert sorted(results) == [False] * 5 + [True]
    events = [e for e in ledger.events(thread_id) if e.event == "expired"]
    assert len(events) == 1
    assert events[0].detail["was"] == "awaiting_approval" and events[0].detail["days"] == 7
    assert "never given" in events[0].detail["note"] and events[0].detail["executed"] is False
    expired = ledger.get(thread_id)
    assert (
        expired.status == "expired" and expired.expired_at is not None and expired.days_left() == 0
    )


def test_the_ledger_is_kept_for_ever_unless_a_retention_is_set(dsn) -> None:
    ledger = open_ledger(dsn)
    old, recent, live = new_thread(ledger), new_thread(ledger), new_thread(ledger)
    for thread_id, days in ((old, 100), (recent, 8)):
        age(ledger, thread_id, days)
    maintenance = open_ledger(dsn, None)
    for thread in maintenance.due_for_expiry():
        maintenance.mark_expired(thread, days=7)
    ledger.connection.execute(
        "UPDATE hitl_threads SET updated_at = now() - interval '100 days' WHERE thread_id = %s",
        (old,),
    )

    assert maintenance.purge_ledger(0) == 0, "0 means for ever"
    assert maintenance.purge_ledger(30) == 1

    assert ledger.find(old) is None and ledger.events(old) == [], "its events go with it"
    assert ledger.find(recent) is not None and ledger.find(live) is not None
    assert [e.event for e in ledger.events(recent)] == ["proposed", "expired"]


# ── ending time travel for real: checkpoints, idempotency records, the log ──


def settings_for(dsn: str, **overrides) -> Settings:
    from psycopg.conninfo import conninfo_to_dict

    parts = conninfo_to_dict(dsn)
    return Settings(
        _env_file=None, auth_enabled=False, postgres_host=parts["host"], postgres_port=int(parts["port"]),
        postgres_db=parts["dbname"], postgres_user=parts["user"], postgres_password=parts["password"],
        **overrides,
    )  # fmt: skip


@pytest.fixture
def stores(dsn, monkeypatch):
    """The real checkpointer and long-term store on the test database, and the retention module pointed at it."""
    monkeypatch.setattr(
        retention, "postgres_hitl_ledger", partial(retention.postgres_hitl_ledger, conn_string=dsn)
    )
    monkeypatch.setattr(retention, "_last_run", 0.0)
    with postgres_checkpointer(dsn) as checkpointer, postgres_long_term_store(dsn) as store:
        yield checkpointer, store


def start_thread(dsn, checkpointer, store, request=RISKY, tenant="org_a", owner=ALICE) -> str:
    """What POST /agents/hitl/propose does: ledger row first, then the graph, then what the graph said."""
    graph = build_graph(checkpointer=checkpointer, store=store)
    ledger = open_ledger(dsn, tenant)
    thread_id = uuid.uuid4().hex
    ledger.record_proposal(thread_id, owner, request)
    record_thread_owner(store, tenant_id=tenant, thread_id=thread_id, owner_id=owner.user_id)
    state = graph.invoke({"request": request}, {"configurable": {"thread_id": thread_id}})
    awaiting_input = "__interrupt__" in state
    ledger.record_proposed(
        thread_id, proposed_action=request, risk_level=state.get("risk_level"),
        risk_explanation=state.get("risk_explanation"),
        status="awaiting_approval" if awaiting_input else "completed",
        auto_approved=not awaiting_input, executed_action=None if awaiting_input else request,
        result=state.get("action_result"),
    )  # fmt: skip
    return thread_id


def rows_left(dsn: str, thread_id: str) -> dict[str, int]:
    with psycopg.connect(dsn) as c:
        return {
            table: c.execute(f"SELECT count(*) FROM {table} WHERE thread_id = %s", (thread_id,)).fetchone()[0]
            for table in ("checkpoints", "checkpoint_writes", "checkpoint_blobs")
        }  # fmt: skip


def test_ending_time_travel_deletes_every_checkpoint_of_the_thread_and_only_that_thread(
    dsn, stores, caplog
) -> None:
    checkpointer, store = stores
    old = start_thread(dsn, checkpointer, store)
    young = start_thread(dsn, checkpointer, store)
    other_tenant = start_thread(dsn, checkpointer, store, tenant="org_b")
    store.put(("idempotency", old), "execute", {"ran": True})
    store.put(("idempotency", young), "execute", {"ran": True})
    assert rows_left(dsn, old)["checkpoints"] >= 2, "the thread has history to travel through"
    age(open_ledger(dsn), old, 8)
    age(open_ledger(dsn, "org_b"), other_tenant, 1)

    with caplog.at_level(logging.INFO, logger=retention.logger.name):
        report = retention.expire_due_threads(
            settings_for(dsn), checkpointer=checkpointer, store=store
        )

    assert (report.days, report.expired, report.awaiting_approval, report.failed) == (7.0, 1, 1, 0)
    assert rows_left(dsn, old) == {"checkpoints": 0, "checkpoint_writes": 0, "checkpoint_blobs": 0}
    assert (
        rows_left(dsn, young)["checkpoints"] >= 2
        and rows_left(dsn, other_tenant)["checkpoints"] >= 2
    )
    assert store.get(("idempotency", old), "execute") is None
    assert store.get(("idempotency", young), "execute") is not None
    ledger = open_ledger(dsn)
    assert ledger.get(old).status == "expired" and ledger.get(young).status == "awaiting_approval"
    assert "hitl time travel ended: days=7.0 threads=1 awaiting_approval=1 failed=0" in caplog.text

    # The graph no longer finds anything to replay, and running it again does nothing (and says nothing).
    graph = build_graph(checkpointer=checkpointer, store=store)
    assert not graph.get_state({"configurable": {"thread_id": old}}).values
    assert list(graph.get_state_history({"configurable": {"thread_id": old}})) == []
    caplog.clear()
    again = retention.expire_due_threads(settings_for(dsn), checkpointer=checkpointer, store=store)
    assert (again.expired, again.did_something) == (
        0,
        False,
    ) and "time travel ended" not in caplog.text


def test_an_approval_nobody_gave_expires_without_the_action_ever_running(dsn, stores) -> None:
    checkpointer, store = stores
    thread_id = start_thread(dsn, checkpointer, store)
    age(open_ledger(dsn), thread_id, 8)

    retention.expire_due_threads(settings_for(dsn), checkpointer=checkpointer, store=store)

    expired = open_ledger(dsn).get(thread_id)
    assert (expired.status, expired.executed_action, expired.result) == ("expired", None, None)
    (event,) = [e for e in open_ledger(dsn).events(thread_id) if e.event == "expired"]
    assert event.detail["executed"] is False and event.detail["was"] == "awaiting_approval"


def test_a_finished_thread_expires_too_and_keeps_its_record_of_what_ran(dsn, stores) -> None:
    checkpointer, store = stores
    thread_id = start_thread(dsn, checkpointer, store, request="summarize the document")
    ledger = open_ledger(dsn)
    assert ledger.get(thread_id).status == "completed"
    age(ledger, thread_id, 8)

    report = retention.expire_due_threads(settings_for(dsn), checkpointer=checkpointer, store=store)

    assert (report.expired, report.awaiting_approval) == (1, 0)
    kept = ledger.get(thread_id)
    assert kept.status == "expired" and kept.executed_action == "summarize the document"
    assert rows_left(dsn, thread_id)["checkpoints"] == 0


def test_a_thread_whose_checkpoints_cannot_be_deleted_is_left_for_the_next_pass(
    dsn, stores, monkeypatch
) -> None:
    checkpointer, store = stores
    thread_id = start_thread(dsn, checkpointer, store)
    age(open_ledger(dsn), thread_id, 8)

    with monkeypatch.context() as broken:
        broken.setattr(
            checkpointer, "delete_thread", lambda _id: (_ for _ in ()).throw(OSError("down"))
        )
        first = retention.expire_due_threads(
            settings_for(dsn), checkpointer=checkpointer, store=store
        )

    assert (first.expired, first.failed) == (0, 1)
    assert open_ledger(dsn).get(thread_id).status == "awaiting_approval"
    assert rows_left(dsn, thread_id)["checkpoints"] >= 2, "nothing was half-deleted"
    assert (
        retention.expire_due_threads(
            settings_for(dsn), checkpointer=checkpointer, store=store
        ).expired
        == 1
    )


def test_the_ledger_retention_removes_old_expired_rows_in_the_same_pass(dsn, stores) -> None:
    checkpointer, store = stores
    thread_id = start_thread(dsn, checkpointer, store)
    ledger = open_ledger(dsn)
    age(ledger, thread_id, 8)
    retention.expire_due_threads(settings_for(dsn), checkpointer=checkpointer, store=store)
    ledger.connection.execute("UPDATE hitl_threads SET updated_at = now() - interval '40 days'")

    report = retention.expire_due_threads(
        settings_for(dsn, hitl_ledger_retention_days=30), checkpointer=checkpointer, store=store
    )

    assert report.ledger_rows_deleted == 1 and ledger.find(thread_id) is None


def test_a_batch_limit_spreads_a_large_backlog_over_several_passes(dsn, stores) -> None:
    checkpointer, store = stores
    ids = [start_thread(dsn, checkpointer, store) for _ in range(5)]
    for thread_id in ids:
        age(open_ledger(dsn), thread_id, 8)

    passes = [
        retention.expire_due_threads(
            settings_for(dsn), checkpointer=checkpointer, store=store, batch=2
        ).expired
        for _ in range(4)
    ]

    assert passes == [2, 2, 1, 0]


# ── threads that predate the ledger ──────────────────────────────────────────


def test_threads_that_predate_the_ledger_are_adopted_and_their_window_counts_from_their_last_checkpoint(
    dsn, stores
) -> None:
    checkpointer, store = stores
    graph = build_graph(checkpointer=checkpointer, store=store)
    legacy = uuid.uuid4().hex
    graph.invoke({"request": RISKY}, {"configurable": {"thread_id": legacy}})
    record_thread_owner(store, tenant_id="org_a", thread_id=legacy, owner_id="alice")
    nothing_left = uuid.uuid4().hex  # an owner record whose checkpoints are already gone
    record_thread_owner(store, tenant_id="org_a", thread_id=nothing_left, owner_id="alice")
    settings = settings_for(dsn)

    assert retention.adopt_legacy_threads(settings, checkpointer=checkpointer, store=store) == 1
    assert retention.adopt_legacy_threads(settings, checkpointer=checkpointer, store=store) == 0, (
        "adopting twice adds nothing"
    )

    thread = open_ledger(dsn).get(legacy)
    assert (thread.owner_id, thread.status, thread.request) == ("alice", "awaiting_approval", RISKY)
    assert thread.risk_level == "high" and thread.days_left() <= 7
    assert open_ledger(dsn).find(nothing_left) is None
    assert [e.event for e in open_ledger(dsn).events(legacy)] == ["proposed"]
    assert open_ledger(dsn).events(legacy)[0].detail["adopted"] is True


def test_the_relays_housekeeping_adopts_once_and_then_expires(dsn, monkeypatch) -> None:
    """The relay's entry point opens its own connections from the settings, as the container does."""
    from psycopg.conninfo import conninfo_to_dict

    import ai_engineer_lab.core.config as config

    parts = conninfo_to_dict(dsn)
    for key, value in {
        "POSTGRES_HOST": parts["host"], "POSTGRES_PORT": str(parts["port"]), "POSTGRES_DB": parts["dbname"],
        "POSTGRES_USER": parts["user"], "POSTGRES_PASSWORD": parts["password"],
    }.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    config.get_settings.cache_clear()
    monkeypatch.setattr(retention, "_adopted_legacy", False)
    monkeypatch.setattr(
        retention, "postgres_hitl_ledger", partial(retention.postgres_hitl_ledger, conn_string=dsn)
    )
    try:
        with postgres_checkpointer(dsn) as checkpointer, postgres_long_term_store(dsn) as store:
            legacy = uuid.uuid4().hex
            build_graph(checkpointer=checkpointer, store=store).invoke(
                {"request": RISKY}, {"configurable": {"thread_id": legacy}}
            )
            record_thread_owner(store, tenant_id="org_a", thread_id=legacy, owner_id="alice")
            young = start_thread(dsn, checkpointer, store)

        first = retention.housekeeping(settings_for(dsn))
        assert open_ledger(dsn).find(legacy) is not None, "adopted on the first pass"
        assert first.expired == 0 and retention._adopted_legacy is True

        age(open_ledger(dsn), legacy, 8)
        second = retention.housekeeping(settings_for(dsn))

        assert second.expired == 1 and open_ledger(dsn).get(legacy).status == "expired"
        assert open_ledger(dsn).get(young).status == "awaiting_approval"
    finally:
        config.get_settings.cache_clear()


# ── the API's own housekeeping ───────────────────────────────────────────────


def test_the_api_ends_time_travel_by_itself_at_most_once_per_interval(dsn, stores) -> None:
    checkpointer, store = stores
    first = start_thread(dsn, checkpointer, store)
    second = start_thread(dsn, checkpointer, store)
    age(open_ledger(dsn), first, 8)
    settings = settings_for(dsn, hitl_purge_every_seconds=600)

    ran = retention.maybe_expire(settings, checkpointer=checkpointer, store=store)
    assert ran is not None and ran.expired == 1

    age(open_ledger(dsn), second, 8)
    assert retention.maybe_expire(settings, checkpointer=checkpointer, store=store) is None
    assert open_ledger(dsn).get(second).status == "awaiting_approval", (
        "not before the interval is over"
    )
    retention._last_run = 0.0  # the interval has passed
    later = retention.maybe_expire(settings, checkpointer=checkpointer, store=store)
    assert later is not None and later.expired == 1


def test_a_window_of_a_fraction_of_a_day_works_for_short_retention_tests(dsn, stores) -> None:
    checkpointer, store = stores
    thread_id = start_thread(dsn, checkpointer, store)
    ledger = open_ledger(dsn, days=0.00001)  # about one second
    ledger.record_decision(thread_id, ALICE, "approve")
    assert ledger.get(thread_id).time_travel_days == pytest.approx(0.00001)
    ledger.connection.execute("SELECT pg_sleep(1.2)")

    report = retention.expire_due_threads(
        settings_for(dsn, hitl_time_travel_days=0.00001), checkpointer=checkpointer, store=store
    )

    assert report.expired == 1 and report.days == pytest.approx(0.00001)
    assert (
        timedelta(0)
        < ledger.get(thread_id).expired_at - ledger.get(thread_id).created_at
        < timedelta(minutes=1)
    )
