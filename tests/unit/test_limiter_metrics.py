"""The limiter fails open when Redis cannot be used, and says so (limiter_fail_open_total, limiter_redis_seconds,
limiter_breaker_open): without these, a hung or unreachable Redis would leave budgets and quotas unenforced with only a log
line to show for it."""

from __future__ import annotations

from contextlib import contextmanager

import anyio
import pytest
import redis
from prometheus_client import REGISTRY
from tests.unit.test_dependencies_teardown import Resource, as_fastapi_runs_it
from tests.unit.test_limits_enforcement import ORG, enforcer, rules
from tests.unit.test_rate_limit import FakeClient, FakePool
from tests.unit.test_request_reservations import world  # noqa: F401  (the app behind the real middleware)

import ai_engineer_lab.api.dependencies as deps
import ai_engineer_lab.api.middleware as middleware
import ai_engineer_lab.api.rate_limit as rate_limit

pytestmark = pytest.mark.unit


def failed_open(stage: str) -> float:
    return REGISTRY.get_sample_value("limiter_fail_open_total", {"stage": stage}) or 0.0


def calls(outcome: str) -> float:
    return REGISTRY.get_sample_value("limiter_redis_seconds_count", {"outcome": outcome}) or 0.0


# ── every way the limiter lets a request go on unchecked is counted ──────────


def test_a_request_let_in_unchecked_because_redis_is_down_is_counted(world, monkeypatch) -> None:  # noqa: F811
    @contextmanager
    def down():
        raise ConnectionError("no redis")
        yield  # pragma: no cover

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", down)
    before = failed_open("admission")

    assert world["client"].post("/chat").status_code == 200

    assert failed_open("admission") == before + 1


def test_a_request_with_no_tracker_is_counted_because_its_tokens_will_not_be(monkeypatch) -> None:
    monkeypatch.setattr(
        deps, "redis_token_budget_tracker", lambda: Resource("redis", fail_on_enter=True)
    )
    before = failed_open("tracker")

    with as_fastapi_runs_it(deps.budget_tracker_dependency) as tracker:
        assert tracker is None

    assert failed_open("tracker") == before + 1


def test_a_failure_to_count_the_answers_tokens_is_counted() -> None:
    class Broken:
        def record_usage(self, user_id, tokens):
            raise ConnectionError("redis went away")

    before = failed_open("record")

    rate_limit.record_tokens(Broken(), "alice", 10, "req-1")  # never raises

    assert failed_open("record") == before + 1


def test_a_skipped_tokens_per_minute_check_is_counted() -> None:
    class Broken:
        def tenant_minute_tokens(self, tenant_id):
            raise ConnectionError("redis went away")

    before = failed_open("tpm")

    enforcer(rules(tpm=10)).check(ORG, None, Broken())

    assert failed_open("tpm") == before + 1


def test_a_running_request_that_could_not_be_released_is_counted(monkeypatch) -> None:
    @contextmanager
    def down():
        raise ConnectionError("no redis")
        yield  # pragma: no cover

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", down)
    before = failed_open("release")

    anyio.run(middleware._release, "alice", "org_a", "t1")  # never raises

    assert failed_open("release") == before + 1


def test_a_request_that_was_limited_properly_is_not_counted(world) -> None:  # noqa: F811
    before = {stage: failed_open(stage) for stage in ("admission", "tracker", "record", "tpm")}

    assert world["client"].post("/chat").status_code == 200

    assert {stage: failed_open(stage) for stage in before} == before


# ── how long the limiter's Redis calls take, and what became of them ─────────


def guarded(client: FakeClient) -> rate_limit._Guarded:
    return rate_limit._Guarded(client, rate_limit._Health(), 30)


def test_a_call_that_worked_is_timed_as_ok() -> None:
    before = calls("ok")

    guarded(FakeClient(FakePool())).get("k")

    assert calls("ok") == before + 1


def test_a_refusal_is_timed_as_refused_and_does_not_leave_redis_alone() -> None:
    client = FakeClient(FakePool())
    client.fail = redis.exceptions.ResponseError("OOM command not allowed")
    before = calls("refused")
    limiter_redis = guarded(client)

    with pytest.raises(redis.exceptions.ResponseError):
        limiter_redis.get("k")

    assert calls("refused") == before + 1


def test_a_call_that_got_no_answer_is_timed_as_unreachable() -> None:
    client = FakeClient(FakePool())
    client.fail = redis.exceptions.TimeoutError("hung")
    before = calls("unreachable")

    with pytest.raises(redis.exceptions.TimeoutError):
        guarded(client).get("k")

    assert calls("unreachable") == before + 1


# ── whether this process is leaving Redis alone ──────────────────────────────


def breaker() -> float:
    return REGISTRY.get_sample_value("limiter_breaker_open")


def test_the_breaker_gauge_follows_the_connection_health(monkeypatch) -> None:
    import ai_engineer_lab.clients.redis_state as redis_state

    now = [100.0]
    health = rate_limit._Health(lambda: now[0])
    monkeypatch.setattr(redis_state, "_endpoints", {("redis://x", 1.0): (object(), health)})
    assert breaker() == 0

    health.failed(5)
    assert breaker() == 1

    now[0] += 5.1  # the retry time passed
    assert breaker() == 0

    health.failed(5)
    health.answered()
    assert breaker() == 0


def test_the_breaker_gauge_is_zero_when_no_connection_has_been_made(monkeypatch) -> None:
    import ai_engineer_lab.clients.redis_state as redis_state

    monkeypatch.setattr(redis_state, "_endpoints", {})

    assert breaker() == 0
