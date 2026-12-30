"""Per-organization quotas: a daily token quota and a requests-per-minute limit, on top of each user's own budget.

The tracker is exercised against a dictionary standing in for Redis; the middleware through a tiny app that sets the
organization the way the authentication middleware does."""

from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest
from prometheus_client import REGISTRY
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from tests.unit.redis_fakes import FakeRedis

import ai_engineer_lab.api.middleware as middleware
from ai_engineer_lab.api.guardrail_metrics import QUOTA_DENIED
from ai_engineer_lab.api.rate_limit import BUSY_RETRY_SECONDS, TokenBudgetTracker, record_tokens
from ai_engineer_lab.core.config import Settings, TenantQuota

pytestmark = pytest.mark.unit


def denied(scope: str) -> float:
    return REGISTRY.get_sample_value("chat_quota_denied_total", {"scope": scope}) or 0.0


# ── the settings ─────────────────────────────────────────────────────────────


def test_every_organization_gets_the_default_unless_it_has_its_own() -> None:
    settings = Settings(
        _env_file=None,
        tenant_daily_token_quota=1000,
        tenant_requests_per_minute=10,
        tenant_quotas={
            "org_big": TenantQuota(daily_tokens=50_000),
            "org_free": TenantQuota(daily_tokens=0, requests_per_minute=0),
        },
    )

    assert settings.quota_for("org_small") == (1000, 10)
    assert settings.quota_for("org_big") == (50_000, 10), "a field it leaves out keeps the default"
    assert settings.quota_for("org_free") == (0, 0), "0 is explicitly unlimited"
    assert settings.quota_for(None) == (1000, 10)


def test_there_is_no_limit_unless_one_is_configured() -> None:
    assert Settings(_env_file=None).quota_for("org_any") == (0, 0)


def test_quotas_can_be_given_as_json_in_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("TENANT_QUOTAS", '{"org_a":{"daily_tokens":7,"requests_per_minute":3}}')

    assert Settings(_env_file=None).quota_for("org_a") == (7, 3)


def test_the_cap_on_requests_running_at_once_is_off_unless_one_is_configured() -> None:
    assert Settings(_env_file=None).max_concurrent_for("org_any") == 0
    assert Settings(_env_file=None).max_concurrent_for(None) == 0


def test_every_organization_gets_the_default_cap_unless_it_has_its_own() -> None:
    settings = Settings(
        _env_file=None,
        tenant_max_concurrent_requests=4,
        tenant_quotas={
            "org_big": TenantQuota(max_concurrent=12),
            "org_free": TenantQuota(max_concurrent=0),
            "org_tokens_only": TenantQuota(daily_tokens=500),
        },
    )

    assert settings.max_concurrent_for("org_small") == 4
    assert settings.max_concurrent_for("org_big") == 12
    assert settings.max_concurrent_for("org_free") == 0, "0 is explicitly unlimited"
    assert settings.max_concurrent_for("org_tokens_only") == 4, (
        "a field it leaves out keeps the default"
    )
    assert settings.max_concurrent_for(None) == 4


def test_the_cap_does_not_change_what_quota_for_returns() -> None:
    settings = Settings(
        _env_file=None, tenant_max_concurrent_requests=4, tenant_daily_token_quota=9
    )

    assert settings.quota_for("org_a") == (9, 0)


def test_the_cap_can_be_given_in_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("TENANT_MAX_CONCURRENT_REQUESTS", "5")
    monkeypatch.setenv("TENANT_QUOTAS", '{"org_a":{"max_concurrent":2}}')

    settings = Settings(_env_file=None)

    assert settings.max_concurrent_for("org_a") == 2
    assert settings.max_concurrent_for("org_b") == 5


# ── the tracker ──────────────────────────────────────────────────────────────


def tracker() -> tuple[TokenBudgetTracker, FakeRedis]:
    redis = FakeRedis()
    return TokenBudgetTracker(redis, daily_limit=100_000), redis


def test_an_organizations_people_spend_one_shared_quota() -> None:
    t, _ = tracker()
    record_tokens(t, "alice", 600, "r1", "org_a")
    record_tokens(t, "bob", 500, "r2", "org_a")
    record_tokens(t, "carol", 900, "r3", "org_b")

    assert t.tenant_usage_today("org_a") == 1100 and t.tenant_usage_today("org_b") == 900
    assert t.usage_today("alice") == 600, "each person's own budget is still counted"
    assert not t.check_tenant_tokens("org_a", 1000).allowed
    assert t.check_tenant_tokens("org_a", 1100).allowed is False, "at the limit is used up"
    assert t.check_tenant_tokens("org_b", 1000).allowed, "another organization is unaffected"


def test_an_organization_over_quota_is_told_when_it_resets() -> None:
    t, _ = tracker()
    record_tokens(t, "alice", 50, "r1", "org_a")

    decision = t.check_tenant_tokens("org_a", 50)

    assert not decision.allowed and decision.used == 50 and decision.limit == 50
    assert 0 < decision.retry_after_seconds <= 86_400


def test_without_an_organization_nothing_is_counted_for_one() -> None:
    t, redis = tracker()

    record_tokens(t, "alice", 10, "r1")

    assert not any(key.startswith("quota:tenant:") for key in redis.data)


# ── the cap on requests running at once ──────────────────────────────────────


def test_an_organizations_people_share_one_cap_on_requests_running_at_once() -> None:
    t, _ = tracker()

    decisions = [t.admit_tenant("org_a", f"t{n}", max_concurrent=3) for n in range(5)]

    assert [d.allowed for d in decisions] == [True, True, True, False, False]
    refused = decisions[3]
    assert refused.reason == "concurrent"
    assert (refused.used, refused.limit) == (3, 3), "three running, of the three allowed"
    assert refused.retry_after_seconds == BUSY_RETRY_SECONDS, (
        "it clears in seconds, not at midnight"
    )


def test_another_organization_has_its_own_cap() -> None:
    t, _ = tracker()
    for n in range(2):
        assert t.admit_tenant("org_a", f"a{n}", max_concurrent=2).allowed
    assert not t.admit_tenant("org_a", "a2", max_concurrent=2).allowed

    assert t.admit_tenant("org_b", "b0", max_concurrent=2).allowed


def test_a_request_that_ends_makes_room_for_the_next() -> None:
    t, _ = tracker()
    for n in range(2):
        t.admit_tenant("org_a", f"t{n}", max_concurrent=2)
    assert not t.admit_tenant("org_a", "t2", max_concurrent=2).allowed

    t.release("alice", "t0", "org_a")

    assert t.admit_tenant("org_a", "t3", max_concurrent=2).allowed


def test_a_refused_request_leaves_nothing_running_for_the_organization() -> None:
    t, redis = tracker()
    for n in range(2):
        t.admit_tenant("org_a", f"t{n}", max_concurrent=2)

    for n in range(10):
        assert not t.admit_tenant("org_a", f"refused{n}", max_concurrent=2).allowed

    assert redis.running("inflight:tenant:org_a") == 2


def test_the_cap_needs_no_token_quota() -> None:
    t, _ = tracker()

    decision = t.admit_tenant("org_a", "t1", max_concurrent=1)

    assert decision.allowed and decision.used == 0


def test_a_concurrency_only_cap_ignores_the_trackers_token_reservation_size() -> None:
    redis = FakeRedis()
    t = TokenBudgetTracker(redis, daily_limit=100_000, reserve_tokens=4000)

    decisions = [t.admit_tenant("org_a", f"t{n}", max_concurrent=2) for n in range(3)]

    assert [decision.allowed for decision in decisions] == [True, True, False]
    assert decisions[-1].reason == "concurrent"


def test_an_organization_that_spent_its_quota_is_refused_without_taking_a_place() -> None:
    t, redis = tracker()
    t.record_tenant_usage("org_a", 1000)

    refused = t.admit_tenant("org_a", "t1", token_limit=1000, max_concurrent=5)

    assert refused.allowed is False and refused.reason == "exhausted"
    assert refused.retry_after_seconds > BUSY_RETRY_SECONDS
    assert redis.running("inflight:tenant:org_a") == 0


def test_the_cap_and_the_token_reservation_hold_together() -> None:
    # Room under the cap (2 of 3 running) but the quota left is spoken for: two running at 400 tokens each are the 800.
    redis = FakeRedis()
    t = TokenBudgetTracker(redis, daily_limit=100_000, reserve_tokens=400)
    allowed = [
        t.admit_tenant("org_a", f"t{n}", token_limit=800, max_concurrent=3) for n in range(3)
    ]

    assert [d.allowed for d in allowed] == [True, True, False]
    assert allowed[2].reason == "reserved"
    assert redis.running("inflight:tenant:org_a") == 2


def test_with_no_quota_and_no_cap_nothing_is_recorded() -> None:
    t, redis = tracker()

    assert t.admit_tenant("org_a", "t1").allowed

    assert redis.calls == []


def test_admissions_arriving_together_fill_the_cap_without_exceeding_it() -> None:
    parties = 8
    redis = FakeRedis()
    t = TokenBudgetTracker(redis, daily_limit=100_000)
    results: list[bool] = []
    start = threading.Barrier(parties, timeout=10)

    def arrive(n: int) -> None:
        start.wait()
        results.append(t.admit_tenant("org_a", f"t{n}", max_concurrent=3).allowed)

    threads = [threading.Thread(target=arrive, args=(n,)) for n in range(parties)]
    [thread.start() for thread in threads]
    [thread.join(timeout=15) for thread in threads]

    assert len(results) == parties
    assert sum(results) == 3
    assert redis.running("inflight:tenant:org_a") == 3


def test_many_threads_never_hold_more_places_than_the_cap() -> None:
    redis = FakeRedis()
    t = TokenBudgetTracker(redis, daily_limit=100_000)
    results: list[bool] = []
    start = threading.Barrier(32, timeout=10)

    def arrive(n: int) -> None:
        start.wait()
        results.append(t.admit_tenant("org_a", f"t{n}", max_concurrent=3).allowed)

    threads = [threading.Thread(target=arrive, args=(n,)) for n in range(32)]
    [thread.start() for thread in threads]
    [thread.join(timeout=15) for thread in threads]

    assert len(results) == 32 and sum(results) == 3
    assert redis.running("inflight:tenant:org_a") == sum(results)


def test_the_rate_window_admits_the_limit_and_refuses_the_rest_until_the_minute_ends() -> None:
    t, _ = tracker()

    decisions = [t.hit_tenant_rate("org_a", 3) for _ in range(5)]

    assert [d.allowed for d in decisions] == [True, True, True, False, False]
    assert 1 <= decisions[-1].retry_after_seconds <= 60
    assert t.hit_tenant_rate("org_b", 3).allowed, "another organization has its own window"


def test_keys_expire_by_themselves() -> None:
    t, redis = tracker()
    t.hit_tenant_rate("org_a", 3)
    t.record_tenant_usage("org_a", 5)

    # the request-rate window, the daily token count and this minute's token window (tokens per minute)
    assert all(ttl >= 120 for ttl in redis.ttls.values()) and len(redis.ttls) == 3


def test_tokens_are_counted_per_minute_for_the_tokens_per_minute_limit(monkeypatch) -> None:
    from datetime import UTC, datetime

    import ai_engineer_lab.api.rate_limit as rate_limit

    class Clock(datetime):
        now_value = datetime(2026, 11, 5, 10, 0, 40, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.now_value

    monkeypatch.setattr(rate_limit, "datetime", Clock)
    t, _ = tracker()
    t.record_tenant_usage("org_a", 300)
    t.record_tenant_usage("org_a", 200)
    t.record_tenant_usage("org_b", 999)  # another organization's minute is its own

    assert t.tenant_minute_tokens("org_a") == (
        500,
        20,
    )  # 500 tokens, and 20 seconds until the window ends

    Clock.now_value = datetime(2026, 11, 5, 10, 1, 5, tzinfo=UTC)  # the next minute starts empty
    assert t.tenant_minute_tokens("org_a") == (0, 55)


# ── the middleware ───────────────────────────────────────────────────────────


@pytest.fixture
def world(monkeypatch):
    """A /chat route behind the real rate-limit middleware, a shared fake Redis, and a settable organization."""
    redis = FakeRedis()
    shared = TokenBudgetTracker(redis, daily_limit=1000)
    state = {"tenant": "org_a", "user": "alice", "settings": Settings(_env_file=None), "calls": 0}

    @contextmanager
    def open_tracker():
        yield shared

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", open_tracker)
    monkeypatch.setattr(middleware, "get_settings", lambda: state["settings"])

    async def chat(request: Request):
        state["calls"] += 1
        return JSONResponse({"ok": True})

    class Identify:  # what AuthenticationMiddleware does: who is asking, and for which organization
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})
                scope["state"]["tenant_id"] = state["tenant"]
                scope["state"]["user_id"] = state["user"]
            await self.app(scope, receive, send)

    app = Starlette(routes=[Route("/chat", chat, methods=["POST"])])
    app.add_middleware(middleware.RateLimitMiddleware)
    app.add_middleware(Identify)
    state.update(client=TestClient(app), redis=redis, tracker=shared)
    return state


def configure(world, **settings) -> None:
    world["settings"] = Settings(_env_file=None, **settings)


def test_no_quota_configured_means_no_organization_check_at_all(world, monkeypatch) -> None:
    for name in ("check_tenant_tokens", "admit_tenant_tokens", "admit_tenant"):
        monkeypatch.setattr(
            TokenBudgetTracker, name, lambda *a: pytest.fail("no organization quota is set")
        )
    monkeypatch.setattr(
        TokenBudgetTracker,
        "hit_tenant_rate",
        lambda *a: pytest.fail("no organization limit is set"),
    )

    assert world["client"].post("/chat").status_code == 200


def test_an_organization_that_spent_its_token_quota_is_refused_with_a_429_that_says_so(
    world,
) -> None:
    configure(world, tenant_daily_token_quota=1000)
    world["tracker"].record_tenant_usage("org_a", 1000)
    before = denied("organization_tokens")

    response = world["client"].post("/chat")

    assert response.status_code == 429 and world["calls"] == 0
    body = response.json()
    assert (
        body["scope"] == "organization"
        and body["detail"] == "organization daily token quota exceeded"
    )
    assert body["daily_limit"] == 1000 and body["tokens_used_today"] == 1000
    assert int(response.headers["Retry-After"]) > 0
    assert denied("organization_tokens") == before + 1


def test_one_organization_running_out_does_not_stop_another(world) -> None:
    configure(world, tenant_daily_token_quota=1000)
    world["tracker"].record_tenant_usage("org_a", 5000)
    world["tenant"] = "org_b"

    assert world["client"].post("/chat").status_code == 200


def test_a_per_organization_override_beats_the_default(world) -> None:
    configure(
        world,
        tenant_daily_token_quota=1000,
        tenant_quotas={"org_a": TenantQuota(daily_tokens=10_000)},
    )
    world["tracker"].record_tenant_usage("org_a", 5000)

    assert world["client"].post("/chat").status_code == 200


def occupy(world, places: int, tenant: str = "org_a") -> None:
    """``places`` requests of ``tenant`` that are running right now (another process's, as far as this one can tell)."""
    for n in range(places):
        admitted = world["tracker"].admit_tenant(
            tenant, f"running-{tenant}-{n}", max_concurrent=places
        )
        assert admitted.allowed


def test_an_organization_at_its_cap_is_refused_with_a_429_that_says_so(world) -> None:
    configure(world, tenant_max_concurrent_requests=2)
    occupy(world, 2)
    before = denied("organization_concurrent")

    response = world["client"].post("/chat")

    assert response.status_code == 429 and world["calls"] == 0
    body = response.json()
    assert body["scope"] == "organization"
    assert body["detail"] == "organization has too many requests running at once"
    assert body["max_concurrent_requests"] == 2
    assert response.headers["Retry-After"] == "5", "it clears in seconds"
    assert denied("organization_concurrent") == before + 1


def test_a_refusal_by_the_cap_leaves_neither_the_person_nor_the_organization_running(world) -> None:
    configure(world, tenant_max_concurrent_requests=2)
    occupy(world, 2)

    assert world["client"].post("/chat").status_code == 429

    assert world["redis"].running("inflight:user:alice") == 0
    assert world["redis"].running("inflight:tenant:org_a") == 2, "only the two that are running"


def test_a_request_under_the_cap_is_let_in_and_is_not_running_once_it_is_over(world) -> None:
    configure(world, tenant_max_concurrent_requests=2)
    occupy(world, 1)

    assert world["client"].post("/chat").status_code == 200 and world["calls"] == 1

    assert world["redis"].running("inflight:tenant:org_a") == 1, "its own place was given back"


def test_one_organization_at_its_cap_does_not_stop_another(world) -> None:
    configure(world, tenant_max_concurrent_requests=2)
    occupy(world, 2)
    world["tenant"] = "org_b"

    assert world["client"].post("/chat").status_code == 200


def test_a_per_organization_cap_beats_the_default(world) -> None:
    configure(
        world,
        tenant_max_concurrent_requests=1,
        tenant_quotas={"org_a": TenantQuota(max_concurrent=3)},
    )
    occupy(world, 2)

    assert world["client"].post("/chat").status_code == 200


def test_a_cap_of_zero_for_one_organization_lifts_the_default(world) -> None:
    configure(
        world,
        tenant_max_concurrent_requests=1,
        tenant_quotas={"org_a": TenantQuota(max_concurrent=0)},
    )
    occupy(world, 3)  # three running: past the default of one

    assert [world["client"].post("/chat").status_code for _ in range(3)] == [200, 200, 200]


def test_the_cap_and_the_request_rate_are_both_applied(world) -> None:
    configure(world, tenant_max_concurrent_requests=5, tenant_requests_per_minute=2)

    codes = [world["client"].post("/chat").status_code for _ in range(3)]

    assert codes == [200, 200, 429]
    assert world["redis"].running("inflight:tenant:org_a") == 0, (
        "the rate refusal gave its place back"
    )


def test_the_request_rate_limit_lets_the_limit_through_and_then_refuses(world) -> None:
    configure(world, tenant_requests_per_minute=3)
    before = denied("organization_rate")

    codes = [world["client"].post("/chat").status_code for _ in range(5)]

    assert codes == [200, 200, 200, 429, 429] and world["calls"] == 3
    refused = world["client"].post("/chat")
    assert refused.json()["detail"] == "organization request rate exceeded"
    assert (
        refused.json()["requests_per_minute"] == 3
        and 1 <= int(refused.headers["Retry-After"]) <= 60
    )
    assert denied("organization_rate") == before + 3


def test_a_users_own_budget_is_checked_first_and_does_not_burn_the_organizations_rate(
    world,
) -> None:
    configure(world, tenant_requests_per_minute=2)
    world["tracker"].record_usage("alice", 5000)  # over her own 1000-token budget
    before = denied("user")

    assert world["client"].post("/chat").status_code == 429
    assert world["client"].post("/chat").status_code == 429
    world["user"] = "bob"
    assert [world["client"].post("/chat").status_code for _ in range(2)] == [200, 200], (
        "bob still has the organization's whole window: alice's refusals did not use it"
    )
    assert denied("user") == before + 2


def test_a_request_without_an_organization_is_only_held_to_the_users_budget(world) -> None:
    configure(world, tenant_daily_token_quota=1, tenant_requests_per_minute=1)
    world["tenant"] = None

    assert [world["client"].post("/chat").status_code for _ in range(3)] == [200, 200, 200]


def test_when_redis_is_down_the_request_goes_through(world, monkeypatch) -> None:
    configure(world, tenant_daily_token_quota=1)

    @contextmanager
    def broken():
        raise ConnectionError("no redis")
        yield  # pragma: no cover

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", broken)

    assert world["client"].post("/chat").status_code == 200


def test_the_denial_counter_is_a_real_series() -> None:
    assert QUOTA_DENIED.labels("user") is not None
