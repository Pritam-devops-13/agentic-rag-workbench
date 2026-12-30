"""An in-memory approval ledger with the behaviour the HITL routes and the expiry rely on (shared by unit tests)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ai_engineer_lab.persistence.hitl_ledger import Actor, HitlEvent, HitlThread, normalize_status


class LedgerBackend:
    """What one test's requests share: the rows and the events, and a clock a test can move."""

    def __init__(self) -> None:
        self.threads: dict[tuple[str, str], HitlThread] = {}
        self.events: list[tuple[str, str, HitlEvent]] = []
        self.now = lambda: datetime.now(UTC)
        self.fail_with: Exception | None = None  # an outage: every call raises it

    def ledger(self, tenant_id: str | None, days: float = 7.0) -> FakeLedger:
        return FakeLedger(self, tenant_id, days)


class FakeLedger:
    def __init__(self, backend: LedgerBackend, tenant_id: str | None, days: float) -> None:
        self.backend, self.tenant_id, self.time_travel_days = backend, tenant_id, days

    # the context-manager shape of postgres_hitl_ledger
    def __enter__(self) -> FakeLedger:
        if self.backend.fail_with:
            raise self.backend.fail_with
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def _check(self) -> None:
        if self.backend.fail_with:
            raise self.backend.fail_with

    def _key(self, thread_id: str) -> tuple[str, str]:
        assert self.tenant_id, "not bound to an organization"
        return (self.tenant_id, thread_id)

    def _update(self, thread_id: str, **changes: Any) -> HitlThread:
        key = self._key(thread_id)
        self.backend.threads[key] = replace(
            self.backend.threads[key], updated_at=self.backend.now(), **changes
        )
        return self.backend.threads[key]

    def _touch(self, thread_id: str) -> None:
        now = self.backend.now()
        if self.backend.threads[self._key(thread_id)].status != "expired":
            self._update(
                thread_id,
                last_activity_at=now,
                time_travel_days=self.time_travel_days,
                time_travel_expires_at=now + timedelta(days=self.time_travel_days),
            )

    def _event(
        self, thread_id: str, event: str, actor: Actor | None, detail: dict[str, Any]
    ) -> None:
        number = len(self.backend.events) + 1
        who = (actor.user_id, actor.email, actor.role) if actor else (None, None, None)
        row = HitlEvent(number, thread_id, event, *who, detail, self.backend.now())
        self.backend.events.append((self.tenant_id or "", thread_id, row))

    # ── writing ──
    def record_proposal(
        self,
        thread_id: str,
        owner: Actor,
        request: str,
        *,
        correlation_id: str | None = None,
        workflow_kind: str = "standalone",
        agent_name: str | None = None,
        tool_name: str | None = None,
        tool_input: str | None = None,
        conversation_id: str | None = None,
    ):
        self._check()
        now = self.backend.now()
        thread = HitlThread(
            self.tenant_id or "", thread_id, owner.user_id, owner.email, owner.role, request, None, None, None, None,
            "proposed", False, None, None, None, None, None, None, None, None, 0, self.time_travel_days, now, now, now,
            now + timedelta(days=self.time_travel_days), None, None, workflow_kind, agent_name, tool_name, tool_input,
            conversation_id,
        )  # fmt: skip
        self.backend.threads[self._key(thread_id)] = thread
        self._event(
            thread_id,
            "proposed",
            owner,
            {"days": self.time_travel_days, "workflow_kind": workflow_kind},
        )
        return thread

    def record_proposed(
        self, thread_id, *, proposed_action, risk_level, risk_explanation, status, auto_approved=False,
        executed_action=None, result=None, agent_name=None, tool_name=None, tool_input=None,
    ):  # fmt: skip
        self._check()
        current = self.backend.threads[self._key(thread_id)]
        if current.deleted_at is not None or current.status == "expired":
            return
        self._update(
            thread_id, proposed_action=proposed_action, risk_level=risk_level, risk_explanation=risk_explanation,
            status=normalize_status(status), auto_approved=auto_approved, executed_action=executed_action, result=result,
            agent_name=agent_name if agent_name is not None else current.agent_name,
            tool_name=tool_name if tool_name is not None else current.tool_name,
            tool_input=tool_input if tool_input is not None else current.tool_input,
            **({"decision": "auto_approved", "decided_at": self.backend.now()} if auto_approved else {}),
        )  # fmt: skip
        if auto_approved:
            self._event(thread_id, "completed", None, {"auto_approved": True, "risk": risk_level})
        self._touch(thread_id)

    def record_failed(self, thread_id: str, reason: str) -> None:
        self._check()
        self._update(thread_id, status="failed", result=reason)
        self._event(thread_id, "failed", None, {"reason": reason})

    def claim_decision(self, thread_id, actor, decision, *, reason="", edited_action=None) -> bool:
        self._check()
        current = self.backend.threads.get(self._key(thread_id))
        if current is None or current.status != "awaiting_approval" or current.deleted_at is not None:
            return False
        stored_edit = edited_action if decision == "edit" else None
        target_status = "rejected" if decision == "reject" else "approved"
        self._update(
            thread_id, status=target_status, decision=decision, decision_reason=reason, edited_action=stored_edit,
            decided_by=actor.user_id, decided_by_email=actor.email, decided_by_role=actor.role,
            decided_at=self.backend.now(),
        )  # fmt: skip
        self._event(
            thread_id,
            "decision",
            actor,
            {"decision": decision, **({"edited_action": stored_edit} if stored_edit is not None else {})},
        )
        self._touch(thread_id)
        return True

    def release_decision(self, thread_id: str, *, error: str) -> None:
        self._check()
        current = self.backend.threads.get(self._key(thread_id))
        if current is None or current.deleted_at is not None or current.status not in ("approved", "rejected"):
            return
        self._update(
            thread_id, status="awaiting_approval", decision=None, decision_reason=None, edited_action=None,
            decided_by=None, decided_by_email=None, decided_by_role=None, decided_at=None,
        )  # fmt: skip
        self._event(thread_id, "failed", None, {"error": error, "recoverable": True})

    def record_decision(self, thread_id, actor, decision, *, reason="", edited_action=None):
        self._check()
        current = self.backend.threads[self._key(thread_id)]
        if current.deleted_at is not None:
            return
        stored_edit = edited_action if decision == "edit" else None
        self._update(
            thread_id, decision=decision, decision_reason=reason, edited_action=stored_edit, decided_by=actor.user_id,
            decided_by_email=actor.email, decided_by_role=actor.role, decided_at=self.backend.now(),
        )  # fmt: skip
        self._event(thread_id, "decision", actor, {"decision": decision})
        self._touch(thread_id)

    def record_outcome(
        self, thread_id, *, status, executed_action=None, result=None, actor=None, policy_denied=False
    ):
        self._check()
        current = self.backend.threads[self._key(thread_id)]
        stored_status = normalize_status(status)
        if current.status != "expired" and current.deleted_at is None:
            self._update(
                thread_id, status=stored_status, executed_action=executed_action or current.executed_action,
                result=result or current.result,
            )  # fmt: skip
        if policy_denied:
            self._event(thread_id, "failed", None, {"policy_denied": True})
        elif stored_status in ("completed", "rejected", "failed"):
            self._event(thread_id, stored_status, actor, {})
        self._touch(thread_id)

    def record_rewind(
        self, thread_id, actor, *, from_checkpoint_id, decision, reason="", edited_action=None, status=None,
        executed_action=None, result=None, error=None,
    ):  # fmt: skip
        self._check()
        stored_status = normalize_status(status) if status is not None else None
        detail = {
            "from_checkpoint_id": from_checkpoint_id,
            **({"decision": decision} if decision else {}),
        }
        if error:
            self._event(thread_id, "rewind_failed", actor, {**detail, "error": error})
            return
        current = self.backend.threads[self._key(thread_id)]
        if current.deleted_at is not None:
            return
        self._update(
            thread_id, rewind_count=current.rewind_count + 1, status=stored_status or current.status,
            **({"decision": decision, "decided_by": actor.user_id, "decided_by_role": actor.role} if decision else {}),
        )  # fmt: skip
        self._event(
            thread_id, "rewound", actor, {**detail, **({"status": stored_status} if stored_status else {})}
        )
        self._touch(thread_id)

    def adopt(self, thread_id, owner_id, *, request, proposed_action, risk_level, risk_explanation, status,
              executed_action, result, last_activity):  # fmt: skip
        self._check()
        if self._key(thread_id) in self.backend.threads:
            return False
        self.backend.threads[self._key(thread_id)] = HitlThread(
            self.tenant_id or "", thread_id, owner_id, None, None, request, proposed_action, executed_action,
            risk_level, risk_explanation, status, False, None, None, None, None, None, None, None, result, 0,
            self.time_travel_days, last_activity, last_activity, last_activity,
            last_activity + timedelta(days=self.time_travel_days), None,
        )  # fmt: skip
        self._event(thread_id, "proposed", None, {"adopted": True})
        return True

    # ── reading ──
    def get(self, thread_id: str) -> HitlThread:
        self._check()
        try:
            return self.backend.threads[self._key(thread_id)]
        except KeyError:
            raise KeyError(thread_id) from None

    def find(self, thread_id: str) -> HitlThread | None:
        self._check()
        return self.backend.threads.get(self._key(thread_id))

    def list_threads(
        self,
        *,
        owner_id=None,
        status=None,
        risk_level=None,
        before=None,
        before_id=None,
        limit=50,
        include_deleted=False,
    ):
        self._check()
        rows = [t for (tenant, _), t in self.backend.threads.items() if tenant == self.tenant_id]
        rows = [
            t for t in rows
            if (owner_id is None or t.owner_id == owner_id) and (status is None or t.status == status)
            and (risk_level is None or t.risk_level == risk_level) and (before is None or t.created_at < before)
            and (include_deleted or t.deleted_at is None)
        ]  # fmt: skip
        return sorted(rows, key=lambda t: (t.created_at, t.thread_id), reverse=True)[:limit]

    def events(self, thread_id: str) -> list[HitlEvent]:
        self._check()
        return [
            e
            for tenant, tid, e in self.backend.events
            if tenant == self.tenant_id and tid == thread_id
        ]

    # ── maintenance ──
    def due_for_expiry(self, limit: int = 100) -> list[HitlThread]:
        self._check()
        now = self.backend.now()
        due = [
            t
            for t in self.backend.threads.values()
            if t.status != "expired" and t.deleted_at is None and t.time_travel_expires_at <= now
        ]
        return sorted(due, key=lambda t: t.time_travel_expires_at)[:limit]

    def mark_expired(
        self, thread: HitlThread, *, days: float, checkpoints_deleted: bool = True
    ) -> bool:
        key = (thread.tenant_id, thread.thread_id)
        current = self.backend.threads[key]
        if current.status == "expired":
            return False
        self.backend.threads[key] = replace(
            current, status="expired", expired_at=self.backend.now()
        )
        detail = {"days": days, "was": thread.status, "executed": bool(thread.executed_action)}
        number = len(self.backend.events) + 1
        row = HitlEvent(
            number, thread.thread_id, "expired", None, None, None, detail, self.backend.now()
        )
        self.backend.events.append((thread.tenant_id, thread.thread_id, row))
        return True

    def mark_deleted(self, thread_id: str) -> bool:
        self._check()
        current = self.backend.threads.get(self._key(thread_id))
        if current is None or current.deleted_at is not None:
            return False
        self._update(thread_id, deleted_at=self.backend.now())
        return True

    def purge_ledger(self, retention_days: float, limit: int = 200) -> int:
        if retention_days <= 0:
            return 0
        cutoff = self.backend.now() - timedelta(days=retention_days)
        gone = [
            k
            for k, t in self.backend.threads.items()
            if (t.status == "expired" or t.deleted_at is not None) and t.updated_at < cutoff
        ][:limit]
        for key in gone:
            del self.backend.threads[key]
        return len(gone)
