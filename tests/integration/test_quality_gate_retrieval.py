"""The retrieval suite of scripts/quality_gate.py against a real PostgreSQL with pgvector (the disposable stack; see
tests/integration/conftest.py): the real chunker, store, full-text search, fusion and reranker."""

from __future__ import annotations

import pytest
import scripts.quality_gate as gate

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def dsn(it_postgres, monkeypatch) -> str:
    try:
        psycopg.connect(it_postgres, connect_timeout=3).close()
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    monkeypatch.setenv(gate.DSN_VARIABLE, it_postgres)
    return it_postgres


def schemas(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'gate_%'"
        )
        return {r[0] for r in rows.fetchall()}


def test_the_retrieval_suite_passes_on_the_real_stack_and_leaves_nothing_behind(dsn) -> None:
    before = schemas(dsn)

    result = gate.run_suite(
        "retrieval",
        rules=gate.load_json(gate.RULES_PATH),
        baseline=gate.load_json(gate.BASELINE_PATH),
        require_all=True,
    )

    assert result.status == "pass", result.failures
    assert {"recall_at_5", "mrr", "hit_rate"} <= set(result.metrics)
    assert result.metrics["hit_rate"] >= 0.8
    assert schemas(dsn) == before, "the scratch schema is dropped"
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone(), (
            "the vector extension lives in public, not in the dropped schema"
        )


def test_the_gate_fails_when_retrieval_returns_nothing_useful(dsn, monkeypatch) -> None:
    from ai_engineer_lab.rag.hybrid_search import HybridSearch

    monkeypatch.setattr(HybridSearch, "search", lambda self, query, **kwargs: [])

    result = gate.run_suite(
        "retrieval",
        rules=gate.load_json(gate.RULES_PATH),
        baseline=gate.load_json(gate.BASELINE_PATH),
        require_all=True,
    )

    assert result.status == "fail"
    assert any(f.startswith("hit_rate") for f in result.failures)


def test_the_scratch_schema_is_dropped_even_when_the_suite_crashes(dsn, monkeypatch) -> None:
    from ai_engineer_lab.rag.vector_store import PgVectorStore

    def boom(self, chunks):
        raise RuntimeError("upsert failed")

    monkeypatch.setattr(PgVectorStore, "upsert", boom)
    before = schemas(dsn)

    result = gate.run_suite(
        "retrieval",
        rules=gate.load_json(gate.RULES_PATH),
        baseline=gate.load_json(gate.BASELINE_PATH),
        require_all=True,
    )

    assert result.status == "fail" and "upsert failed" in result.failures[0]
    assert schemas(dsn) == before
