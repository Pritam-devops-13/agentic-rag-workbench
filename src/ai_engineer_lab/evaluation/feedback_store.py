"""Postgres-backed store for judge verdicts and human feedback.

Pairs with ``src/ai_engineer_lab/evaluation/judge.py``: every LLM-judge verdict for a production sample
is recorded here, and a human can later confirm or override that verdict
(``record_human_feedback``). Drift detection reads past runs' scores back out
via ``get_scores_for_run``.

Same contract as ``persistence/postgres_checkpointer.py`` and
``persistence/long_term_store.py``: Postgres is mandatory, not optional — the
context manager raises if it can't connect, and the caller keeps it open for
the lifetime of the judge run.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.persistence.locks import AdvisoryLock

HUMAN_LABELS = {"approve", "reject"}

MIGRATION_LOCK_ID = AdvisoryLock.FEEDBACK_STORE_MIGRATION


def _require_id(value: str, name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{name} must not be empty")
    return normalized


@dataclass(frozen=True)
class FeedbackRow:
    """One judged sample, with any human feedback attached."""

    sample_id: str
    run_id: str
    judge_score: float
    judge_rationale: str
    human_label: str | None
    human_comment: str | None


class FeedbackStore:
    """Owns one Postgres connection for judge verdicts + human feedback.

    Every row belongs to one tenant (a WorkOS organization), and every query is scoped to the
    store's ``tenant_id``, so one organization can neither read nor change another's verdicts even
    by guessing its run ids. ``tenant_id=""`` is the single-user scope used by the CLI and by the API
    when authentication is off; it is also where rows written before tenants existed live, so no
    signed-in organization can see them.
    """

    def __init__(self, connection: psycopg.Connection, tenant_id: str = "") -> None:
        self._connection = connection
        self._tenant_id = tenant_id

    def setup(self) -> None:
        with self._connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_feedback (
                    tenant_id TEXT NOT NULL DEFAULT '',
                    sample_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    judge_score REAL NOT NULL,
                    judge_rationale TEXT NOT NULL DEFAULT '',
                    human_label TEXT,
                    human_comment TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, sample_id, run_id)
                )
                """
            )
            # A table made before tenants existed has no tenant_id and a (sample_id, run_id) key.
            # The check is a plain catalog read, so the ALTERs (which lock the table) only run once.
            cur.execute(
                """
                SELECT a.attname
                FROM pg_index i
                JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                WHERE i.indrelid = 'eval_feedback'::regclass AND i.indisprimary
                """
            )
            key_columns = {row[0] for row in cur.fetchall()}
            if key_columns and "tenant_id" not in key_columns:
                self._migrate_to_tenant_scope(cur)
        self._connection.commit()

    @staticmethod
    def _migrate_to_tenant_scope(cur: psycopg.Cursor) -> None:
        # Another replica may be doing the same: take the lock, then look again.
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
        cur.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_name = 'eval_feedback' AND column_name = 'tenant_id'
              AND table_schema = current_schema()
            """
        )
        if cur.fetchone() is None:
            cur.execute("ALTER TABLE eval_feedback ADD COLUMN tenant_id TEXT NOT NULL DEFAULT ''")
        cur.execute("ALTER TABLE eval_feedback DROP CONSTRAINT IF EXISTS eval_feedback_pkey")
        cur.execute("ALTER TABLE eval_feedback ADD PRIMARY KEY (tenant_id, sample_id, run_id)")

    def record_judgment(
        self,
        sample_id: str,
        run_id: str,
        score: float,
        rationale: str,
    ) -> None:
        normalized_sample_id = _require_id(sample_id, "sample_id")
        normalized_run_id = _require_id(run_id, "run_id")

        with self._connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO eval_feedback (tenant_id, sample_id, run_id, judge_score, judge_rationale)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, sample_id, run_id) DO UPDATE
                    SET judge_score = EXCLUDED.judge_score,
                        judge_rationale = EXCLUDED.judge_rationale
                """,
                (self._tenant_id, normalized_sample_id, normalized_run_id, score, rationale),
            )
        self._connection.commit()

    def record_human_feedback(
        self,
        sample_id: str,
        run_id: str,
        label: str,
        comment: str = "",
    ) -> None:
        normalized_sample_id = _require_id(sample_id, "sample_id")
        normalized_run_id = _require_id(run_id, "run_id")
        if label not in HUMAN_LABELS:
            raise ValueError(f"label must be one of {sorted(HUMAN_LABELS)}")

        with self._connection.cursor() as cur:
            cur.execute(
                """
                UPDATE eval_feedback
                SET human_label = %s, human_comment = %s
                WHERE tenant_id = %s AND sample_id = %s AND run_id = %s
                """,
                (label, comment, self._tenant_id, normalized_sample_id, normalized_run_id),
            )
            if cur.rowcount == 0:
                raise ValueError(
                    f"no judged sample {normalized_sample_id!r} in run {normalized_run_id!r} "
                    "to attach feedback to"
                )
        self._connection.commit()

    def get_scores_for_run(self, run_id: str) -> list[float]:
        normalized_run_id = _require_id(run_id, "run_id")

        with self._connection.cursor() as cur:
            cur.execute(
                "SELECT judge_score FROM eval_feedback WHERE tenant_id = %s AND run_id = %s",
                (self._tenant_id, normalized_run_id),
            )
            return [row[0] for row in cur.fetchall()]

    def get_judged_scores(self, run_id: str) -> dict[str, float]:
        """sample_id -> judge score for everything already judged in this run (what a resumed run skips)."""
        normalized_run_id = _require_id(run_id, "run_id")

        with self._connection.cursor() as cur:
            cur.execute(
                "SELECT sample_id, judge_score FROM eval_feedback WHERE tenant_id = %s AND run_id = %s",
                (self._tenant_id, normalized_run_id),
            )
            return {row[0]: row[1] for row in cur.fetchall()}

    def get_latest_run_id(self, before: str | None = None) -> str | None:
        query = """
            SELECT run_id, max(created_at) AS latest
            FROM eval_feedback
            WHERE tenant_id = %s {exclude}
            GROUP BY run_id
            ORDER BY latest DESC
            LIMIT 1
        """
        sql = query.format(exclude="AND run_id != %s" if before else "")
        params = (self._tenant_id, before) if before else (self._tenant_id,)
        with self._connection.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return row["run_id"] if row else None


@contextmanager
def postgres_feedback_store(
    conn_string: str | None = None, *, tenant_id: str = ""
) -> Iterator[FeedbackStore]:
    """Yield a prepared ``FeedbackStore``; keep the context open while judging.

    Mandatory Postgres, same as ``postgres_checkpointer`` — no in-memory
    fallback. Closing the context closes the underlying connection.
    """
    database_uri = conn_string or get_settings().postgres_tracking_uri

    with psycopg.connect(database_uri) as connection:
        store = FeedbackStore(connection, tenant_id)
        store.setup()
        yield store
