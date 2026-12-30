"""PostgreSQL storage for CI quality gate results posted by GitHub Actions.

Stores repo-level deterministic evaluation gate outcomes (``scorers``, ``guardrails``,
``retrieval``, ``faithfulness``, ``tool_correctness``) so the platform supervisor can
inspect pass/fail history and score trends inside ``/app/drift``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

SETUP_LOCK_ID = AdvisoryLock.CI_GATE_STORE_SETUP


@dataclass(frozen=True)
class CiGateRun:
    id: int
    git_sha: str
    branch: str
    status: str  # "pass" | "fail"
    suites: list[dict[str, Any]]
    github_run_id: str | None
    created_at: datetime


_COLUMNS = "id, git_sha, branch, status, suites, github_run_id, created_at"


def _row_to_run(row: dict[str, Any]) -> CiGateRun:
    raw_suites = row["suites"]
    suites = raw_suites if isinstance(raw_suites, list) else json.loads(raw_suites)
    return CiGateRun(
        id=int(row["id"]),
        git_sha=str(row["git_sha"]),
        branch=str(row["branch"]),
        status=str(row["status"]),
        suites=suites,
        github_run_id=str(row["github_run_id"]) if row.get("github_run_id") is not None else None,
        created_at=row["created_at"],
    )


class CiGateStore:
    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS ci_quality_gate_runs (
                    id            BIGSERIAL PRIMARY KEY,
                    git_sha       TEXT NOT NULL,
                    branch        TEXT NOT NULL,
                    status        TEXT NOT NULL CHECK (status IN ('pass', 'fail')),
                    suites        JSONB NOT NULL,
                    github_run_id TEXT,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS ci_quality_gate_runs_created_idx
                ON ci_quality_gate_runs (created_at DESC)
                """
            )
            # Retrying the same GitHub Actions upload step updates the existing row idempotently.
            self.connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS ci_quality_gate_runs_gh_run_idx
                ON ci_quality_gate_runs (github_run_id, git_sha)
                WHERE github_run_id IS NOT NULL
                """
            )

    def record_run(
        self,
        *,
        git_sha: str,
        branch: str,
        status: str,
        suites: list[dict[str, Any]],
        github_run_id: str | None = None,
    ) -> tuple[CiGateRun, bool]:
        """Persist one CI gate run. Returns ``(run, created)`` (``created=False`` on idempotent retry)."""
        if status not in ("pass", "fail"):
            raise ValueError("status must be 'pass' or 'fail'")
        payload = json.dumps(suites, allow_nan=False)
        with self.connection.transaction():
            if github_run_id is not None:
                row = self.connection.execute(
                    f"""
                    INSERT INTO ci_quality_gate_runs (git_sha, branch, status, suites, github_run_id)
                    VALUES (%s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (github_run_id, git_sha) WHERE github_run_id IS NOT NULL
                    DO UPDATE SET
                        branch = EXCLUDED.branch,
                        status = EXCLUDED.status,
                        suites = EXCLUDED.suites
                    RETURNING {_COLUMNS}, (xmax = 0) AS inserted
                    """,
                    (git_sha, branch, status, payload, github_run_id),
                ).fetchone()
            else:
                row = self.connection.execute(
                    f"""
                    INSERT INTO ci_quality_gate_runs (git_sha, branch, status, suites, github_run_id)
                    VALUES (%s, %s, %s, %s::jsonb, NULL)
                    RETURNING {_COLUMNS}, true AS inserted
                    """,
                    (git_sha, branch, status, payload),
                ).fetchone()
        assert row is not None
        return _row_to_run(row), bool(row["inserted"])

    def list_runs(
        self,
        *,
        branch: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[CiGateRun]:
        bounded = max(1, min(limit, 200))
        clauses: list[str] = []
        params: list[Any] = []
        if branch is not None:
            clauses.append("branch = %s")
            params.append(branch)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(bounded)
        rows = self.connection.execute(
            f"SELECT {_COLUMNS} FROM ci_quality_gate_runs {where} ORDER BY created_at DESC, id DESC LIMIT %s",
            params,
        ).fetchall()
        return [_row_to_run(r) for r in rows]


@contextmanager
def postgres_ci_gate_store(
    settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[CiGateStore]:
    with open_store_connection(settings, conn_string) as connection:
        store = CiGateStore(connection)
        ensure_ready("ci_gate_store", connection, store.setup)
        yield store
