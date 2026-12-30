"""Per-organization quotas against a real Redis (the disposable stack; see tests/integration/conftest.py).

The unit tests count with a dictionary. What only Redis can show: that the counters really are shared and atomic
under concurrent requests, that the keys expire by themselves, and that the real middleware refuses with a 429."""

from __future__ import annotations

import threading
from contextlib import contextmanager

import ai_engineer_lab.api.middleware as middleware
import pytest
from ai_engineer_lab.api.rate_limit import TokenBudgetTracker, record_tokens
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.integration


@pytest.fixture
def tracker(it_redis) -> TokenBudgetTracker:
    return TokenBudgetTracker(it_redis, daily_limit=1000)


def test_the_organizations_people_share_one_counter_that_expires_by_itself(
    tracker, it_redis
) -> None:
    record_tokens(tracker, "alice", 600, "r1", "org_a")
    record_tokens(tracker, "bob", 500, "r2", "org_a")

    assert tracker.tenant_usage_today("org_a") == 1100
    assert tracker.usage_today("alice") == 600 and tracker.usage_today("bob") == 500
    keys = it_redis.keys("quota:tenant:org_a:*")
    assert len(keys) == 1 and 0 < it_redis.ttl(keys[0]) <= 172_800
    assert not tracker.check_tenant_tokens("org_a", 1000).allowed
    assert tracker.check_tenant_tokens("org_b", 1000).allowed


def test_the_request_rate_admits_exactly_the_limit_however_many_ask_at_once(
    tracker, it_redis
) -> None:
    limit, askers = 20, 60
    allowed: list[bool] = []
    barrier = threading.Barrier(askers)

    def ask() -> None:
        barrier.wait()
        allowed.append(tracker.hit_tenant_rate("org_a", limit).allowed)

    threads = [threading.Thread(target=ask) for _ in range(askers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert sum(allowed) == limit and len(allowed) == askers, (
        "INCRBY is atomic: no request slips past the limit"
    )
    window = it_redis.keys("quota:tenant:org_a:rpm:*")
    assert len(window) == 1 and 0 < it_redis.ttl(window[0]) <= 120


def test_concurrent_spending_loses_no_tokens(tracker) -> None:
    threads = [
        threading.Thread(
            target=lambda: [record_tokens(tracker, "alice", 7, "r", "org_a") for _ in range(25)]
        )
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert tracker.tenant_usage_today("org_a") == 8 * 25 * 7 == tracker.usage_today("alice")


@pytest.fixture
def app_with_limits(monkeypatch, it_redis):
    """/chat behind the real middleware and the real Redis; the organization comes from a settable shim."""
    state = {"tenant": "org_a", "user": "alice", "settings": Settings(_env_file=None), "calls": 0}

    @contextmanager
    def open_tracker():
        yield TokenBudgetTracker(it_redis, daily_limit=1000)

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", open_tracker)
    monkeypatch.setattr(middleware, "get_settings", lambda: state["settings"])

    async def chat(request):
        state["calls"] += 1
        return JSONResponse({"ok": True})

    class Identify:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})
                scope["state"].update(tenant_id=state["tenant"], user_id=state["user"])
            await self.app(scope, receive, send)

    app = Starlette(routes=[Route("/chat", chat, methods=["POST"])])
    app.add_middleware(middleware.RateLimitMiddleware)
    app.add_middleware(Identify)
    state["client"] = TestClient(app)
    return state


def test_the_middleware_refuses_an_organization_that_spent_its_quota_with_a_real_429(
    app_with_limits, tracker
) -> None:
    app_with_limits["settings"] = Settings(_env_file=None, tenant_daily_token_quota=1000)
    record_tokens(tracker, "bob", 1000, "r1", "org_a")

    refused = app_with_limits["client"].post("/chat")
    app_with_limits["tenant"] = "org_b"
    served = app_with_limits["client"].post("/chat")

    assert refused.status_code == 429 and refused.json()["scope"] == "organization"
    assert int(refused.headers["Retry-After"]) > 0
    assert served.status_code == 200 and app_with_limits["calls"] == 1


def test_the_middleware_enforces_the_request_rate_against_real_redis(app_with_limits) -> None:
    app_with_limits["settings"] = Settings(_env_file=None, tenant_requests_per_minute=4)

    codes = [app_with_limits["client"].post("/chat").status_code for _ in range(7)]

    assert codes == [200, 200, 200, 200, 429, 429, 429]
