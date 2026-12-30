"""Drives the real FastAPI app as a chosen user against the disposable stack (see conftest.py).

Shared by the job API and the ingestion integration tests. Requests run in a worker thread so that the relay and
workers running on the test's event loop keep going while a request is in flight.
"""

from __future__ import annotations

import asyncio
import inspect
import os
from types import SimpleNamespace

import httpx
import pytest
from diagnostics import dump_threads

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.jobs.audit import audit

ADMIN = AuthenticatedUser(user_id="root", tenant_id="org_it", role="admin")
MEMBER = AuthenticatedUser(user_id="alice", tenant_id="org_it", role="member")
OTHER_ORG_ADMIN = AuthenticatedUser(user_id="eve", tenant_id="org_elsewhere", role="admin")


class Api:
    """Calls the real FastAPI app as a chosen user, from a worker thread so that the relay and workers
    running on this test's event loop keep going while a request is in flight."""

    def __init__(self, harness, **settings_overrides) -> None:
        from ai_engineer_lab.api.authz_deps import current_user
        from ai_engineer_lab.api.dependencies import (
            job_repository_dependency,
            settings_dependency,
            tenant_id_dependency,
        )
        from ai_engineer_lab.api.main import app

        self.app = app
        self.repository_dependency = job_repository_dependency
        self.current: AuthenticatedUser = ADMIN
        self.settings = harness.settings.model_copy(
            update={"jobs_enabled": True, **settings_overrides}
        )
        app.dependency_overrides[current_user] = lambda: self.current
        app.dependency_overrides[tenant_id_dependency] = lambda: self.current.tenant_id
        app.dependency_overrides[job_repository_dependency] = lambda: harness.repo
        app.dependency_overrides[settings_dependency] = lambda: self.settings

    def configure(self, **overrides) -> None:
        """Change the API's settings for the rest of the test (e.g. a threshold computed from the data)."""
        self.settings = self.settings.model_copy(update=overrides)

    async def call(self, who: AuthenticatedUser, method: str, path: str, **kwargs):
        from fastapi.testclient import TestClient

        def send():
            self.current = who
            return TestClient(self.app).request(method, path, **kwargs)

        return await asyncio.to_thread(send)

    def close(self) -> None:
        self.app.dependency_overrides.clear()


def api_scenario(test=None, **settings_overrides):
    if test is None:
        return lambda real: api_scenario(real, **settings_overrides)

    def wrapper(harness, monkeypatch, request):
        import ai_engineer_lab.api.middleware as middleware
        import ai_engineer_lab.authentication.middleware as auth_middleware

        off = lambda: SimpleNamespace(  # noqa: E731
            auth_enabled=False, environment="local", api_instance_name=None
        )
        monkeypatch.setattr(middleware, "get_settings", off)
        monkeypatch.setattr(auth_middleware, "get_settings", off)
        api = Api(harness, **settings_overrides)
        # any other fixture the test names (beyond harness and api) is looked up here
        extras = {
            name: request.getfixturevalue(name)
            for name in inspect.signature(test).parameters
            if name not in {"harness", "api"}
        }

        async def main():
            try:
                await test(harness, api, **extras)
            finally:
                await harness.stop()
                api.close()
            problems = audit(harness.repo.database, grace_seconds=0)
            assert problems == [], problems

        asyncio.run(main())

    wrapper.__name__ = test.__name__
    wrapper.__doc__ = test.__doc__
    return wrapper


async def wait_for_state(api: Api, job_id: str, state: str, who=ADMIN, timeout: float = 30.0):
    async def poll():
        response = await api.call(who, "GET", f"/jobs/{job_id}")
        return response.json() if response.json()["state"] == state else None

    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        found = await poll()
        if found:
            return found
        await asyncio.sleep(0.2)
    dump_threads(f"job {job_id[:8]} never reached {state}")
    last = (await api.call(who, "GET", f"/jobs/{job_id}")).json()
    raise AssertionError(
        f"job {job_id[:8]} never reached {state}: it is {last.get('state')} "
        f"(attempt {last.get('attempt')}), progress={last.get('progress')}, error={last.get('error')}"
    )


MLFLOW_URL = os.getenv("JOBS_IT_MLFLOW", "http://127.0.0.1:25000")


@pytest.fixture
def real_services(monkeypatch, jobs_database):
    """Point the application's own settings (used by the route and by the worker's handler) at the disposable
    PostgreSQL and MLflow. Skips when MLflow is not running."""
    try:
        httpx.get(f"{MLFLOW_URL}/health", timeout=3).raise_for_status()
    except Exception as exc:
        pytest.skip(
            f"disposable MLflow unreachable ({type(exc).__name__}); see tests/integration/conftest.py"
        )
    for key, value in {
        **jobs_database.env,
        "MLFLOW_TRACKING_URI": MLFLOW_URL,
        "AUTH_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
