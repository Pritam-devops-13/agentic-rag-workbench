"""Requests an owner makes of an administrator, and what was decided (docs/access_requests.md).

A workspace owner cannot change who is in the organization or in a workspace, and cannot create an agent: they ask. A
request says what is wanted (``kind``), where (``project_id``), of whom (the person or the agent), and why. An
administrator approves or rejects it; the decision, who made it and when stay on the row, which is the audit trail.

Four kinds:

* ``add_member``    -- put a person in the workspace (an organization member, or someone to invite first);
* ``remove_member`` -- take a person out of the workspace;
* ``create_agent``  -- ask an administrator to build an agent for the workspace;
* ``delete_agent``  -- ask an administrator to delete one of the workspace's agents (``agent_name`` names it).

Rows are never deleted by the app. Nothing secret is kept.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import psycopg

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.ACCESS_REQUESTS_SETUP

Kind = Literal["add_member", "remove_member", "create_agent", "delete_agent"]
Status = Literal["pending", "approved", "rejected"]
KINDS: tuple[str, ...] = ("add_member", "remove_member", "create_agent", "delete_agent")
STATUSES: tuple[str, ...] = ("pending", "approved", "rejected")

COLUMNS = (
    "id, kind, status, project_id, requester_id, requester_email, requester_name, subject_email, subject_user_id, "
    "subject_name, agent_name, agent_purpose, reason, created_at, decided_by, decided_by_name, decided_at, "
    "decision_note, outcome, invitation_id, applied_at, fulfilled_agent, fulfilled_at"
)


class RequestNotPending(Exception):
    """The request was already decided (by another administrator, or earlier)."""


class DuplicateRequest(Exception):
    """An open request for the same thing already exists."""


@dataclass(frozen=True)
class AccessRequest:
    id: str
    kind: str
    status: str
    project_id: str
    requester_id: str
    requester_email: str | None
    requester_name: str | None
    subject_email: str | None
    subject_user_id: str | None
    subject_name: str | None
    agent_name: str | None
    agent_purpose: str | None
    reason: str
    created_at: datetime
    decided_by: str | None
    decided_by_name: str | None
    decided_at: datetime | None
    decision_note: str | None
    outcome: str | None  # granted | invited | removed | agent_to_build | agent_to_delete
    invitation_id: str | None
    applied_at: datetime | None  # an invited person's workspace role is applied at first sign-in
    # For an approved create_agent / delete_agent: the agent the administrator built or deleted for it, and when.
    fulfilled_agent: str | None
    fulfilled_at: datetime | None


def _row(row: dict[str, Any]) -> AccessRequest:
    return AccessRequest(**{name: row[name] for name in AccessRequest.__dataclass_fields__})


class AccessRequestStore:
    def __init__(self, connection: psycopg.Connection[Any], tenant_id: str) -> None:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        self.connection = connection
        self.tenant_id = tenant_id

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS org_access_requests (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('add_member', 'remove_member', 'create_agent', 'delete_agent')),
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'approved', 'rejected')),
                    project_id TEXT NOT NULL,
                    requester_id TEXT NOT NULL,
                    requester_email TEXT,
                    requester_name TEXT,
                    subject_email TEXT,
                    subject_user_id TEXT,
                    subject_name TEXT,
                    agent_name TEXT,
                    agent_purpose TEXT,
                    reason TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    decided_by TEXT,
                    decided_by_name TEXT,
                    decided_at TIMESTAMPTZ,
                    decision_note TEXT,
                    outcome TEXT,
                    invitation_id TEXT,
                    applied_at TIMESTAMPTZ,
                    fulfilled_agent TEXT,
                    fulfilled_at TIMESTAMPTZ,
                    PRIMARY KEY (tenant_id, id)
                )
                """
            )
            self.connection.execute(
                "ALTER TABLE org_access_requests ADD COLUMN IF NOT EXISTS fulfilled_agent TEXT, "
                "ADD COLUMN IF NOT EXISTS fulfilled_at TIMESTAMPTZ"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS org_access_requests_status_idx "
                "ON org_access_requests (tenant_id, status, created_at DESC)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS org_access_requests_requester_idx "
                "ON org_access_requests (tenant_id, requester_id, created_at DESC)"
            )
            # Waiting for an invited person to sign in for the first time.
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS org_access_requests_unapplied_idx "
                "ON org_access_requests (tenant_id, lower(subject_email)) "
                "WHERE status = 'approved' AND outcome = 'invited' AND applied_at IS NULL"
            )

    # ── requesting ───────────────────────────────────────────────────────────

    def create(
        self,
        *,
        kind: str,
        project_id: str,
        requester_id: str,
        requester_email: str | None,
        requester_name: str | None,
        reason: str,
        subject_email: str | None = None,
        subject_user_id: str | None = None,
        subject_name: str | None = None,
        agent_name: str | None = None,
        agent_purpose: str | None = None,
    ) -> AccessRequest:
        """A pending request. Raises ``DuplicateRequest`` when the same thing is already waiting for a decision."""
        request_id = "req_" + secrets.token_hex(8)
        with self.connection.transaction():
            self.connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"access_req:{self.tenant_id}:{kind}:{project_id}",),
            )
            if self._open_duplicate(kind, project_id, subject_email, subject_user_id, agent_name):
                raise DuplicateRequest
            row = self.connection.execute(
                f"""
                INSERT INTO org_access_requests (
                    tenant_id, id, kind, project_id, requester_id, requester_email, requester_name, subject_email,
                    subject_user_id, subject_name, agent_name, agent_purpose, reason
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING {COLUMNS}
                """,
                (
                    self.tenant_id,
                    request_id,
                    kind,
                    project_id,
                    requester_id,
                    requester_email,
                    requester_name,
                    subject_email.lower() if subject_email else None,
                    subject_user_id,
                    subject_name,
                    agent_name,
                    agent_purpose,
                    reason,
                ),
            ).fetchone()
        assert row is not None
        return _row(row)

    def _open_duplicate(
        self,
        kind: str,
        project_id: str,
        subject_email: str | None,
        subject_user_id: str | None,
        agent_name: str | None,
    ) -> bool:
        found = self.connection.execute(
            """
            SELECT 1 FROM org_access_requests
            WHERE tenant_id = %s AND kind = %s AND project_id = %s AND status = 'pending'
              AND COALESCE(lower(subject_email), '') = COALESCE(lower(%s), '')
              AND COALESCE(subject_user_id, '') = COALESCE(%s, '')
              AND COALESCE(lower(agent_name), '') = COALESCE(lower(%s), '')
            LIMIT 1
            """,
            (self.tenant_id, kind, project_id, subject_email, subject_user_id, agent_name),
        ).fetchone()
        return found is not None

    # ── reading ──────────────────────────────────────────────────────────────

    def get(self, request_id: str) -> AccessRequest | None:
        row = self.connection.execute(
            f"SELECT {COLUMNS} FROM org_access_requests WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, request_id),
        ).fetchone()
        return _row(row) if row else None

    def list_for_requester(self, requester_id: str, limit: int = 200) -> list[AccessRequest]:
        rows = self.connection.execute(
            f"SELECT {COLUMNS} FROM org_access_requests WHERE tenant_id = %s AND requester_id = %s "
            "ORDER BY created_at DESC LIMIT %s",
            (self.tenant_id, requester_id, max(1, min(limit, 200))),
        ).fetchall()
        return [_row(r) for r in rows]

    def list_all(self, status: str | None = None, limit: int = 200) -> list[AccessRequest]:
        rows = self.connection.execute(
            f"SELECT {COLUMNS} FROM org_access_requests WHERE tenant_id = %s "
            "AND (%s::text IS NULL OR status = %s) ORDER BY created_at DESC LIMIT %s",
            (self.tenant_id, status, status, max(1, min(limit, 200))),
        ).fetchall()
        return [_row(r) for r in rows]

    def count_pending(self) -> int:
        row = self.connection.execute(
            "SELECT count(*) AS n FROM org_access_requests WHERE tenant_id = %s AND status = 'pending'",
            (self.tenant_id,),
        ).fetchone()
        return int(row["n"]) if row else 0

    # ── deciding ─────────────────────────────────────────────────────────────

    def decide(
        self,
        request_id: str,
        *,
        status: Literal["approved", "rejected"],
        decided_by: str,
        decided_by_name: str | None,
        note: str | None,
    ) -> AccessRequest:
        """Take a pending request to ``approved`` or ``rejected`` in one statement, so two administrators acting at
        once cannot both decide it. Raises ``RequestNotPending`` when it was already decided or does not exist."""
        row = self.connection.execute(
            f"""
            UPDATE org_access_requests
            SET status = %s, decided_by = %s, decided_by_name = %s, decided_at = now(), decision_note = %s
            WHERE tenant_id = %s AND id = %s AND status = 'pending'
            RETURNING {COLUMNS}
            """,
            (status, decided_by, decided_by_name, note, self.tenant_id, request_id),
        ).fetchone()
        if row is None:
            raise RequestNotPending
        return _row(row)

    def reopen(self, request_id: str) -> None:
        """Undo a decision whose effect could not be carried out (WorkOS was unavailable), so it can be tried again."""
        self.connection.execute(
            "UPDATE org_access_requests SET status = 'pending', decided_by = NULL, decided_by_name = NULL, "
            "decided_at = NULL, decision_note = NULL, outcome = NULL, invitation_id = NULL, applied_at = NULL, "
            "fulfilled_agent = NULL, fulfilled_at = NULL "
            "WHERE tenant_id = %s AND id = %s AND status = 'approved'",
            (self.tenant_id, request_id),
        )

    def record_outcome(
        self,
        request_id: str,
        outcome: str,
        *,
        invitation_id: str | None = None,
        applied: bool = False,
    ) -> None:
        self.connection.execute(
            "UPDATE org_access_requests SET outcome = %s, invitation_id = %s, "
            "applied_at = CASE WHEN %s THEN now() ELSE NULL END WHERE tenant_id = %s AND id = %s",
            (outcome, invitation_id, applied, self.tenant_id, request_id),
        )

    def fulfil(self, request_id: str, kind: str, agent_name: str) -> bool:
        """Record that the administrator built (``create_agent``) or deleted (``delete_agent``) ``agent_name`` for this
        approved request. False when the request is not an approved, unfulfilled request of that kind."""
        row = self.connection.execute(
            "UPDATE org_access_requests SET fulfilled_agent = %s, fulfilled_at = now() "
            "WHERE tenant_id = %s AND id = %s AND kind = %s AND status = 'approved' AND fulfilled_at IS NULL "
            "RETURNING id",
            (agent_name, self.tenant_id, request_id, kind),
        ).fetchone()
        return row is not None

    # ── applying a grant to someone who had not joined yet ───────────────────

    def unapplied_for(self, email: str) -> list[AccessRequest]:
        """Approved ``add_member`` requests whose person was invited and has not been given the workspace role yet."""
        rows = self.connection.execute(
            f"""
            SELECT {COLUMNS} FROM org_access_requests
            WHERE tenant_id = %s AND status = 'approved' AND outcome = 'invited' AND applied_at IS NULL
              AND lower(subject_email) = lower(%s)
            ORDER BY created_at
            """,
            (self.tenant_id, email),
        ).fetchall()
        return [_row(r) for r in rows]

    def mark_applied(self, request_id: str) -> None:
        self.connection.execute(
            "UPDATE org_access_requests SET applied_at = now() "
            "WHERE tenant_id = %s AND id = %s AND applied_at IS NULL",
            (self.tenant_id, request_id),
        )


@contextmanager
def postgres_access_requests(
    tenant_id: str, settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[AccessRequestStore]:
    with open_store_connection(settings, conn_string) as connection:
        store = AccessRequestStore(connection, tenant_id)
        ensure_ready("access_requests", connection, store.setup)
        yield store
