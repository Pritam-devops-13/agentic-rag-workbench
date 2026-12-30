"""Schema warm-up at API start: best-effort, and it also prepares the job tables when jobs are on."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import ai_engineer_lab.api.schema_warmup as warmup
import pytest

pytestmark = pytest.mark.unit


class FakeLockConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.busy_polls = 0  # how many times the lock is reported taken by another replica

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def execute(self, sql, params=None):
        self.statements.append(sql)
        if "try_advisory_lock" in sql:
            free = self.busy_polls <= 0
            self.busy_polls -= 1
            return SimpleNamespace(fetchone=lambda: (free,))
        return SimpleNamespace(fetchone=lambda: None)


@pytest.fixture
def setup(monkeypatch):
    lock = FakeLockConnection()
    migrated: list[str] = []
    monkeypatch.setattr(warmup.psycopg, "connect", lambda *a, **k: lock)
    monkeypatch.setattr(warmup.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(warmup, "_warmups", lambda: [("store", lambda: nullcontext())])
    monkeypatch.setattr(warmup, "_migrate_jobs", lambda: migrated.append("jobs"))

    def jobs(enabled: bool) -> None:
        monkeypatch.setattr(
            warmup,
            "get_settings",
            lambda: SimpleNamespace(postgres_tracking_uri="postgresql://x", jobs_enabled=enabled),
        )

    return SimpleNamespace(lock=lock, migrated=migrated, jobs=jobs)


def test_the_job_tables_are_prepared_only_when_jobs_are_enabled(setup) -> None:
    setup.jobs(False)
    assert warmup.warm_up_schemas() == [] and setup.migrated == []

    setup.jobs(True)
    assert warmup.warm_up_schemas() == [] and setup.migrated == ["jobs"]


def test_a_failing_job_migration_is_reported_and_never_stops_startup(setup, monkeypatch) -> None:
    setup.jobs(True)

    def boom():
        raise RuntimeError("database says no")

    monkeypatch.setattr(warmup, "_migrate_jobs", boom)

    assert warmup.warm_up_schemas() == ["jobs_schema"]


def test_the_migration_runs_while_the_warm_up_lock_is_held_and_the_lock_is_always_released(
    setup, monkeypatch
) -> None:
    setup.jobs(True)
    order: list[str] = []
    monkeypatch.setattr(warmup, "_migrate_jobs", lambda: order.append("migrate"))
    original = setup.lock.execute

    def record(sql, params=None):
        order.append("lock" if "advisory_lock" in sql and "un" not in sql else "unlock")
        return original(sql, params)

    setup.lock.execute = record

    warmup.warm_up_schemas()

    assert order == ["lock", "migrate", "unlock"]


def test_a_replica_waiting_for_the_lock_polls_and_never_blocks_inside_the_database(setup) -> None:
    """The regression guard for the first-boot deadlock: no statement that can wait on the lock may be issued.

    A blocking ``pg_advisory_lock`` holds a snapshot while it waits, and the holder's ``CREATE INDEX CONCURRENTLY``
    waits for that snapshot (proved on real containers; see docs/async_jobs.md).
    """
    setup.jobs(True)
    setup.lock.busy_polls = 3

    assert warmup.warm_up_schemas() == [] and setup.migrated == ["jobs"]

    locking = [s for s in setup.lock.statements if "advisory_lock" in s]
    assert len(locking) == 4 and all("try_advisory_lock" in s for s in locking)
    assert not any(s.startswith("SELECT pg_advisory_lock") for s in setup.lock.statements)


def test_a_lock_that_never_frees_is_reported_and_runs_nothing_and_unlocks_nothing(
    setup, monkeypatch
) -> None:
    setup.jobs(True)
    setup.lock.busy_polls = 10**9
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(warmup.time, "monotonic", lambda: next(clock))

    assert warmup.warm_up_schemas() == ["lock"]

    assert setup.migrated == []
    assert not any("unlock" in s for s in setup.lock.statements), "it never held the lock"
