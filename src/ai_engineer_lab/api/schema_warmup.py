"""Create the shared Postgres tables once at startup, under an advisory lock.

Most store factories (``postgres_vector_store``, ``postgres_semantic_cache``,
``postgres_feedback_store``, LangGraph's checkpointer and store) run their
``CREATE TABLE IF NOT EXISTS`` setup on *every* request. When the tables do not
exist yet, two processes doing that at the same moment can collide on
PostgreSQL's catalogs. With several API replicas starting together that first
use is exactly when it happens.

Running each setup once here, serialized across replicas, means later
per-request calls are no-ops against existing tables. It is deliberately
best-effort: a database that is down at start must not stop the API from
starting (the auth store already fails loudly when auth is on).

This is a stopgap, not the migration refactor; the per-request setup calls are
left in place for now.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager

import psycopg

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.persistence.locks import AdvisoryLock

logger = logging.getLogger(__name__)

WARMUP_LOCK_ID = AdvisoryLock.SCHEMA_WARMUP
CONNECT_TIMEOUT_SECONDS = 5
# The lock is polled, never waited for inside the database (see _acquire_warmup_lock). The deadline is longer
# than a first boot (every table and index built) so a healthy peer is waited for, and finite so a wedged one is not.
LOCK_POLL_SECONDS = 0.5
LOCK_WAIT_SECONDS = 180.0


def _warmups() -> list[tuple[str, Callable[[], AbstractContextManager[object]]]]:
    """Each store factory that creates tables on entry (imported lazily)."""
    from ai_engineer_lab.caching.cache import postgres_semantic_cache
    from ai_engineer_lab.evaluation.feedback_store import postgres_feedback_store
    from ai_engineer_lab.persistence.long_term_store import postgres_long_term_store
    from ai_engineer_lab.persistence.postgres_checkpointer import postgres_checkpointer
    from ai_engineer_lab.rag.tenant_store import postgres_tenant_vector_store
    from ai_engineer_lab.rag.vector_store import HashingEmbedder, postgres_vector_store

    embedder = HashingEmbedder()
    return [
        ("vector_store", lambda: postgres_vector_store(embedder)),
        ("tenant_vector_store", lambda: postgres_tenant_vector_store(embedder, "schema-warmup")),
        ("semantic_cache", lambda: postgres_semantic_cache(embedder)),
        ("feedback_store", postgres_feedback_store),
        ("long_term_store", postgres_long_term_store),
        ("chat_history", _chat_history),
        ("eval_policies", _eval_policies),
        ("ci_gate_runs", _ci_gate_runs),
        ("checkpointer", postgres_checkpointer),
    ]


def _chat_history() -> AbstractContextManager[object]:
    from ai_engineer_lab.persistence.chat_store import postgres_chat_store

    return postgres_chat_store("schema-warmup")


def _eval_policies() -> AbstractContextManager[object]:
    from ai_engineer_lab.persistence.eval_policy_store import postgres_eval_policy_store

    return postgres_eval_policy_store("schema-warmup")


def _ci_gate_runs() -> AbstractContextManager[object]:
    from ai_engineer_lab.persistence.ci_gate_store import postgres_ci_gate_store

    return postgres_ci_gate_store()


def _migrate_jobs() -> None:
    """Create or update the background-job tables (also done by the relay; whichever starts first does it)."""
    from ai_engineer_lab.jobs.migrations import apply_migrations

    apply_migrations(get_settings().postgres_tracking_uri)


def _acquire_warmup_lock(lock: psycopg.Connection) -> None:
    """Take the session lock by polling ``pg_try_advisory_lock``; raise ``TimeoutError`` at the deadline.

    A blocking ``pg_advisory_lock`` must not be used here. A statement that waits holds a snapshot, and LangGraph's
    store setup runs ``CREATE INDEX CONCURRENTLY``, which waits for every older snapshot to go away. With two
    replicas on an empty database the one holding the lock waits for the one waiting for the lock: a deadlock
    PostgreSQL cannot see (the holder and the index build are two connections of one process) and that never ends.
    """
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        row = lock.execute("SELECT pg_try_advisory_lock(%s)", (WARMUP_LOCK_ID,)).fetchone()
        if row and row[0]:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"schema warm-up lock not free after {LOCK_WAIT_SECONDS:.0f}s")
        time.sleep(LOCK_POLL_SECONDS)


def warm_up_schemas() -> list[str]:
    """Run every store setup once; return the names that failed. Never raises."""
    failed: list[str] = []
    try:
        lock = psycopg.connect(
            get_settings().postgres_tracking_uri,
            autocommit=True,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning("schema warm-up skipped: database unreachable (%s)", type(exc).__name__)
        return ["database"]

    try:
        with lock:
            _acquire_warmup_lock(lock)
            try:
                for name, factory in _warmups():
                    try:
                        with factory():
                            logger.debug("schema warm-up succeeded for %s", name)
                    except Exception as exc:
                        failed.append(name)
                        logger.warning("schema warm-up failed for %s: %s", name, type(exc).__name__)
                if get_settings().jobs_enabled:
                    # Its own migration lock (714028695) differs from this one, and the relay takes only that one.
                    try:
                        _migrate_jobs()
                    except Exception as exc:
                        failed.append("jobs_schema")
                        logger.warning("schema warm-up failed for jobs: %s", type(exc).__name__)
            finally:
                lock.execute("SELECT pg_advisory_unlock(%s)", (WARMUP_LOCK_ID,))
    except Exception as exc:
        logger.warning("schema warm-up aborted: %s", type(exc).__name__)
        failed.append("lock")
    return failed
