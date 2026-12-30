"""Database schema for async jobs, applied by a small forward-only migration runner.

The project has no ORM and MLflow already owns ``alembic_version`` in the shared database, so a few numbered
SQL migrations are recorded in their own ``async_schema_migrations`` table instead. Every table here is
prefixed ``async_`` because MLflow also owns a table called ``jobs`` in the same database.

Rules for adding a migration: append to ``MIGRATIONS`` with the next number, never edit an applied one (its
checksum is verified and a mismatch stops the start-up), and keep it additive so the previous release can
still run against the new schema.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

import psycopg

from ai_engineer_lab.jobs.states import ACTIVE_STATES, TRANSITIONS, JobState, sql_list
from ai_engineer_lab.persistence.locks import AdvisoryLock

logger = logging.getLogger(__name__)

MIGRATION_LOCK_ID = AdvisoryLock.ASYNC_JOBS_MIGRATION
RECONCILER_LOCK_ID = AdvisoryLock.ASYNC_JOBS_RECONCILER


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def _transition_pairs() -> str:
    return ",".join(
        f"('{old.value}','{new.value}')"
        for old, targets in TRANSITIONS.items()
        for new in sorted(targets)
    )


_STATES = ",".join(f"'{s.value}'" for s in JobState)

_0001 = f"""
CREATE TABLE IF NOT EXISTS async_jobs (
    job_id           uuid PRIMARY KEY,
    tenant_id        text NOT NULL,
    job_type         text NOT NULL,
    lane             text NOT NULL,
    state            text NOT NULL CHECK (state IN ({_STATES})),
    created_by       text NOT NULL,
    idempotency_key  text,
    payload          jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    -- attempt is a fence token: it only grows. Every new dispatch (retry, release, lease expiry, replay)
    -- gets the next number, so a late message or a late write from an older attempt is recognised and dropped.
    attempt          integer NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    -- failures is the retry budget. A worker that shuts down cleanly does not spend it; a lost lease does.
    failures         integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
    max_attempts     integer NOT NULL DEFAULT 4 CHECK (max_attempts >= 1),
    progress         jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    result           jsonb,
    error            jsonb,
    correlation_id   text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    queued_at        timestamptz,
    started_at       timestamptz,
    finished_at      timestamptz,
    heartbeat_at     timestamptz,
    locked_by        text,
    lease_expires_at timestamptz,
    next_run_at      timestamptz,
    deadline_at      timestamptz,
    cancel_requested boolean NOT NULL DEFAULT false,
    has_blob         boolean NOT NULL DEFAULT false,
    blob_purged_at   timestamptz,
    version          integer NOT NULL DEFAULT 1,
    updated_at       timestamptz NOT NULL DEFAULT now()
) WITH (fillfactor = 70);

CREATE INDEX IF NOT EXISTS async_jobs_owner ON async_jobs (tenant_id, created_by, created_at DESC);
CREATE INDEX IF NOT EXISTS async_jobs_tenant_state ON async_jobs (tenant_id, state);
CREATE INDEX IF NOT EXISTS async_jobs_lease ON async_jobs (lease_expires_at) WHERE state = 'RUNNING';
CREATE INDEX IF NOT EXISTS async_jobs_waiting ON async_jobs (queued_at)
    WHERE state IN ({sql_list([JobState.PENDING, JobState.QUEUED])});
-- One live job per (organization, user, content): a repeated upload returns the job already in flight.
-- Finished and failed jobs are outside the index, so uploading again after a failure or a delete works.
CREATE UNIQUE INDEX IF NOT EXISTS async_jobs_active_idempotency
    ON async_jobs (tenant_id, created_by, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND state IN ({sql_list(list(ACTIVE_STATES))});

CREATE TABLE IF NOT EXISTS async_job_blobs (
    job_id      uuid PRIMARY KEY REFERENCES async_jobs (job_id) ON DELETE CASCADE,
    content     bytea NOT NULL,
    sha256      text NOT NULL,
    size_bytes  bigint NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS async_job_events (
    seq             bigserial PRIMARY KEY,
    job_id          uuid NOT NULL REFERENCES async_jobs (job_id) ON DELETE CASCADE,
    ts              timestamptz NOT NULL DEFAULT now(),
    event_type      text NOT NULL,
    from_state      text,
    to_state        text,
    attempt         integer,
    actor           text,
    correlation_id  text,
    detail          jsonb NOT NULL DEFAULT '{{}}'::jsonb
);
CREATE INDEX IF NOT EXISTS async_job_events_job ON async_job_events (job_id, seq);

CREATE TABLE IF NOT EXISTS async_outbox (
    id            bigserial PRIMARY KEY,
    message_id    uuid NOT NULL UNIQUE,
    job_id        uuid,
    exchange      text NOT NULL,
    routing_key   text NOT NULL,
    body          jsonb NOT NULL,
    headers       jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    available_at  timestamptz NOT NULL DEFAULT now(),
    locked_until  timestamptz,
    published_at  timestamptz,
    attempts      integer NOT NULL DEFAULT 0,
    last_error    text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
-- Read by publishing order of availability, never by id: ids are assigned before commit, so id order is not
-- commit order and a cursor on id could skip a row that commits late.
CREATE INDEX IF NOT EXISTS async_outbox_pending ON async_outbox (available_at) WHERE published_at IS NULL;
CREATE INDEX IF NOT EXISTS async_outbox_job ON async_outbox (job_id) WHERE published_at IS NULL;

CREATE TABLE IF NOT EXISTS async_dead_letters (
    id           bigserial PRIMARY KEY,
    job_id       uuid,
    attempt      integer,
    reason       text NOT NULL,
    queue        text,
    routing_key  text,
    headers      jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    body         text,
    action       text,
    received_at  timestamptz NOT NULL DEFAULT now()
);

-- Defence in depth: the repository only ever makes legal moves, and this makes an illegal one impossible even
-- for a hand-written UPDATE. The pairs are generated from ai_engineer_lab.jobs.states.TRANSITIONS.
CREATE OR REPLACE FUNCTION async_jobs_enforce_transition() RETURNS trigger AS $$
BEGIN
    IF NEW.state IS DISTINCT FROM OLD.state THEN
        IF NOT ((OLD.state, NEW.state) IN ({_transition_pairs()})) THEN
            RAISE EXCEPTION 'invalid job transition % -> %', OLD.state, NEW.state USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS async_jobs_transition ON async_jobs;
CREATE TRIGGER async_jobs_transition BEFORE UPDATE OF state ON async_jobs
    FOR EACH ROW EXECUTE FUNCTION async_jobs_enforce_transition();
"""

# What the folder watcher (ingestion_watcher/) has already dealt with, so a restart does not upload the whole
# folder again. Additive: the previous release ignores the table.
_0002 = """
CREATE TABLE IF NOT EXISTS async_folder_seen (
    path        text PRIMARY KEY,
    size_bytes  bigint NOT NULL,
    mtime_ns    bigint NOT NULL,
    sha256      text NOT NULL,
    status      text NOT NULL CHECK (status IN ('submitted', 'rejected')),
    job_id      text,
    detail      text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
"""

MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "jobs, events, outbox, blobs, dead letters", _0001),
    Migration(2, "folder watcher ledger", _0002),
)


class MigrationChecksumError(RuntimeError):
    """An applied migration was edited afterwards."""


def apply_migrations(conninfo: str, *, migrations: tuple[Migration, ...] = MIGRATIONS) -> list[int]:
    """Apply every migration that is not recorded yet. Safe to run from many processes at once.

    Returns the versions applied by this call.
    """
    applied_now: list[int] = []
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS async_schema_migrations (
                    version     integer PRIMARY KEY,
                    name        text NOT NULL,
                    checksum    text NOT NULL,
                    applied_at  timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            done = {
                row[0]: row[1]
                for row in conn.execute("SELECT version, checksum FROM async_schema_migrations")
            }
            for migration in migrations:
                if migration.version in done:
                    if done[migration.version] != migration.checksum:
                        raise MigrationChecksumError(
                            f"migration {migration.version} ({migration.name}) was changed after it was applied"
                        )
                    continue
                with conn.transaction():
                    conn.execute(migration.sql)
                    conn.execute(
                        "INSERT INTO async_schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                        (migration.version, migration.name, migration.checksum),
                    )
                applied_now.append(migration.version)
                logger.info(
                    "applied async-jobs migration %s: %s", migration.version, migration.name
                )
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))
    return applied_now
