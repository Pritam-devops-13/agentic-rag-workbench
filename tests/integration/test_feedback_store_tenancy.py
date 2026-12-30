"""The feedback table on a real Postgres: migration of a legacy table, and tenant separation.

Everything happens in a throwaway schema (``search_path``), so a real ``eval_feedback`` table in the
same database is never touched.
"""

from __future__ import annotations

import threading
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.conninfo import make_conninfo  # noqa: E402

from ai_engineer_lab.core.config import get_settings  # noqa: E402
from ai_engineer_lab.evaluation.feedback_store import postgres_feedback_store  # noqa: E402

pytestmark = pytest.mark.integration

LEGACY_TABLE = """
    CREATE TABLE eval_feedback (
        sample_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        judge_score REAL NOT NULL,
        judge_rationale TEXT NOT NULL DEFAULT '',
        human_label TEXT,
        human_comment TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (sample_id, run_id)
    )
"""


@pytest.fixture
def scratch_uri():
    admin_uri = get_settings().postgres_tracking_uri
    schema = f"fb_scratch_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(admin_uri, autocommit=True, connect_timeout=3)
    except Exception as exc:  # no database in this environment
        pytest.skip(f"postgres unreachable: {type(exc).__name__}")
    with admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        try:
            yield make_conninfo(admin_uri, options=f"-c search_path={schema}"), schema, admin_uri
        finally:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


def _legacy_rows(admin_uri: str, schema: str) -> None:
    with psycopg.connect(admin_uri, options=f"-c search_path={schema}") as conn:
        conn.execute(LEGACY_TABLE)
        conn.execute("INSERT INTO eval_feedback (sample_id, run_id, judge_score) VALUES ('s1','r1',0.9)")
        conn.commit()


def test_a_legacy_table_is_migrated_and_its_rows_become_invisible_to_organizations(scratch_uri):
    uri, schema, admin_uri = scratch_uri
    _legacy_rows(admin_uri, schema)

    with postgres_feedback_store(uri, tenant_id="org_A") as store:
        assert store.get_scores_for_run("r1") == []  # the legacy row is nobody's
        assert store.get_latest_run_id() is None
    with postgres_feedback_store(uri) as store:  # the single-user scope still has them
        assert store.get_scores_for_run("r1") == [pytest.approx(0.9)]


def test_setup_is_idempotent(scratch_uri):
    uri, schema, admin_uri = scratch_uri
    _legacy_rows(admin_uri, schema)

    for _ in range(3):
        with postgres_feedback_store(uri, tenant_id="org_A"):
            pass

    with psycopg.connect(admin_uri, options=f"-c search_path={schema}") as conn:
        key = conn.execute(
            """SELECT array_agg(a.attname ORDER BY a.attname) FROM pg_index i
               JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
               WHERE i.indrelid = 'eval_feedback'::regclass AND i.indisprimary"""
        ).fetchone()[0]
    assert key == ["run_id", "sample_id", "tenant_id"]


def test_two_organizations_with_the_same_ids_do_not_collide_or_see_each_other(scratch_uri):
    uri, *_ = scratch_uri

    with postgres_feedback_store(uri, tenant_id="org_A") as a, postgres_feedback_store(
        uri, tenant_id="org_B"
    ) as b:
        a.record_judgment("s1", "run-1", 0.9, "A says good")
        b.record_judgment("s1", "run-1", 0.1, "B says bad")  # same ids, a different organization

        assert a.get_scores_for_run("run-1") == [pytest.approx(0.9)]
        assert b.get_scores_for_run("run-1") == [pytest.approx(0.1)]

        # B cannot attach feedback to a row that only A has
        a.record_judgment("only-a", "run-9", 0.5, "x")
        with pytest.raises(ValueError):
            b.record_human_feedback("only-a", "run-9", "approve")

        # the "latest run" baseline never comes from another organization
        a.record_judgment("s2", "run-2", 0.4, "x")
        assert b.get_latest_run_id(before="run-1") is None
        assert a.get_latest_run_id(before="run-2") in {"run-1", "run-9"}


def test_two_replicas_migrating_at_once_end_with_one_correct_table(scratch_uri):
    uri, schema, admin_uri = scratch_uri
    _legacy_rows(admin_uri, schema)
    errors: list[Exception] = []

    def start() -> None:
        try:
            with postgres_feedback_store(uri, tenant_id="org_A"):
                pass
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == []
