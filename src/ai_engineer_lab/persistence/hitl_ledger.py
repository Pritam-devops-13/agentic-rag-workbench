"""The tenant-wide ledger of human-in-the-loop approval threads (docs/hitl_time_travel.md).

LangGraph keeps every checkpoint of a thread (that is what time travel replays) in tables keyed by thread id alone: no
organization, no listing, nothing to show an administrator what was proposed, who decided what, or who rewound a
thread. This ledger is that missing index and audit trail. It is **not** a second copy of the thread's state: the
checkpoints stay the source of truth for resuming and rewinding.

``hitl_threads`` has one row per thread (typed columns, so a tenant-wide query is a plain ``WHERE``) and
``hitl_thread_events`` an append-only event per proposal, decision, rewind and expiry, with the actor.

Time travel is kept for a limited time. Every row records the days in force (``time_travel_days``) and when its
window ends (``time_travel_expires_at``, counted from the thread's last activity). When it ends the checkpoints are
deleted by ``graphs/hitl_retention.py`` and the row is marked ``expired``; the row and its events stay (the audit
trail), unless ``HITL_LEDGER_RETENTION_DAYS`` removes them as well.

The connection is in autocommit mode and writes use an explicit transaction, as in the chat store: a read can never
leave a transaction open holding locks.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.HITL_LEDGER_SETUP
STATUSES = (
    "proposed",
    "awaiting_approval",
    "approved",
    "rejected",
    "completed",
    "failed",
    "expired",
)
WORKFLOW_KINDS = ("standalone", "agent", "supervisor")
EVENTS = (
    "proposed",
    "decision",
    "completed",
    "rejected",
    "rewound",
    "rewind_failed",
    "failed",
    "expired",
)
TEXT_CHARS = (
    4000  # a stored request, action or result is cut here (the full text is in the checkpoints)
)


@dataclass(frozen=True)
class Actor:
    """Who did something: the verified identity, never anything the client sent."""

    user_id: str
    email: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class HitlThread:
    tenant_id: str
    thread_id: str
    owner_id: str
    owner_email: str | None
    owner_role: str | None
    request: str
    proposed_action: str | None
    executed_action: str | None
    risk_level: str | None
    risk_explanation: str | None
    status: str
    auto_approved: bool
    decision: str | None
    decision_reason: str | None
    edited_action: str | None
    decided_by: str | None
    decided_by_email: str | None
    decided_by_role: str | None
    decided_at: datetime | None
    result: str | None
    rewind_count: int
    time_travel_days: float
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime
    time_travel_expires_at: datetime
    expired_at: datetime | None
    # The owner removed the run: it is out of their list and its checkpoints are gone, and the row stays as the
    # organization's record (administrators still see it) until the ledger retention removes it.
    deleted_at: datetime | None = None
    # Which graph owns this approval thread: standalone (/agents/hitl/propose), built-in agent, or supervisor workflow.
    workflow_kind: str = "standalone"
    agent_name: str | None = None
    tool_name: str | None = None
    tool_input: str | None = None
    conversation_id: str | None = None

    def days_left(self, now: datetime | None = None) -> float:
        """Days of time travel remaining (0 once expired)."""
        if self.status == "expired":
            return 0.0
        remaining = (
            self.time_travel_expires_at - (now or datetime.now(UTC))
        ).total_seconds() / 86400
        return round(max(0.0, remaining), 4)


@dataclass(frozen=True)
class HitlEvent:
    id: int
    thread_id: str
    event: str
    actor_id: str | None
    actor_email: str | None
    actor_role: str | None
    detail: dict[str, Any]
    created_at: datetime


_THREAD_COLUMNS = """
    tenant_id, thread_id, owner_id, owner_email, owner_role, request, proposed_action, executed_action, risk_level,
    risk_explanation, status, auto_approved, decision, decision_reason, edited_action, decided_by, decided_by_email,
    decided_by_role, decided_at, result, rewind_count, time_travel_days, created_at, updated_at, last_activity_at,
    time_travel_expires_at, expired_at, deleted_at, workflow_kind, agent_name, tool_name, tool_input, conversation_id
"""


def normalize_status(status: str) -> str:
    """Map graph statuses outside the ledger CHECK constraint (such as ``denied``) to ``failed``."""
    return status if status in STATUSES else "failed"


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= TEXT_CHARS else text[: TEXT_CHARS - 1] + "…"


class HitlLedger:
    def __init__(
        self,
        connection: psycopg.Connection[Any],
        tenant_id: str | None,
        *,
        time_travel_days: float = 7.0,
    ) -> None:
        """``tenant_id=None`` is for maintenance only (``due_for_expiry``, ``mark_expired``): every other method
        needs the organization it works for."""
        self.connection = connection
        self.tenant_id = tenant_id
        self.time_travel_days = time_travel_days

    def _tenant(self) -> str:
        if not self.tenant_id:
            raise ValueError("this ledger is not bound to an organization")
        return self.tenant_id

    # ── schema ───────────────────────────────────────────────────────────────

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS hitl_threads (
                    tenant_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    owner_email TEXT,
                    owner_role TEXT,
                    request TEXT NOT NULL,
                    proposed_action TEXT,
                    executed_action TEXT,
                    risk_level TEXT,
                    risk_explanation TEXT,
                    status TEXT NOT NULL CHECK (status IN {STATUSES!r}),
                    auto_approved BOOLEAN NOT NULL DEFAULT false,
                    decision TEXT CHECK (decision IN ('approve', 'reject', 'edit', 'auto_approved')),
                    decision_reason TEXT,
                    edited_action TEXT,
                    decided_by TEXT,
                    decided_by_email TEXT,
                    decided_by_role TEXT,
                    decided_at TIMESTAMPTZ,
                    result TEXT,
                    rewind_count INTEGER NOT NULL DEFAULT 0,
                    time_travel_days DOUBLE PRECISION NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    time_travel_expires_at TIMESTAMPTZ NOT NULL,
                    expired_at TIMESTAMPTZ,
                    deleted_at TIMESTAMPTZ,
                    workflow_kind TEXT NOT NULL DEFAULT 'standalone' CHECK (workflow_kind IN {WORKFLOW_KINDS!r}),
                    agent_name TEXT,
                    tool_name TEXT,
                    tool_input TEXT,
                    conversation_id TEXT,
                    PRIMARY KEY (tenant_id, thread_id)
                )
                """
            )
            # Tables made before runs could be deleted or linked to agent workflows have no such columns.
            for statement in (
                "ALTER TABLE hitl_threads ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ",
                f"ALTER TABLE hitl_threads ADD COLUMN IF NOT EXISTS workflow_kind TEXT NOT NULL DEFAULT 'standalone' CHECK (workflow_kind IN {WORKFLOW_KINDS!r})",
                "ALTER TABLE hitl_threads ADD COLUMN IF NOT EXISTS agent_name TEXT",
                "ALTER TABLE hitl_threads ADD COLUMN IF NOT EXISTS tool_name TEXT",
                "ALTER TABLE hitl_threads ADD COLUMN IF NOT EXISTS tool_input TEXT",
                "ALTER TABLE hitl_threads ADD COLUMN IF NOT EXISTS conversation_id TEXT",
            ):
                self.connection.execute(statement)
            self.connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS hitl_thread_events (
                    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    event TEXT NOT NULL CHECK (event IN {EVENTS!r}),
                    actor_id TEXT,
                    actor_email TEXT,
                    actor_role TEXT,
                    detail JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    FOREIGN KEY (tenant_id, thread_id)
                        REFERENCES hitl_threads (tenant_id, thread_id) ON DELETE CASCADE
                )
                """
            )
            for statement in (
                "CREATE INDEX IF NOT EXISTS hitl_threads_status_idx ON hitl_threads (tenant_id, status, created_at DESC)",
                "CREATE INDEX IF NOT EXISTS hitl_threads_owner_idx ON hitl_threads (tenant_id, owner_id, created_at DESC)",
                "CREATE INDEX IF NOT EXISTS hitl_threads_expiry_idx ON hitl_threads (time_travel_expires_at) "
                "WHERE status <> 'expired'",
                "CREATE INDEX IF NOT EXISTS hitl_thread_events_thread_idx ON hitl_thread_events (tenant_id, thread_id, id)",
            ):
                self.connection.execute(statement)

    # ── writing ──────────────────────────────────────────────────────────────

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
    ) -> HitlThread:
        """Before the graph runs: a proposal that cannot be recorded must not be executed."""
        if workflow_kind not in WORKFLOW_KINDS:
            raise ValueError(f"unknown workflow_kind: {workflow_kind!r}")
        tenant = self._tenant()
        with self.connection.transaction():
            self.connection.execute(
                """
                INSERT INTO hitl_threads (
                    tenant_id, thread_id, owner_id, owner_email, owner_role, request, status,
                    time_travel_days, time_travel_expires_at, workflow_kind, agent_name, tool_name,
                    tool_input, conversation_id
                ) VALUES (%s, %s, %s, %s, %s, %s, 'proposed', %s, now() + (%s * interval '1 day'), %s, %s, %s, %s, %s)
                """,
                (
                    tenant, thread_id, owner.user_id, owner.email, owner.role, _clip(request),
                    self.time_travel_days, self.time_travel_days, workflow_kind, agent_name,
                    tool_name, _clip(tool_input), conversation_id,
                ),
            )  # fmt: skip
            self._event(
                thread_id, "proposed", owner,
                {
                    "days": self.time_travel_days,
                    "workflow_kind": workflow_kind,
                    **({"correlation_id": correlation_id} if correlation_id else {}),
                    **({"agent_name": agent_name} if agent_name else {}),
                    **({"tool_name": tool_name} if tool_name else {}),
                },
            )  # fmt: skip
        return self.get(thread_id)

    def record_proposed(
        self,
        thread_id: str,
        *,
        proposed_action: str,
        risk_level: str | None,
        risk_explanation: str | None,
        status: str,
        auto_approved: bool = False,
        executed_action: str | None = None,
        result: str | None = None,
        agent_name: str | None = None,
        tool_name: str | None = None,
        tool_input: str | None = None,
    ) -> None:
        """After the graph's first run: what was proposed, how risky it is, and either that it waits for a human or
        (a low-risk action) that it was approved and has already run."""
        with self.connection.transaction():
            self.connection.execute(
                """
                UPDATE hitl_threads SET
                    proposed_action = %s, risk_level = %s, risk_explanation = %s, status = %s,
                    auto_approved = %s, executed_action = %s, result = %s,
                    agent_name = COALESCE(%s, agent_name),
                    tool_name = COALESCE(%s, tool_name),
                    tool_input = COALESCE(%s, tool_input),
                    decision = CASE WHEN %s THEN 'auto_approved' ELSE decision END,
                    decided_at = CASE WHEN %s THEN now() ELSE decided_at END,
                    decision_reason = CASE WHEN %s THEN %s ELSE decision_reason END,
                    updated_at = now()
                WHERE tenant_id = %s AND thread_id = %s AND deleted_at IS NULL AND status <> 'expired'
                """,
                (
                    _clip(proposed_action), risk_level, _clip(risk_explanation), status, auto_approved,
                    _clip(executed_action), _clip(result), agent_name, tool_name, _clip(tool_input),
                    auto_approved, auto_approved, auto_approved,
                    _clip(risk_explanation), self._tenant(), thread_id,
                ),
            )  # fmt: skip
            if auto_approved:
                self._event(
                    thread_id, "completed", None, {"auto_approved": True, "risk": risk_level}
                )
            self._touch(thread_id)

    def record_failed(self, thread_id: str, reason: str) -> None:
        with self.connection.transaction():
            self.connection.execute(
                "UPDATE hitl_threads SET status = 'failed', result = %s, updated_at = now() "
                "WHERE tenant_id = %s AND thread_id = %s AND status <> 'expired'",
                (_clip(reason), self._tenant(), thread_id),
            )
            self._event(thread_id, "failed", None, {"reason": _clip(reason)})

    def claim_decision(
        self,
        thread_id: str,
        actor: Actor,
        decision: str,
        *,
        reason: str = "",
        edited_action: str | None = None,
    ) -> bool:
        """Atomically transition an ``awaiting_approval`` thread to ``approved`` or ``rejected`` before executing.

        Returns False if the thread was already decided, expired, deleted, or claimed by a concurrent request.
        """
        stored_edit = edited_action if decision == "edit" else None
        target_status = "rejected" if decision == "reject" else "approved"
        with self.connection.transaction():
            claimed = self.connection.execute(
                """
                UPDATE hitl_threads SET
                    status = %s, decision = %s, decision_reason = %s, edited_action = %s,
                    decided_by = %s, decided_by_email = %s, decided_by_role = %s,
                    decided_at = now(), updated_at = now()
                WHERE tenant_id = %s AND thread_id = %s
                  AND status = 'awaiting_approval' AND deleted_at IS NULL
                RETURNING thread_id
                """,
                (
                    target_status, decision, _clip(reason), _clip(stored_edit),
                    actor.user_id, actor.email, actor.role,
                    self._tenant(), thread_id,
                ),
            ).fetchone()  # fmt: skip
            if claimed is None:
                return False
            self._event(
                thread_id, "decision", actor,
                {"decision": decision, **({"reason": _clip(reason)} if reason else {}),
                 **({"edited_action": _clip(stored_edit)} if stored_edit is not None else {})},
            )  # fmt: skip
            self._touch(thread_id)
        return True

    def release_decision(self, thread_id: str, *, error: str) -> None:
        """Return a claimed thread back to ``awaiting_approval`` after a resume failure, keeping an audit event."""
        with self.connection.transaction():
            self.connection.execute(
                """
                UPDATE hitl_threads SET
                    status = 'awaiting_approval', decision = NULL, decision_reason = NULL,
                    edited_action = NULL, decided_by = NULL, decided_by_email = NULL,
                    decided_by_role = NULL, decided_at = NULL, updated_at = now()
                WHERE tenant_id = %s AND thread_id = %s
                  AND status IN ('approved', 'rejected') AND deleted_at IS NULL
                """,
                (self._tenant(), thread_id),
            )
            self._event(thread_id, "failed", None, {"error": _clip(error), "recoverable": True})

    def record_decision(
        self,
        thread_id: str,
        actor: Actor,
        decision: str,
        *,
        reason: str = "",
        edited_action: str | None = None,
    ) -> None:
        """Before the decision is applied: who decided what is on record even if applying it then fails."""
        stored_edit = edited_action if decision == "edit" else None
        with self.connection.transaction():
            self.connection.execute(
                """
                UPDATE hitl_threads SET decision = %s, decision_reason = %s, edited_action = %s, decided_by = %s,
                    decided_by_email = %s, decided_by_role = %s, decided_at = now(), updated_at = now()
                WHERE tenant_id = %s AND thread_id = %s AND status <> 'expired' AND deleted_at IS NULL
                """,
                (
                    decision, _clip(reason), _clip(stored_edit), actor.user_id, actor.email, actor.role,
                    self._tenant(), thread_id,
                ),
            )  # fmt: skip
            self._event(
                thread_id, "decision", actor,
                {"decision": decision, **({"reason": _clip(reason)} if reason else {}),
                 **({"edited_action": _clip(stored_edit)} if stored_edit is not None else {})},
            )  # fmt: skip
            self._touch(thread_id)

    def record_outcome(
        self,
        thread_id: str,
        *,
        status: str,
        executed_action: str | None = None,
        result: str | None = None,
        actor: Actor | None = None,
        policy_denied: bool = False,
    ) -> None:
        """After a decision has been applied: the thread's resulting status and, when it ran, what ran."""
        stored_status = normalize_status(status)
        if policy_denied:
            event: str | None = "failed"
            event_actor: Actor | None = None
            detail: dict[str, Any] = {"policy_denied": True, **({"reason": _clip(result)} if result else {})}
        else:
            event = {
                "completed": "completed",
                "rejected": "rejected",
                "failed": "failed",
            }.get(stored_status)
            event_actor = actor
            detail = {"executed_action": _clip(executed_action)} if executed_action else {}
        with self.connection.transaction():
            self.connection.execute(
                """
                UPDATE hitl_threads SET status = %s, executed_action = COALESCE(%s, executed_action),
                    result = COALESCE(%s, result), updated_at = now()
                WHERE tenant_id = %s AND thread_id = %s AND status <> 'expired' AND deleted_at IS NULL
                """,
                (stored_status, _clip(executed_action), _clip(result), self._tenant(), thread_id),
            )
            if event:
                self._event(thread_id, event, event_actor, detail)
            self._touch(thread_id)

    def record_rewind(
        self,
        thread_id: str,
        actor: Actor,
        *,
        from_checkpoint_id: str,
        decision: str | None,
        reason: str = "",
        edited_action: str | None = None,
        status: str | None = None,
        executed_action: str | None = None,
        result: str | None = None,
        error: str | None = None,
    ) -> None:
        """A rewind from an earlier checkpoint, with the override (if any) that was applied, and how it ended."""
        stored_status = normalize_status(status) if status is not None else None
        stored_edit = edited_action if decision == "edit" else None
        detail = {
            "from_checkpoint_id": from_checkpoint_id,
            **({"decision": decision} if decision else {}),
            **({"reason": _clip(reason)} if reason else {}),
            **({"edited_action": _clip(stored_edit)} if stored_edit is not None else {}),
            **({"status": stored_status} if stored_status else {}),
        }
        with self.connection.transaction():
            if error:
                self._event(thread_id, "rewind_failed", actor, {**detail, "error": _clip(error)})
                return
            # The decision's author is the rewinder only when the rewind overrode the decision. Every optional value
            # is COALESCEd against its column (or cast), because PostgreSQL cannot infer the type of a bare parameter.
            overrode = decision is not None
            self.connection.execute(
                """
                UPDATE hitl_threads SET rewind_count = rewind_count + 1, status = COALESCE(%(status)s, status),
                    executed_action = COALESCE(%(executed)s, executed_action), result = COALESCE(%(result)s, result),
                    decision = COALESCE(%(decision)s, decision),
                    decision_reason = COALESCE(%(reason)s, decision_reason),
                    edited_action = COALESCE(%(edited)s, edited_action),
                    decided_by = COALESCE(%(by)s, decided_by),
                    decided_by_email = COALESCE(%(email)s, decided_by_email),
                    decided_by_role = COALESCE(%(role)s, decided_by_role),
                    decided_at = CASE WHEN %(decision)s::text IS NULL THEN decided_at ELSE now() END,
                    updated_at = now()
                WHERE tenant_id = %(tenant)s AND thread_id = %(thread)s AND status <> 'expired' AND deleted_at IS NULL
                """,
                {
                    "status": stored_status, "executed": _clip(executed_action), "result": _clip(result),
                    "decision": decision, "reason": _clip(reason) if overrode else None,
                    "edited": _clip(stored_edit), "by": actor.user_id if overrode else None,
                    "email": actor.email if overrode else None, "role": actor.role if overrode else None,
                    "tenant": self._tenant(), "thread": thread_id,
                },
            )  # fmt: skip
            self._event(thread_id, "rewound", actor, detail)
            self._touch(thread_id)

    def adopt(
        self,
        thread_id: str,
        owner_id: str,
        *,
        request: str,
        proposed_action: str | None,
        risk_level: str | None,
        risk_explanation: str | None,
        status: str,
        executed_action: str | None,
        result: str | None,
        last_activity: datetime,
    ) -> bool:
        """Put a thread that predates the ledger into it, so that it too has a time-travel window (counted from its
        last checkpoint) and is listed. Returns False when it is already there."""
        with self.connection.transaction():
            inserted = self.connection.execute(
                """
                INSERT INTO hitl_threads (
                    tenant_id, thread_id, owner_id, request, proposed_action, risk_level, risk_explanation, status,
                    executed_action, result, time_travel_days, created_at, updated_at, last_activity_at,
                    time_travel_expires_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s + (%s * interval '1 day'))
                ON CONFLICT DO NOTHING RETURNING thread_id
                """,
                (
                    self._tenant(), thread_id, owner_id, _clip(request) or "", _clip(proposed_action), risk_level,
                    _clip(risk_explanation), status, _clip(executed_action), _clip(result), self.time_travel_days,
                    last_activity, last_activity, last_activity, last_activity, self.time_travel_days,
                ),
            ).fetchone()  # fmt: skip
            if inserted is None:
                return False
            self._event(
                thread_id, "proposed", None, {"adopted": True, "days": self.time_travel_days}
            )
        return True

    def _touch(self, thread_id: str) -> None:
        """Activity renews the time-travel window and records the days in force."""
        self.connection.execute(
            """
            UPDATE hitl_threads SET last_activity_at = now(), time_travel_days = %s,
                time_travel_expires_at = now() + (%s * interval '1 day')
            WHERE tenant_id = %s AND thread_id = %s AND status <> 'expired'
            """,
            (self.time_travel_days, self.time_travel_days, self._tenant(), thread_id),
        )

    def _event(
        self, thread_id: str, event: str, actor: Actor | None, detail: dict[str, Any]
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO hitl_thread_events (tenant_id, thread_id, event, actor_id, actor_email, actor_role, detail)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                self._tenant(), thread_id, event, actor.user_id if actor else None,
                actor.email if actor else None, actor.role if actor else None, Jsonb(detail),
            ),
        )  # fmt: skip

    # ── reading ──────────────────────────────────────────────────────────────

    def get(self, thread_id: str) -> HitlThread:
        row = self.connection.execute(
            f"SELECT {_THREAD_COLUMNS} FROM hitl_threads WHERE tenant_id = %s AND thread_id = %s",
            (self._tenant(), thread_id),
        ).fetchone()
        if row is None:
            raise KeyError(thread_id)
        return _thread(row)

    def find(self, thread_id: str) -> HitlThread | None:
        try:
            return self.get(thread_id)
        except KeyError:
            return None

    def list_threads(
        self,
        *,
        owner_id: str | None = None,
        status: str | None = None,
        risk_level: str | None = None,
        before: datetime | None = None,
        before_id: str | None = None,
        limit: int = 50,
        include_deleted: bool = False,
    ) -> list[HitlThread]:
        """The organization's threads, newest first (``owner_id`` narrows to one person's). Runs their owner deleted are
        left out unless ``include_deleted`` (the administrators' record of the organization)."""
        rows = self.connection.execute(
            f"""
            SELECT {_THREAD_COLUMNS} FROM hitl_threads
            WHERE tenant_id = %s AND (%s::text IS NULL OR owner_id = %s) AND (%s::text IS NULL OR status = %s)
              AND (%s::text IS NULL OR risk_level = %s) AND (%s::boolean OR deleted_at IS NULL)
              AND (%s::timestamptz IS NULL OR created_at < %s OR (created_at = %s AND thread_id < %s))
            ORDER BY created_at DESC, thread_id DESC LIMIT %s
            """,
            (
                self._tenant(), owner_id, owner_id, status, status, risk_level, risk_level, include_deleted,
                before, before, before, before_id,
                max(1, min(limit, 200)),
            ),
        ).fetchall()  # fmt: skip
        return [_thread(r) for r in rows]

    def events(self, thread_id: str) -> list[HitlEvent]:
        rows = self.connection.execute(
            """
            SELECT id, thread_id, event, actor_id, actor_email, actor_role, detail, created_at
            FROM hitl_thread_events WHERE tenant_id = %s AND thread_id = %s ORDER BY id
            """,
            (self._tenant(), thread_id),
        ).fetchall()
        return [
            HitlEvent(
                id=int(r["id"]), thread_id=r["thread_id"], event=r["event"], actor_id=r["actor_id"],
                actor_email=r["actor_email"], actor_role=r["actor_role"], detail=dict(r["detail"] or {}),
                created_at=r["created_at"],
            )
            for r in rows
        ]  # fmt: skip

    # ── maintenance (all organizations) ──────────────────────────────────────

    def due_for_expiry(self, limit: int = 100) -> list[HitlThread]:
        """Threads whose time-travel window has ended and whose checkpoints are still there to delete."""
        rows = self.connection.execute(
            f"""
            SELECT {_THREAD_COLUMNS} FROM hitl_threads
            WHERE status <> 'expired' AND deleted_at IS NULL AND time_travel_expires_at <= now()
            ORDER BY time_travel_expires_at LIMIT %s
            """,
            (max(1, limit),),
        ).fetchall()
        return [_thread(r) for r in rows]

    def mark_expired(
        self, thread: HitlThread, *, days: float, checkpoints_deleted: bool = True
    ) -> bool:
        """Record that a thread's time travel ended. Returns False when someone already did (idempotent)."""
        with self.connection.transaction():
            row = self.connection.execute(
                """
                UPDATE hitl_threads SET status = 'expired', expired_at = now(), updated_at = now()
                WHERE tenant_id = %s AND thread_id = %s AND status <> 'expired' RETURNING status
                """,
                (thread.tenant_id, thread.thread_id),
            ).fetchone()
            if row is None:
                return False
            self.connection.execute(
                """
                INSERT INTO hitl_thread_events (tenant_id, thread_id, event, detail) VALUES (%s, %s, 'expired', %s)
                """,
                (
                    thread.tenant_id,
                    thread.thread_id,
                    Jsonb(
                        {
                            "days": days,
                            "was": thread.status,
                            "executed": bool(thread.executed_action),
                            "checkpoints_deleted": checkpoints_deleted,
                            **(
                                {
                                    "note": "the approval was never given, so the action was not executed"
                                }
                                if thread.status == "awaiting_approval"
                                else {}
                            ),
                        }
                    ),
                ),
            )
        return True

    def mark_deleted(self, thread_id: str) -> bool:
        """Record that the owner deleted the run. Returns False when it already was (or is not on the ledger)."""
        row = self.connection.execute(
            """
            UPDATE hitl_threads SET deleted_at = now(), updated_at = now()
            WHERE tenant_id = %s AND thread_id = %s AND deleted_at IS NULL RETURNING thread_id
            """,
            (self._tenant(), thread_id),
        ).fetchone()
        return row is not None

    def purge_ledger(self, retention_days: float, limit: int = 200) -> int:
        """Delete expired or owner-deleted threads (and, by cascade, their events) idle for longer than ``retention_days``."""
        if retention_days <= 0:
            return 0
        with self.connection.transaction():
            result = self.connection.execute(
                """
                DELETE FROM hitl_threads WHERE (tenant_id, thread_id) IN (
                    SELECT tenant_id, thread_id FROM hitl_threads
                    WHERE (status = 'expired' OR deleted_at IS NOT NULL) AND updated_at < now() - (%s * interval '1 day')
                    ORDER BY updated_at LIMIT %s
                )
                """,
                (retention_days, limit),
            )
        return int(result.rowcount)


def _thread(row: dict[str, Any]) -> HitlThread:
    return HitlThread(**{name: row[name] for name in HitlThread.__dataclass_fields__})


@contextmanager
def postgres_hitl_ledger(
    tenant_id: str | None, settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[HitlLedger]:
    from ai_engineer_lab.core.config import get_settings

    cfg = settings or get_settings()
    with open_store_connection(cfg, conn_string) as connection:
        ledger = HitlLedger(connection, tenant_id, time_travel_days=cfg.hitl_time_travel_days)
        ensure_ready("hitl_ledger", connection, ledger.setup)
        yield ledger
