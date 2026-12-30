"""Regression tests for persistence hardening, shared bootstrap cache, and AdvisoryLock alignment."""

from __future__ import annotations

import math
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from ai_engineer_lab.persistence import (
    _db,
    access_requests,
    chat_review,
    chat_store,
    ci_gate_store,
    eval_policy_store,
    hitl_ledger,
    limits_store,
    long_term_store,
    usage_ledger,
)
from ai_engineer_lab.persistence.locks import AdvisoryLock

pytestmark = pytest.mark.unit


def test_all_setup_lock_ids_come_from_advisory_lock_registry() -> None:
    assert chat_store.SETUP_LOCK_ID == AdvisoryLock.CHAT_STORE_SETUP
    assert hitl_ledger.SETUP_LOCK_ID == AdvisoryLock.HITL_LEDGER_SETUP
    assert usage_ledger.SETUP_LOCK_ID == AdvisoryLock.USAGE_LEDGER_SETUP
    assert limits_store.SETUP_LOCK_ID == AdvisoryLock.LIMITS_STORE_SETUP
    assert eval_policy_store.SETUP_LOCK_ID == AdvisoryLock.EVAL_POLICY_STORE_SETUP
    assert ci_gate_store.SETUP_LOCK_ID == AdvisoryLock.CI_GATE_STORE_SETUP


def test_ensure_ready_caches_per_store_and_dsn_and_retries_after_failure() -> None:
    _db.reset_ready_cache()
    calls: list[str] = []
    conn = SimpleNamespace(info=SimpleNamespace(dsn="postgresql://db/a"))

    def failing_setup() -> None:
        calls.append("fail")
        raise RuntimeError("transient")

    with pytest.raises(RuntimeError, match="transient"):
        _db.ensure_ready("demo", conn, failing_setup)  # type: ignore[arg-type]

    barrier = threading.Barrier(2)

    def ok_setup() -> None:
        calls.append("ok")

    def worker() -> None:
        barrier.wait()
        _db.ensure_ready("demo", conn, ok_setup)  # type: ignore[arg-type]

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert calls[0] == "fail"
    assert "ok" in calls
    before = len(calls)
    _db.ensure_ready("demo", conn, ok_setup)  # type: ignore[arg-type]
    assert len(calls) == before
    _db.reset_ready_cache()


def test_chat_review_ready_caches_by_dsn_across_tenants(monkeypatch: pytest.MonkeyPatch) -> None:
    _db.reset_ready_cache()
    setup_calls = 0

    def fake_setup(self: chat_review.ChatReview) -> None:
        nonlocal setup_calls
        setup_calls += 1

    monkeypatch.setattr(chat_review.ChatReview, "setup", fake_setup)
    conn = SimpleNamespace(info=SimpleNamespace(dsn="postgresql://db/shared"))
    chat_review.ChatReview.ready(conn, "org_1")  # type: ignore[arg-type]
    chat_review.ChatReview.ready(conn, "org_2")  # type: ignore[arg-type]
    assert setup_calls == 1
    _db.reset_ready_cache()


def test_limits_store_rejects_bool_and_non_finite_values() -> None:
    with pytest.raises(limits_store.LimitError):
        limits_store._validate(limits_store.OrganizationLimits(monthly_budget_usd=True))  # type: ignore[arg-type]
    with pytest.raises(limits_store.LimitError):
        limits_store._validate(limits_store.OrganizationLimits(monthly_budget_usd=math.nan))
    with pytest.raises(limits_store.LimitError):
        limits_store._validate(limits_store.OrganizationLimits(monthly_budget_usd=math.inf))
    with pytest.raises(limits_store.LimitError):
        limits_store._validate(limits_store.OrganizationLimits(tokens_per_minute=True))  # type: ignore[arg-type]

    class FakeConn:
        @contextmanager
        def transaction(self):
            yield

    store = limits_store.LimitsStore(FakeConn())  # type: ignore[arg-type]
    with pytest.raises(limits_store.LimitError):
        store.replace_shares("org_1", {"": True}, actor_id="a1", valid_projects=[])  # type: ignore[dict-item]
    with pytest.raises(limits_store.LimitError):
        store.replace_shares("org_1", {"": math.inf}, actor_id="a1", valid_projects=[])


def test_hitl_record_decision_excludes_expired_threads() -> None:
    executed: list[str] = []

    class FakeConn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql: str, params: Any = None):
            executed.append(sql)
            return SimpleNamespace(fetchone=lambda: None)

    ledger = hitl_ledger.HitlLedger(FakeConn(), "org_1")  # type: ignore[arg-type]
    ledger.record_decision("t1", hitl_ledger.Actor("u1"), "approve")
    assert "status <> 'expired'" in executed[0]


def test_usage_ledger_cool_off_helpers_round_trip() -> None:
    uri = "postgresql://cool-off-test/db"
    usage_ledger._cool_off_until.clear()
    assert usage_ledger._in_cool_off(uri) is False
    usage_ledger._mark_cool_off(uri)
    assert usage_ledger._in_cool_off(uri) is True
    usage_ledger._cool_off_until.clear()


def test_chat_store_measures_ignores_bool_and_non_finite_floats() -> None:
    measures = chat_store._measures(
        {
            "agent": "a",
            "model": "m",
            "input_tokens": True,
            "output_tokens": math.nan,
            "total_tokens": 10,
            "latency_s": math.inf,
            "cost_usd": math.nan,
        }
    )
    assert measures == ("a", "m", None, None, 10, None, None, None, None)


def test_access_requests_clamps_limits_and_locks_create() -> None:
    executed: list[tuple[str, Any]] = []
    now = datetime.now(UTC)
    sample_row = {
        "id": "req_1",
        "kind": "add_member",
        "status": "pending",
        "project_id": "p1",
        "requester_id": "u1",
        "requester_email": None,
        "requester_name": None,
        "subject_email": "a@example.com",
        "subject_user_id": None,
        "subject_name": None,
        "agent_name": None,
        "agent_purpose": None,
        "reason": "need access",
        "created_at": now,
        "decided_by": None,
        "decided_by_name": None,
        "decided_at": None,
        "decision_note": None,
        "outcome": None,
        "invitation_id": None,
        "applied_at": None,
        "fulfilled_agent": None,
        "fulfilled_at": None,
    }

    class FakeConn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql: str, params: Any = None):
            executed.append((sql, params))
            if "SELECT 1 FROM org_access_requests" in sql:
                return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
            return SimpleNamespace(fetchone=lambda: sample_row, fetchall=lambda: [])

    store = access_requests.AccessRequestStore(FakeConn(), "org_1")  # type: ignore[arg-type]
    store.list_for_requester("u1", limit=9999)
    store.list_all(limit=0)
    assert executed[0][1][-1] == 200
    assert executed[1][1][-1] == 1

    store.create(
        kind="add_member",
        project_id="p1",
        requester_id="u1",
        requester_email=None,
        requester_name=None,
        subject_email="a@example.com",
        reason="need access",
    )
    assert "pg_advisory_xact_lock(hashtext(%s))" in executed[2][0]
    assert executed[2][1] == ("access_req:org_1:add_member:p1",)


def test_long_term_store_rejects_bool_importance_and_limit() -> None:
    store = SimpleNamespace(put=lambda *a, **k: None, search=lambda *a, **k: [])
    with pytest.raises(ValueError, match="importance"):
        long_term_store.remember(store, "u1", "k1", "val", importance=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="limit"):
        long_term_store.recall(store, "u1", limit=True)  # type: ignore[arg-type]
