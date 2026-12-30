"""What the app remembers about the invitations it sent: who was invited, with which role, and by whom.

WorkOS keeps the invitation (its state, expiry, the emailed link) but does not return the role it was sent with, so
without this the list of open invitations could not say "invited as administrator". It is also the audit trail of who
invited whom. Nothing secret is kept: never the invitation token or its link.

Best effort for the caller: a failure to record never stops an invitation that was already sent.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.INVITATION_LEDGER_SETUP


class InvitationLedger:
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
                CREATE TABLE IF NOT EXISTS org_invitation_ledger (
                    tenant_id TEXT NOT NULL,
                    invitation_id TEXT NOT NULL,
                    email TEXT NOT NULL,
                    role TEXT NOT NULL,
                    invited_by TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, invitation_id)
                )
                """
            )

    def record(self, invitation_id: str, email: str, role: str, invited_by: str) -> None:
        self.connection.execute(
            """
            INSERT INTO org_invitation_ledger (tenant_id, invitation_id, email, role, invited_by)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, invitation_id) DO NOTHING
            """,
            (self.tenant_id, invitation_id, email.lower(), role, invited_by),
        )

    def roles(self, invitation_ids: Sequence[str]) -> dict[str, str]:
        """The role each of these invitations was sent with (those this app did not send are absent)."""
        if not invitation_ids:
            return {}
        rows = self.connection.execute(
            "SELECT invitation_id, role FROM org_invitation_ledger "
            "WHERE tenant_id = %s AND invitation_id = ANY(%s)",
            (self.tenant_id, list(invitation_ids)),
        ).fetchall()
        return {r["invitation_id"]: r["role"] for r in rows}


@contextmanager
def postgres_invitation_ledger(
    tenant_id: str, settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[InvitationLedger]:
    with open_store_connection(settings, conn_string) as connection:
        ledger = InvitationLedger(connection, tenant_id)
        ensure_ready("invitation_ledger", connection, ledger.setup)
        yield ledger
