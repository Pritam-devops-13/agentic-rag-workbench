"""Tenant-scoped evaluation dataset policies and schedules (PostgreSQL).

Replaces operator-only ``PROMPT_PROMOTION_DATASETS`` entries with per-tenant rows
so each organization configures which MLflow dataset gates each prompt, whether
gating is enabled, which model endpoint is evaluated, and how often scheduled
``eval.prompt`` background jobs run.

The connection runs in autocommit mode with explicit write transactions, matching
``persistence/hitl_ledger.py`` and ``persistence/chat_store.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import psycopg

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.EVAL_POLICY_STORE_SETUP
SCHEDULES = ("off", "daily", "weekly")
EvalSchedule = Literal["off", "daily", "weekly"]
_SCHEDULE_INTERVAL: dict[str, timedelta] = {
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
}


@dataclass(frozen=True)
class TenantEvalPolicy:
    tenant_id: str
    prompt_name: str
    dataset_id: str
    dataset_name: str
    gate_enabled: bool
    evaluation_schedule: str
    model: str | None
    last_eval_job_id: str | None
    last_eval_run_id: str | None
    last_eval_outcome: str | None
    last_eval_mean_score: float | None
    last_eval_delta: float | None
    last_eval_at: datetime | None
    next_run_at: datetime | None
    updated_by: str
    updated_at: datetime


_COLUMNS = """
    tenant_id, prompt_name, dataset_id, dataset_name, gate_enabled,
    evaluation_schedule, model, last_eval_job_id, last_eval_run_id,
    last_eval_outcome, last_eval_mean_score, last_eval_delta, last_eval_at,
    next_run_at, updated_by, updated_at
"""


def next_run_for(schedule: str, *, now: datetime | None = None) -> datetime | None:
    interval = _SCHEDULE_INTERVAL.get(schedule)
    if interval is None:
        return None
    return (now or datetime.now(UTC)) + interval


def _policy(row: dict[str, Any]) -> TenantEvalPolicy:
    return TenantEvalPolicy(**{name: row[name] for name in TenantEvalPolicy.__dataclass_fields__})


class EvalPolicyStore:
    def __init__(self, connection: psycopg.Connection[Any], tenant_id: str | None) -> None:
        """``tenant_id=None`` is only for leader scheduler maintenance (``claim_due_policies``)."""
        self.connection = connection
        self.tenant_id = tenant_id

    def _tenant(self) -> str:
        if not self.tenant_id:
            raise ValueError("this policy store is not bound to an organization")
        return self.tenant_id

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS tenant_eval_policies (
                    tenant_id TEXT NOT NULL,
                    prompt_name TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    dataset_name TEXT NOT NULL,
                    gate_enabled BOOLEAN NOT NULL DEFAULT true,
                    evaluation_schedule TEXT NOT NULL DEFAULT 'off'
                        CHECK (evaluation_schedule IN {SCHEDULES!r}),
                    model TEXT,
                    last_eval_job_id TEXT,
                    last_eval_run_id TEXT,
                    last_eval_outcome TEXT,
                    last_eval_mean_score DOUBLE PRECISION,
                    last_eval_delta DOUBLE PRECISION,
                    last_eval_at TIMESTAMPTZ,
                    next_run_at TIMESTAMPTZ,
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, prompt_name)
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS tenant_eval_policies_due_idx
                ON tenant_eval_policies (next_run_at)
                WHERE evaluation_schedule <> 'off' AND next_run_at IS NOT NULL
                """
            )

    def get(self, prompt_name: str) -> TenantEvalPolicy | None:
        row = self.connection.execute(
            f"SELECT {_COLUMNS} FROM tenant_eval_policies WHERE tenant_id = %s AND prompt_name = %s",
            (self._tenant(), prompt_name),
        ).fetchone()
        return _policy(row) if row is not None else None

    def list_policies(self) -> list[TenantEvalPolicy]:
        rows = self.connection.execute(
            f"SELECT {_COLUMNS} FROM tenant_eval_policies WHERE tenant_id = %s ORDER BY prompt_name",
            (self._tenant(),),
        ).fetchall()
        return [_policy(r) for r in rows]

    def list_all_policies(
        self, *, tenant_id: str | None = None, limit: int = 1000
    ) -> list[TenantEvalPolicy]:
        """Cross-tenant listing for the platform supervisor console only.

        Refuses to run on a tenant-bound store so customer routes can never read another org's policies.
        """
        if self.tenant_id is not None:
            raise ValueError("cross-tenant policy listing requires an unbound store")
        bounded = max(1, min(limit, 2000))
        if tenant_id is not None:
            rows = self.connection.execute(
                f"SELECT {_COLUMNS} FROM tenant_eval_policies WHERE tenant_id = %s ORDER BY prompt_name LIMIT %s",
                (tenant_id, bounded),
            ).fetchall()
        else:
            rows = self.connection.execute(
                f"SELECT {_COLUMNS} FROM tenant_eval_policies ORDER BY tenant_id, prompt_name LIMIT %s",
                (bounded,),
            ).fetchall()
        return [_policy(r) for r in rows]

    def upsert(
        self,
        *,
        prompt_name: str,
        dataset_id: str,
        dataset_name: str,
        gate_enabled: bool = True,
        evaluation_schedule: str = "off",
        model: str | None = None,
        updated_by: str = "",
    ) -> TenantEvalPolicy:
        if evaluation_schedule not in SCHEDULES:
            raise ValueError(f"evaluation_schedule must be one of: {', '.join(SCHEDULES)}")
        next_run = next_run_for(evaluation_schedule)
        tenant = self._tenant()
        with self.connection.transaction():
            self.connection.execute(
                """
                INSERT INTO tenant_eval_policies (
                    tenant_id, prompt_name, dataset_id, dataset_name, gate_enabled,
                    evaluation_schedule, model, next_run_at, updated_by, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (tenant_id, prompt_name) DO UPDATE SET
                    dataset_id = EXCLUDED.dataset_id,
                    dataset_name = EXCLUDED.dataset_name,
                    gate_enabled = EXCLUDED.gate_enabled,
                    evaluation_schedule = EXCLUDED.evaluation_schedule,
                    model = EXCLUDED.model,
                    next_run_at = CASE
                        WHEN EXCLUDED.evaluation_schedule = 'off' THEN NULL
                        WHEN tenant_eval_policies.evaluation_schedule <> EXCLUDED.evaluation_schedule
                             OR tenant_eval_policies.next_run_at IS NULL
                        THEN EXCLUDED.next_run_at
                        ELSE tenant_eval_policies.next_run_at
                    END,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = now()
                """,
                (
                    tenant,
                    prompt_name,
                    dataset_id,
                    dataset_name,
                    gate_enabled,
                    evaluation_schedule,
                    model,
                    next_run,
                    updated_by,
                ),
            )
        policy = self.get(prompt_name)
        assert policy is not None
        return policy

    def delete(self, prompt_name: str) -> bool:
        with self.connection.transaction():
            row = self.connection.execute(
                "DELETE FROM tenant_eval_policies WHERE tenant_id = %s AND prompt_name = %s RETURNING prompt_name",
                (self._tenant(), prompt_name),
            ).fetchone()
        return row is not None

    def record_outcome(
        self,
        prompt_name: str,
        *,
        job_id: str | None,
        run_id: str | None,
        outcome: str,
        mean_score: float | None,
        delta: float | None,
    ) -> None:
        with self.connection.transaction():
            self.connection.execute(
                """
                UPDATE tenant_eval_policies SET
                    last_eval_job_id = %s,
                    last_eval_run_id = %s,
                    last_eval_outcome = %s,
                    last_eval_mean_score = %s,
                    last_eval_delta = %s,
                    last_eval_at = now(),
                    updated_at = now()
                WHERE tenant_id = %s AND prompt_name = %s
                """,
                (job_id, run_id, outcome, mean_score, delta, self._tenant(), prompt_name),
            )

    def claim_due_policies(self, limit: int = 50) -> list[TenantEvalPolicy]:
        """Atomically claim scheduled policies that are due and advance their ``next_run_at``.

        Safe across multiple relay replicas: only the caller whose UPDATE wins receives each row.
        """
        now = datetime.now(UTC)
        with self.connection.transaction():
            rows = self.connection.execute(
                f"""
                WITH due AS (
                    SELECT tenant_id, prompt_name, evaluation_schedule
                    FROM tenant_eval_policies
                    WHERE evaluation_schedule <> 'off'
                      AND next_run_at IS NOT NULL
                      AND next_run_at <= %s
                    ORDER BY next_run_at
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE tenant_eval_policies AS p SET
                    next_run_at = CASE
                        WHEN p.evaluation_schedule = 'daily' THEN %s + interval '1 day'
                        ELSE %s + interval '7 days'
                    END,
                    updated_at = now()
                FROM due
                WHERE p.tenant_id = due.tenant_id AND p.prompt_name = due.prompt_name
                RETURNING {', '.join(f'p.{c.strip()}' for c in _COLUMNS.split(','))}
                """,
                (now, max(1, min(limit, 200)), now, now),
            ).fetchall()
        return [_policy(r) for r in rows]


@contextmanager
def postgres_eval_policy_store(
    tenant_id: str | None, settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[EvalPolicyStore]:
    with open_store_connection(settings, conn_string) as connection:
        store = EvalPolicyStore(connection, tenant_id)
        ensure_ready("eval_policy_store", connection, store.setup)
        yield store
