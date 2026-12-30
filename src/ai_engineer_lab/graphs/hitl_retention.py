"""Ending time travel: delete the checkpoints of approval threads whose window has run out.

Time travel (``/agents/hitl/history`` and ``/rewind``) replays a thread's checkpoints, and nothing else ever deleted
them. They are kept ``HITL_TIME_TRAVEL_DAYS`` (7) after the thread's last activity. When that ends:

* the thread's checkpoints and its idempotency records are deleted (it can no longer be resumed or rewound);
* its ledger row is marked ``expired`` with an event saying how many days it had and whether an approval was still
  pending (that approval was never given, so the action never ran: expiry fails closed);
* the row and its events stay, as the audit trail, unless ``HITL_LEDGER_RETENTION_DAYS`` removes them too.

Every run that did something logs the number of days in force and what it ended. It runs in the job relay's
reconciler (leader only) when the messaging overlay is deployed, and opportunistically in the API (at most once per
``HITL_PURGE_EVERY_SECONDS`` per process) so it also happens without it. Running it twice is harmless.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.graphs.time_travel import IDEMPOTENCY_NAMESPACE_ROOT
from ai_engineer_lab.persistence.hitl_ledger import postgres_hitl_ledger

logger = logging.getLogger(__name__)

IDEMPOTENCY_ROOT = IDEMPOTENCY_NAMESPACE_ROOT  # graphs/time_travel.py
_state_lock = threading.Lock()


@dataclass(frozen=True)
class ExpiryReport:
    days: float
    expired: int = 0
    awaiting_approval: int = 0  # of those, approvals nobody gave (the action never ran)
    failed: int = 0
    ledger_rows_deleted: int = 0

    @property
    def did_something(self) -> bool:
        return bool(self.expired or self.failed or self.ledger_rows_deleted)


def forget_idempotency(store: Any, thread_id: str, *, page_size: int = 1000) -> int:
    """Delete every 'this action already ran' record of a thread (nothing can replay it any more)."""
    namespace = (IDEMPOTENCY_ROOT, thread_id)
    deleted = 0
    while True:
        items = store.search(namespace, limit=page_size)
        if not items:
            break
        for item in items:
            store.delete(namespace, item.key)
        deleted += len(items)
        if len(items) < page_size:
            break
    return deleted


def expire_due_threads(
    settings: Settings, *, checkpointer: Any, store: Any, batch: int | None = None
) -> ExpiryReport:
    """End the time travel of every thread whose window is over (at most ``batch`` of them in one pass)."""
    days = settings.hitl_time_travel_days
    expired = awaiting = failed = 0
    with postgres_hitl_ledger(None, settings) as ledger:
        for thread in ledger.due_for_expiry(batch or settings.hitl_purge_batch):
            try:
                checkpointer.delete_thread(thread.thread_id)
                forget_idempotency(store, thread.thread_id)
            except Exception:
                failed += 1
                logger.exception(
                    "hitl: could not delete the checkpoints of thread %s", thread.thread_id
                )
                continue
            if ledger.mark_expired(thread, days=thread.time_travel_days):
                expired += 1
                awaiting += thread.status == "awaiting_approval"
        deleted = ledger.purge_ledger(settings.hitl_ledger_retention_days)
    report = ExpiryReport(days, expired, awaiting, failed, deleted)
    if report.did_something:
        logger.info(
            "hitl time travel ended: days=%s threads=%d awaiting_approval=%d failed=%d ledger_rows_deleted=%d",
            days,
            report.expired,
            report.awaiting_approval,
            report.failed,
            report.ledger_rows_deleted,
        )
    return report


_adopted_legacy = False  # the threads that predate the ledger are adopted once per process


def housekeeping(settings: Settings) -> ExpiryReport:
    """Open the stores, adopt threads that predate the ledger (once), and end the time travel that is over.

    For a process that has no request to borrow connections from (the job relay). Connections are opened for the pass
    and closed after it, so a database restart between two passes costs nothing.
    """
    from ai_engineer_lab.persistence.long_term_store import postgres_long_term_store
    from ai_engineer_lab.persistence.postgres_checkpointer import postgres_checkpointer

    with postgres_checkpointer() as checkpointer, postgres_long_term_store() as store:
        _adopt_once(settings, checkpointer=checkpointer, store=store)
        return expire_due_threads(settings, checkpointer=checkpointer, store=store)


def _adopt_once(settings: Settings, *, checkpointer: Any, store: Any) -> None:
    """Adopt the threads that predate the ledger, once per process. A failure is logged and tried again at the next
    pass; it never stops threads from being expired."""
    global _adopted_legacy
    with _state_lock:
        if _adopted_legacy:
            return
    try:
        adopt_legacy_threads(settings, checkpointer=checkpointer, store=store)
    except Exception:
        logger.exception("hitl: adopting the threads that predate the ledger failed; will retry")
    else:
        with _state_lock:
            _adopted_legacy = True


_last_run = 0.0


def maybe_expire(settings: Settings, *, checkpointer: Any, store: Any) -> ExpiryReport | None:
    """Expire due threads from inside the API, at most once per ``HITL_PURGE_EVERY_SECONDS`` in this process.

    Never raises: this is housekeeping beside a request, not part of it.
    """
    global _last_run
    now = time.monotonic()
    with _state_lock:
        if _last_run and now - _last_run < settings.hitl_purge_every_seconds:
            return None
        _last_run = now
    try:
        _adopt_once(settings, checkpointer=checkpointer, store=store)
        return expire_due_threads(settings, checkpointer=checkpointer, store=store)
    except Exception:
        logger.exception("hitl: expiring time travel failed")
        return None


_OWNERS = (
    "authz",
    "hitl_thread_owners",
)  # authz/ownership.py: (..., tenant_id) -> thread_id -> {"owner_id"}
_STATUS_OF = {"awaiting_approval", "approved", "rejected", "completed"}


def _adopt_legacy_item(item: Any, graph: Any, settings: Settings) -> bool:
    tenant_id = item.namespace[-1] if len(item.namespace) > len(_OWNERS) else None
    owner_id = item.value.get("owner_id")
    if not tenant_id or not isinstance(owner_id, str):
        return False
    with postgres_hitl_ledger(tenant_id, settings) as ledger:
        if ledger.find(item.key) is not None:
            return False
        snapshot = graph.get_state({"configurable": {"thread_id": item.key}})
        values = snapshot.values or {}
        if not values:
            return False  # nothing left of it
        raw_status = values.get("status")
        status = (
            raw_status
            if isinstance(raw_status, str) and raw_status in _STATUS_OF
            else "proposed"
        )
        created = snapshot.created_at
        last = (
            datetime.fromisoformat(created)
            if isinstance(created, str)
            else datetime.now(UTC)
        )
        return bool(
            ledger.adopt(
                item.key,
                owner_id,
                request=str(values.get("request") or values.get("proposed_action") or ""),
                proposed_action=values.get("proposed_action"),
                risk_level=values.get("risk_level"),
                risk_explanation=values.get("risk_explanation"),
                status=status,
                executed_action=values.get("executed_action"),
                result=values.get("action_result"),
                last_activity=last,
            )
        )


def adopt_legacy_threads(
    settings: Settings, *, checkpointer: Any, store: Any, limit: int = 1000
) -> int:
    """Give threads that predate the ledger a row, so they are listed and their time travel also ends.

    Their window counts from their last checkpoint, so an old one expires at the next pass. A thread whose checkpoints
    are already gone has nothing to adopt. Returns how many were adopted.
    """
    from ai_engineer_lab.graphs.hitl_agent import build_graph

    graph = build_graph(checkpointer=checkpointer, store=store)
    adopted = 0
    offset = 0
    while offset < limit:
        items = store.search(_OWNERS, limit=100, offset=offset)
        if not items:
            break
        offset += len(items)
        for item in items:
            if _adopt_legacy_item(item, graph, settings):
                adopted += 1
    if adopted:
        logger.info("hitl: %d thread(s) that predate the ledger were adopted into it", adopted)
    return adopted
