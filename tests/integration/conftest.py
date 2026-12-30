"""Fixtures for the async-jobs integration tests: a disposable Postgres and RabbitMQ.

Start them with

    docker compose -p ai-lab-it -f tests/integration/jobs_stack/docker-compose.yml up -d --wait

They live in their own Compose project on their own ports, so they never touch the real stack. Every test
that needs them skips itself when they are not running. Override the addresses with JOBS_IT_POSTGRES and
JOBS_IT_RABBITMQ.
"""

from __future__ import annotations

import os
import uuid

import pytest
from diagnostics import dump_threads

IT_POSTGRES = os.getenv("JOBS_IT_POSTGRES", "postgresql://it:it-only-password@127.0.0.1:25433/it")
IT_REDIS = os.getenv("JOBS_IT_REDIS", "redis://127.0.0.1:26379/0")
IT_RABBITMQ = os.getenv("JOBS_IT_RABBITMQ", "amqp://it:it-only-password@127.0.0.1:25672/")
IT_RABBITMQ_API = os.getenv("JOBS_IT_RABBITMQ_API", "http://127.0.0.1:25673/api")


@pytest.fixture
def jobs_conninfo():
    """A scratch schema with the jobs migrations applied; dropped afterwards."""
    psycopg = pytest.importorskip("psycopg")
    from psycopg.conninfo import make_conninfo

    from ai_engineer_lab.jobs.migrations import apply_migrations

    schema = f"jobs_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(IT_POSTGRES, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(
            f"disposable postgres unreachable ({type(exc).__name__}); see tests/integration/conftest.py"
        )
    with admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        conninfo = make_conninfo(IT_POSTGRES, options=f"-c search_path={schema}")
        try:
            apply_migrations(conninfo)
            yield conninfo
        finally:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture
def repo(jobs_conninfo):
    from ai_engineer_lab.jobs.repository import ConnectingDatabase, JobRepository

    return JobRepository(ConnectingDatabase(jobs_conninfo))


@pytest.fixture
def database(jobs_conninfo):
    from ai_engineer_lab.jobs.repository import ConnectingDatabase

    return ConnectingDatabase(jobs_conninfo)


@pytest.fixture
def it_postgres() -> str:
    return IT_POSTGRES


@pytest.fixture
def it_redis():
    """A Redis client on the disposable stack, emptied before and after; skips when it is not running."""
    redis = pytest.importorskip("redis")
    client = redis.Redis.from_url(IT_REDIS, decode_responses=True)
    try:
        client.ping()
    except Exception as exc:
        pytest.skip(
            f"disposable redis unreachable ({type(exc).__name__}); see tests/integration/conftest.py"
        )
    client.flushdb()
    yield client
    client.flushdb()
    client.close()


# ── a database of its own, and a clean broker, per test ──────────────────────


@pytest.fixture
def jobs_database():
    """A whole database (not just a schema) so worker *subprocesses* can use it through POSTGRES_* variables."""
    psycopg = pytest.importorskip("psycopg")
    from types import SimpleNamespace

    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from ai_engineer_lab.jobs.migrations import apply_migrations

    name = f"jobs_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(IT_POSTGRES, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(
            f"disposable postgres unreachable ({type(exc).__name__}); see tests/integration/conftest.py"
        )
    parts = conninfo_to_dict(IT_POSTGRES)
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        dsn = make_conninfo(IT_POSTGRES, dbname=name)
        apply_migrations(dsn)
        env = {
            "POSTGRES_HOST": str(parts.get("host", "127.0.0.1")),
            "POSTGRES_PORT": str(parts.get("port", 5432)),
            "POSTGRES_DB": name,
            "POSTGRES_USER": str(parts.get("user", "")),
            "POSTGRES_PASSWORD": str(parts.get("password", "")),
        }
        try:
            yield SimpleNamespace(dsn=dsn, name=name, env=env)
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def clean_broker():
    """Delete everything this project declares, so that each test starts on an empty broker."""
    httpx = pytest.importorskip("httpx")
    auth = ("it", "it-only-password")
    try:
        httpx.get(f"{IT_RABBITMQ_API}/overview", auth=auth, timeout=3).raise_for_status()
    except Exception as exc:
        pytest.skip(
            f"disposable rabbitmq unreachable ({type(exc).__name__}); see tests/integration/conftest.py"
        )

    def wipe() -> None:
        for queue in ("q.ingest.fast", "q.ingest.bulk", "q.eval.judge", "q.dead"):
            httpx.delete(f"{IT_RABBITMQ_API}/queues/%2F/{queue}", auth=auth, timeout=10)
        for exchange in ("jobs", "jobs.dlx"):
            httpx.delete(f"{IT_RABBITMQ_API}/exchanges/%2F/{exchange}", auth=auth, timeout=10)
        for policy in ("it-work", "it-dead"):
            httpx.delete(f"{IT_RABBITMQ_API}/policies/%2F/{policy}", auth=auth, timeout=10)

    wipe()
    yield IT_RABBITMQ_API
    wipe()


class Harness:
    """Runs a relay and workers in-process against the disposable broker and database."""

    def __init__(self, database, **overrides):
        import asyncio  # noqa: F401  (documented dependency of the methods below)

        from pydantic import SecretStr

        from ai_engineer_lab.core.config import Settings
        from ai_engineer_lab.jobs.repository import ConnectingDatabase, JobRepository

        values = {
            "auth_enabled": False,
            "rabbitmq_host": "127.0.0.1",
            "rabbitmq_port": 25672,
            "rabbitmq_vhost": "/",
            "rabbitmq_user": "it",
            "rabbitmq_password": SecretStr("it-only-password"),
            "jobs_enable_test_handlers": True,
            "jobs_lease_seconds": 5.0,
            "jobs_heartbeat_seconds": 1.0,
            "jobs_retry_base_seconds": 0.2,
            "jobs_retry_cap_seconds": 1.0,
            "jobs_stale_queued_seconds": 10.0,
        }
        values.update(overrides)
        self.database = database
        self.settings = Settings(_env_file=None, **values)
        self.repo = JobRepository(ConnectingDatabase(database.dsn))
        self.relays: list = []
        self.workers: list = []
        self._tasks: list = []

    async def start_relay(self, **kwargs):
        import asyncio

        from ai_engineer_lab.messaging.relay import Relay

        relay = Relay(
            self.settings,
            self.repo,
            dsn=self.database.dsn,
            reconcile_every=1.0,
            idle_poll=0.1,
            **kwargs,
        )
        self.relays.append(relay)
        self._tasks.append(asyncio.create_task(relay.run()))
        return relay

    async def start_worker(self, queues, *, concurrency=1, name=None):
        import asyncio

        from ai_engineer_lab.messaging.worker import Worker

        worker = Worker(
            self.settings, self.repo, queues=queues, concurrency=concurrency,
            name=name or f"it-worker-{len(self.workers)}", poll_max=0.3, shutdown_grace=5.0,
        )  # fmt: skip
        self.workers.append(worker)
        self._tasks.append(asyncio.create_task(worker.run()))
        return worker

    async def wait_for(self, check, *, timeout=30.0, what="condition"):
        import asyncio
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = await asyncio.to_thread(check)
            if value:
                return value
            await asyncio.sleep(0.1)
        dump_threads(f"timed out after {timeout:.0f}s waiting for {what}")
        raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")

    async def wait_state(self, job_id, states, *, timeout=30.0):
        wanted = {
            s.value if hasattr(s, "value") else s
            for s in (states if isinstance(states, (list, tuple, set)) else [states])
        }
        return await self.wait_for(
            lambda: (j := self.repo.get_job(job_id)) is not None and j.state.value in wanted and j,
            timeout=timeout, what=f"job {job_id[:8]} to reach {sorted(wanted)}",
        )  # fmt: skip

    @staticmethod
    def hang(worker) -> None:
        """Make an in-process worker behave like one whose process hung: the handler it is running carries on, but
        it renews no lease and takes no further work. (Cancelling only its heartbeat would leave a zombie that
        could claim the retry itself, lose that lease too, and fail the job for reasons that are not the test's.)"""
        worker._background[0].cancel()  # the heartbeat task
        worker._db_down_until = float("inf")  # its slots stop asking for messages

    def create(self, job_type="test.echo", lane="ingest.fast", payload=None, **kwargs):
        args = {"tenant_id": "org_it", "created_by": "tester", "correlation_id": "req-it-0001"}
        args.update(kwargs)
        return self.repo.create_job(job_type=job_type, lane=lane, payload=payload or {}, **args).job

    async def stop(self):
        import asyncio

        for worker in self.workers:
            worker.stop()
        for relay in self.relays:
            relay.stop()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=15)
            for task in self._tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)


@pytest.fixture
def harness(jobs_database, clean_broker):
    return Harness(jobs_database)
