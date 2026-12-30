"""Running-request records and the budget against a real Redis (the disposable stack; see tests/integration/conftest.py).

The unit tests count with a dictionary and prove the logic. What only Redis can show: that the admission Lua script and
sorted-set commands behave as assumed, that a burst really arriving at once fills but never exceeds the budget, that a
record expires by itself, and that the pooled, timed client works against the real thing."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time

import pytest
from prometheus_client import REGISTRY
from tests.integration.conftest import IT_REDIS

import ai_engineer_lab.api.rate_limit as rate_limit
from ai_engineer_lab.api.rate_limit import TokenBudgetTracker
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.integration


def tracker(it_redis, **kwargs) -> TokenBudgetTracker:
    return TokenBudgetTracker(it_redis, **{"daily_limit": 10_000, "reserve_tokens": 4000, **kwargs})


def burst(admit, parties: int) -> list[bool]:
    """``parties`` requests that all arrive at the same instant."""
    results: list[bool] = []
    barrier = threading.Barrier(parties, timeout=30)

    def arrive(n: int) -> None:
        barrier.wait()
        results.append(admit(f"t{n}"))

    threads = [threading.Thread(target=arrive, args=(n,)) for n in range(parties)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(results) == parties
    return results


def test_a_burst_that_arrives_at_once_is_held_to_what_the_budget_can_carry(it_redis) -> None:
    t = tracker(it_redis)

    for _ in range(20):  # the interleaving differs every time
        it_redis.flushdb()
        admitted = sum(burst(lambda token: t.admit("alice", token).allowed, 48))

        assert admitted == 3, "the 10 000 budget has room for exactly three soft reservations"
        assert it_redis.zcard("inflight:user:alice") == admitted


def test_a_burst_of_one_person_is_held_to_the_cap_on_requests_running_at_once(it_redis) -> None:
    t = TokenBudgetTracker(it_redis, daily_limit=10**9, max_concurrent=2)

    for _ in range(10):
        it_redis.flushdb()
        assert sum(burst(lambda token: t.admit("alice", token).allowed, 40)) == 2


def test_a_burst_from_one_organization_is_held_to_its_cap_on_requests_running_at_once(
    it_redis,
) -> None:
    t = TokenBudgetTracker(it_redis, daily_limit=10**9)

    for _ in range(10):  # the interleaving differs every time
        it_redis.flushdb()
        admitted = sum(
            burst(lambda token: t.admit_tenant("org_a", token, max_concurrent=3).allowed, 40)
        )

        assert admitted == 3
        assert it_redis.zcard("inflight:tenant:org_a") == admitted, "a refused request left nothing"


def test_the_organization_quota_is_held_the_same_way(it_redis) -> None:
    t = tracker(it_redis, reserve_tokens=400)

    for _ in range(10):
        it_redis.flushdb()
        assert (
            sum(burst(lambda token: t.admit_tenant_tokens("org_a", 1000, token).allowed, 40)) == 3
        )


def test_release_makes_room_and_the_record_is_removed(it_redis) -> None:
    t = tracker(it_redis)
    assert [t.admit("alice", f"t{n}").allowed for n in range(4)] == [True, True, True, False]
    assert it_redis.zcard("inflight:user:alice") == 3

    t.release("alice", "t0")

    assert it_redis.zcard("inflight:user:alice") == 2
    assert t.admit("alice", "t9").allowed


def test_a_record_nobody_released_expires_by_itself(it_redis) -> None:
    t = tracker(it_redis, max_concurrent=1, inflight_ttl_seconds=1)
    assert t.admit("alice", "killed-mid-request").allowed
    assert not t.admit("alice", "t2").allowed

    time.sleep(1.3)

    assert t.admit("alice", "t3").allowed
    assert 0 < it_redis.ttl("inflight:user:alice") <= 2, (
        "the set itself goes too, not only its members"
    )


def test_the_pooled_client_with_timeouts_works_against_a_real_redis(it_redis, monkeypatch) -> None:
    monkeypatch.setattr(rate_limit, "_endpoints", {})
    monkeypatch.setattr(
        rate_limit,
        "get_settings",
        lambda: Settings(_env_file=None, redis_url="redis://nowhere:1/0", redis_state_url=IT_REDIS),
    )

    for _ in range(3):  # the second and third reuse the pool and do not ping again
        with rate_limit.redis_token_budget_tracker() as pooled:
            assert pooled.admit("alice", "t1").allowed
            pooled.record_usage("alice", 5)
            pooled.release("alice", "t1")

    assert it_redis.get(f"budget:alice:{time.strftime('%Y-%m-%d', time.gmtime())}") == "15"
    assert len(rate_limit._endpoints) == 1


# ── a long run keeps its place: renewing the lease ───────────────────────────


def test_a_renewal_extends_a_place_that_is_there_and_never_puts_one_back(it_redis) -> None:
    it_redis.flushdb()
    t = tracker(it_redis, inflight_ttl_seconds=100)
    assert t.admit("alice", "run").allowed
    first = it_redis.zscore("inflight:user:alice", "run")
    time.sleep(0.05)

    assert t.renew("alice", "run") == (1, 1)

    assert it_redis.zscore("inflight:user:alice", "run") > first
    assert 100 < it_redis.ttl("inflight:user:alice") <= 200, "the set itself is kept alive too"
    t.release("alice", "run")
    assert t.renew("alice", "run") == (0, 1)
    assert it_redis.zcard("inflight:user:alice") == 0, "ZADD XX: nothing was added back"


def test_a_process_killed_mid_run_stops_renewing_and_its_place_expires(it_redis) -> None:
    # A real crash, not an exception: SIGKILL leaves no ``finally``, no release and no cleanup of any kind. While the process is
    # alive its renewals keep the place past the first lease; once it is dead nothing does, and the place goes by itself.
    it_redis.flushdb()
    child_code = textwrap.dedent(
        f"""
        import time

        import redis

        from ai_engineer_lab.api.rate_limit import TokenBudgetTracker

        client = redis.Redis.from_url({IT_REDIS!r}, decode_responses=True)
        tracker = TokenBudgetTracker(
            client, daily_limit=10**9, max_concurrent=1, inflight_ttl_seconds=3
        )
        assert tracker.admit("alice", "run-1").allowed
        print("admitted", flush=True)
        while True:  # a run that is alive: it renews and never releases
            time.sleep(1)
            tracker.renew("alice", "run-1")
        """
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    child = subprocess.Popen(
        [sys.executable, "-c", child_code], stdout=subprocess.PIPE, text=True, env=env
    )
    try:
        assert child.stdout.readline().strip() == "admitted"
        t = TokenBudgetTracker(
            it_redis, daily_limit=10**9, max_concurrent=1, inflight_ttl_seconds=3
        )

        time.sleep(
            4.5
        )  # past the first 3 s lease: only the child's renewals can be keeping the place
        assert not t.admit("alice", "other").allowed, "alive and renewing: still counted"

        child.kill()
        child.wait(timeout=10)
        time.sleep(3.6)  # longer than the lease from its last renewal
        assert t.admit("alice", "after").allowed, "the place expired by itself"
    finally:
        child.kill()
        child.wait(timeout=10)


def test_a_place_renewed_after_its_time_but_not_yet_dropped_is_extended_and_counted_late(
    it_redis,
) -> None:
    # Against real Redis: the place's time has passed (1 s lease, 1.4 s later) but no admission has dropped it, and the set itself is
    # still there (its own expiry is twice the lease). ZSCORE sees it, ZADD XX CH moves it, and the renewal is counted as late.
    it_redis.flushdb()
    t = tracker(it_redis, inflight_ttl_seconds=1)
    assert t.admit("alice", "run").allowed
    time.sleep(1.4)
    stage = {"stage": "lease_late"}
    before = REGISTRY.get_sample_value("limiter_fail_open_total", stage) or 0.0

    assert t.renew("alice", "run") == (1, 1)

    assert (REGISTRY.get_sample_value("limiter_fail_open_total", stage) or 0.0) == before + 1
    assert it_redis.zcard("inflight:user:alice") == 1
    assert it_redis.zscore("inflight:user:alice", "run") > time.time(), (
        "and it is good for another lease"
    )
