"""Failure injection against the real containers of the messaging overlay.

Everything here is opt-in and isolated:

* only runs with ``RUN_CHAOS=1`` (it starts, kills and restarts containers);
* uses its own Compose project (``ai-lab-chaos``), network, volumes and loopback ports, and its own image tag, so
  it never touches the real stack, its data, or the API's ``latest`` image;
* runs the *real* overlay file, unmodified, over a minimal stand-in for the main stack.

Build the image once (a few minutes), then run:

    docker build -f docker/Dockerfile.agent -t ai-engineer-chaos:test .
    RUN_CHAOS=1 pytest tests/chaos -m chaos -p no:cacheprovider --no-cov
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.getenv("CHAOS_IMAGE", "ai-engineer-chaos:test")
POSTGRES_PORT = int(os.getenv("CHAOS_POSTGRES_PORT", "26433"))
API_PORT = int(os.getenv("CHAOS_API_PORT", "28001"))
MANAGEMENT_PORT = int(os.getenv("CHAOS_RABBITMQ_MANAGEMENT_PORT", "28672"))
SEAWEEDFS_PORT = int(os.getenv("CHAOS_SEAWEEDFS_PORT", "28333"))
PROJECT = "ai-lab-chaos"
TENANT = "org_chaos"


def pytest_collection_modifyitems(config, items):
    if os.getenv("RUN_CHAOS") == "1":
        return
    skip = pytest.mark.skip(
        reason="failure-injection tests: set RUN_CHAOS=1 (see tests/chaos/conftest.py)"
    )
    for item in items:
        if "chaos" in item.keywords:
            item.add_marker(skip)


class Stack:
    """The running chaos project, and the levers the tests pull."""

    def __init__(self) -> None:
        pw = lambda: secrets.token_hex(12)  # noqa: E731
        key = lambda: secrets.token_hex(20)  # noqa: E731  (SeaweedFS keys must be hex)
        self.env = {
            **os.environ,
            "JOBS_IMAGE": IMAGE,
            # Time travel ends after ~3 minutes (the real default is 7 days), checked every 5 seconds.
            "HITL_TIME_TRAVEL_DAYS": "0.002",
            "HITL_PURGE_EVERY_SECONDS": "5",
            # What a real .env contains. The relay and workers must not depend on it being false.
            "AUTH_ENABLED": "true",
            "POSTGRES_DB": "chaos",
            "POSTGRES_USER": "chaos",
            "POSTGRES_PASSWORD": pw(),
            "RABBITMQ_ADMIN_PASSWORD": pw(),
            "RABBITMQ_RELAY_PASSWORD": pw(),
            "RABBITMQ_WORKER_PASSWORD": pw(),
            "RABBITMQ_MANAGEMENT_PORT": str(MANAGEMENT_PORT),
            "SEAWEEDFS_ADMIN_ACCESS_KEY": key(),
            "SEAWEEDFS_ADMIN_SECRET_KEY": key(),
            "DOCUMENT_STORAGE_ACCESS_KEY": key(),
            "DOCUMENT_STORAGE_SECRET_KEY": key(),
            "CHAOS_SEAWEEDFS_PORT": str(SEAWEEDFS_PORT),
            "CHAOS_POSTGRES_PORT": str(POSTGRES_PORT),
            "CHAOS_API_PORT": str(API_PORT),
        }
        self.files = [
            ROOT / "tests/chaos/docker-compose.base.yml",
            ROOT / "docker/docker-compose.messaging.yml",
            ROOT / "tests/chaos/docker-compose.chaos.yml",
            # The real storage overlay too, so every scenario also runs with originals being kept.
            ROOT / "docker/docker-compose.storage.yml",
            ROOT / "docker/docker-compose.storage-messaging.yml",
            ROOT / "tests/chaos/docker-compose.storage-chaos.yml",
        ]
        self.dsn = (
            f"postgresql://chaos:{self.env['POSTGRES_PASSWORD']}@127.0.0.1:{POSTGRES_PORT}/chaos"
        )
        self.api_url = f"http://127.0.0.1:{API_PORT}"
        self.management_url = f"http://127.0.0.1:{MANAGEMENT_PORT}"
        self._repo = None

    # ── docker compose ──────────────────────────────────────────────────────

    def compose(
        self, *args: str, check: bool = True, timeout: float = 300
    ) -> subprocess.CompletedProcess:
        command = ["docker", "compose", "-p", PROJECT, "--project-directory", str(ROOT / "docker")]
        for file in self.files:
            command += ["-f", str(file)]
        result = subprocess.run(
            [*command, *args], env=self.env, capture_output=True, text=True, timeout=timeout
        )
        if check and result.returncode != 0:
            raise AssertionError(
                f"docker compose {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"
            )
        return result

    def up(self) -> None:
        self.compose("up", "-d", "--wait", "--wait-timeout", "240", timeout=420)

    def down(self) -> None:
        self.compose("down", "-v", "--remove-orphans", check=False, timeout=180)

    def state(self, service: str) -> dict[str, Any]:
        out = self.compose("ps", "-a", "--format", "json", service, check=False).stdout
        rows = [json.loads(line) for line in out.splitlines() if line.strip()]
        return rows[0] if rows else {}

    def wait_until(
        self, check, *, timeout: float = 90, what: str = "condition", interval: float = 1.0
    ):
        deadline = time.monotonic() + timeout
        last: Any = None
        while time.monotonic() < deadline:
            last = check()
            if last:
                return last
            time.sleep(interval)
        raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what} (last: {last!r})")

    def wait_healthy(self, *services: str, timeout: float = 120) -> None:
        for service in services:
            self.wait_until(
                lambda s=service: (
                    self.state(s).get("Health") in ("healthy", "")
                    and self.state(s).get("State") == "running"
                ),
                timeout=timeout,
                what=f"{service} to be running and healthy",
            )

    def logs(self, service: str, tail: int = 80) -> str:
        return self.compose("logs", "--no-color", "--tail", str(tail), service, check=False).stdout

    def s3(self, *, admin: bool = False):
        """A client for the stack's SeaweedFS, as the application (default) or as its administrator."""
        import boto3
        from botocore.config import Config

        prefix = "SEAWEEDFS_ADMIN" if admin else "DOCUMENT_STORAGE"
        return boto3.client(
            "s3",
            endpoint_url=f"http://127.0.0.1:{SEAWEEDFS_PORT}",
            aws_access_key_id=self.env[f"{prefix}_ACCESS_KEY"],
            aws_secret_access_key=self.env[f"{prefix}_SECRET_KEY"],
            region_name="us-east-1",
            config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 1}),
        )

    def rabbitmqctl(self, *args: str) -> str:
        return self.compose("exec", "-T", "rabbitmq", "rabbitmqctl", *args).stdout

    # ── the database and the API ────────────────────────────────────────────

    @property
    def repo(self):
        from ai_engineer_lab.jobs.repository import ConnectingDatabase, JobRepository

        if self._repo is None:
            self._repo = JobRepository(ConnectingDatabase(self.dsn))
        return self._repo

    def create(self, job_type: str = "test.echo", *, lane: str = "ingest.fast", **payload):
        return self.repo.create_job(
            tenant_id=TENANT, created_by="chaos", job_type=job_type, lane=lane,
            payload=payload, correlation_id=f"chaos-{secrets.token_hex(4)}",
        ).job  # fmt: skip

    def states(self, job_ids: list[str]) -> dict[str, str]:
        return {i: self.repo.get_job(i).state.value for i in job_ids}

    def wait_terminal(self, job_ids: list[str], *, timeout: float = 120) -> dict[str, str]:
        def check():
            try:
                states = self.states(job_ids)
            except Exception:  # the database may be down on purpose: ask again
                return None
            return (
                states
                if all(s in {"COMPLETED", "FAILED", "CANCELLED"} for s in states.values())
                else None
            )

        return self.wait_until(
            check, timeout=timeout, what=f"{len(job_ids)} job(s) to finish", interval=1.0
        )

    def audit(self) -> list[str]:
        from ai_engineer_lab.jobs.audit import audit

        return audit(self.repo.database, grace_seconds=30)


@pytest.fixture(scope="session")
def stack():
    if os.getenv("RUN_CHAOS") != "1":
        pytest.skip("set RUN_CHAOS=1")
    inspected = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True)
    if inspected.returncode != 0:
        pytest.fail(
            f"image {IMAGE} does not exist; build it first:\n"
            f"  docker build -f docker/Dockerfile.agent -t {IMAGE} ."
        )
    s = Stack()
    s.down()  # a leftover from an aborted run
    try:
        s.up()
        yield s
    finally:
        if os.getenv("CHAOS_KEEP") != "1":
            s.down()


@pytest.fixture
def healthy(stack):
    """Every long-running service up and healthy before the test, and a clean audit after it."""
    services = [
        "rabbitmq",
        "job-relay",
        "worker-interactive",
        "worker-batch",
        "worker-eval",
        "postgres",
    ]
    for service in services:
        if stack.state(service).get("State") != "running":
            stack.compose("start", service)
    stack.wait_healthy(*services)
    yield stack
    for service in services:
        if stack.state(service).get("State") != "running":
            stack.compose("start", service)
    stack.wait_healthy(*services)
