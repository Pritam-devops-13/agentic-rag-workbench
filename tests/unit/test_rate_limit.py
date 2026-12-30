from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from prometheus_client import REGISTRY
from tests.unit.redis_fakes import FakeRedis

import ai_engineer_lab.api.rate_limit as rate_limit
from ai_engineer_lab.api.rate_limit import (
    BUSY_RETRY_SECONDS,
    RedisUnavailable,
    TokenBudgetTracker,
    log_usage_event,
)
from ai_engineer_lab.core.config import Settings


class TestTokenBudgetTracker:
    def test_under_budget_is_allowed(self) -> None:
        tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)

        decision = tracker.is_over_budget("alice")

        assert decision.allowed is True
        assert decision.tokens_used_today == 0
        assert decision.daily_limit == 1000
        assert decision.retry_after_seconds == 0

    def test_record_usage_increments(self) -> None:
        backend = FakeRedis()
        tracker = TokenBudgetTracker(backend, daily_limit=1000)

        tracker.record_usage("alice", 100)
        tracker.record_usage("alice", 50)

        assert tracker.usage_today("alice") == 150

    def test_over_budget_is_denied_with_retry_after(self) -> None:
        backend = FakeRedis()
        tracker = TokenBudgetTracker(backend, daily_limit=100)
        tracker.record_usage("alice", 150)

        decision = tracker.is_over_budget("alice")

        assert decision.allowed is False
        assert decision.tokens_used_today == 150
        assert decision.retry_after_seconds > 0

    def test_at_exact_limit_is_denied(self) -> None:
        backend = FakeRedis()
        tracker = TokenBudgetTracker(backend, daily_limit=100)
        tracker.record_usage("alice", 100)

        assert tracker.is_over_budget("alice").allowed is False

    def test_users_are_isolated(self) -> None:
        backend = FakeRedis()
        tracker = TokenBudgetTracker(backend, daily_limit=100)
        tracker.record_usage("alice", 100)

        assert tracker.is_over_budget("alice").allowed is False
        assert tracker.is_over_budget("bob").allowed is True

    def test_usage_today_for_unseen_user_is_zero(self) -> None:
        tracker = TokenBudgetTracker(FakeRedis(), daily_limit=100)

        assert tracker.usage_today("nobody") == 0


class TestLogUsageEvent:
    def test_never_raises_when_postgres_unreachable(self, monkeypatch) -> None:
        import psycopg

        def boom(conninfo):
            raise OSError("connection refused")

        monkeypatch.setattr(psycopg, "connect", boom)

        log_usage_event("alice", 42, "req-1")  # must not raise


# ── requests that are running (W1: check-then-act) ───────────────────────────


def tracker_with(redis: FakeRedis | None = None, **kwargs: Any) -> TokenBudgetTracker:
    return TokenBudgetTracker(redis or FakeRedis(), **{"daily_limit": 10_000, **kwargs})


class TestAdmit:
    def test_one_request_at_a_time_is_judged_as_it_always_was(self) -> None:
        tracker = tracker_with(reserve_tokens=4000, max_concurrent=2)
        tracker.record_usage("alice", 9_999)

        assert tracker.admit("alice", "t1").allowed, (
            "one token left: the request that crosses the line is let in"
        )
        tracker.release("alice", "t1")
        tracker.record_usage("alice", 1)
        refused = tracker.admit("alice", "t2")

        assert refused.allowed is False and refused.reason == "exhausted"
        assert (
            refused.retry_after_seconds > BUSY_RETRY_SECONDS
        )  # until midnight, not "in a few seconds"

    def test_a_burst_is_held_to_the_budget_that_is_left(self) -> None:
        # Each running request is assumed to cost 4000 of the 10 000: the fourth finds 12 000 spoken for.
        tracker = tracker_with(reserve_tokens=4000)

        decisions = [tracker.admit("alice", f"t{n}") for n in range(6)]

        assert [d.allowed for d in decisions] == [True, True, True, False, False, False]
        assert {d.reason for d in decisions[3:]} == {"reserved"}
        assert decisions[3].retry_after_seconds == BUSY_RETRY_SECONDS

    def test_the_burst_is_bounded_whatever_its_size(self) -> None:
        # The old check let all of them through, because none had been spent yet.
        tracker = tracker_with(reserve_tokens=4000)

        admitted = sum(tracker.admit("alice", f"t{n}").allowed for n in range(500))

        assert admitted == 3

    def test_a_request_that_finished_stops_counting(self) -> None:
        tracker = tracker_with(reserve_tokens=4000)
        for n in range(3):
            assert tracker.admit("alice", f"t{n}").allowed
        assert not tracker.admit("alice", "t3").allowed

        tracker.release("alice", "t0")

        assert tracker.admit("alice", "t4").allowed

    def test_a_refused_request_leaves_nothing_running(self) -> None:
        redis = FakeRedis()
        tracker = tracker_with(redis, reserve_tokens=4000)
        for n in range(3):
            tracker.admit("alice", f"t{n}")

        tracker.admit("alice", "refused")

        assert redis.running("inflight:user:alice") == 3

    def test_a_person_who_has_used_the_day_up_costs_one_atomic_call(self) -> None:
        redis = FakeRedis()
        tracker = tracker_with(redis, reserve_tokens=4000)
        tracker.record_usage("alice", 10_000)
        redis.calls.clear()

        tracker.admit("alice", "t1")

        assert redis.calls == ["eval"] and not redis.sets

    def test_one_person_cannot_have_more_requests_running_than_allowed(self) -> None:
        tracker = tracker_with(max_concurrent=2)

        decisions = [tracker.admit("alice", f"t{n}") for n in range(4)]

        assert [d.allowed for d in decisions] == [True, True, False, False]
        assert decisions[2].reason == "concurrent"
        assert tracker.admit("bob", "b1").allowed, "another person has their own"

    def test_other_users_running_requests_do_not_count_against_this_one(self) -> None:
        tracker = tracker_with(reserve_tokens=4000)
        for n in range(3):
            tracker.admit("bob", f"b{n}")

        assert tracker.admit("alice", "a1").allowed

    def test_with_no_reservation_and_no_cap_it_is_the_plain_check(self) -> None:
        tracker = tracker_with()

        assert all(tracker.admit("alice", f"t{n}").allowed for n in range(50))

    def test_a_request_nobody_released_is_forgotten_after_its_time(self, monkeypatch) -> None:
        now = [1_000.0]
        monkeypatch.setattr(rate_limit.time, "time", lambda: now[0])
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        assert tracker.admit("alice", "killed-mid-request").allowed
        assert not tracker.admit("alice", "t2").allowed

        now[0] += 301  # the process that held it died; it was never released

        assert tracker.admit("alice", "t3").allowed

    def test_one_token_counts_once_which_is_why_the_server_makes_it(self) -> None:
        # A caller who could choose the token (the request id header can be chosen) would be counted as one request.
        tracker = tracker_with(max_concurrent=1)

        assert tracker.admit("alice", "same").allowed
        assert tracker.admit("alice", "same").allowed
        assert not tracker.admit("alice", "other").allowed

    def test_the_running_set_expires_by_itself(self) -> None:
        redis = FakeRedis()
        tracker_with(redis, max_concurrent=1, inflight_ttl_seconds=300).admit("alice", "t1")

        assert redis.ttls["inflight:user:alice"] == 600

    def test_the_organizations_quota_is_held_the_same_way(self) -> None:
        tracker = tracker_with(reserve_tokens=400)

        decisions = [tracker.admit_tenant_tokens("org_a", 1000, f"t{n}") for n in range(5)]

        assert [d.allowed for d in decisions] == [True, True, True, False, False]
        assert (
            decisions[3].reason == "reserved"
            and decisions[3].retry_after_seconds == BUSY_RETRY_SECONDS
        )
        tracker.release("alice", "t0", "org_a")
        assert tracker.admit_tenant_tokens("org_a", 1000, "t9").allowed

    def test_an_organization_that_spent_its_quota_is_refused_until_midnight(self) -> None:
        tracker = tracker_with(reserve_tokens=400)
        tracker.record_tenant_usage("org_a", 1000)

        refused = tracker.admit_tenant_tokens("org_a", 1000, "t1")

        assert refused.allowed is False and refused.reason == "exhausted"
        assert refused.retry_after_seconds > BUSY_RETRY_SECONDS

    def test_competing_admissions_fill_every_slot_without_exceeding_the_budget(self) -> None:
        parties = 8
        redis = FakeRedis()
        tracker = tracker_with(redis, reserve_tokens=4000)
        results: list[bool] = []
        start = threading.Barrier(parties, timeout=10)

        def arrive(n: int) -> None:
            start.wait()
            results.append(tracker.admit("alice", f"t{n}").allowed)

        threads = [threading.Thread(target=arrive, args=(n,)) for n in range(parties)]
        [t.start() for t in threads]
        [t.join(timeout=15) for t in threads]

        assert len(results) == parties
        assert sum(results) == 3
        assert redis.running("inflight:user:alice") == 3

    def test_two_requests_competing_for_one_place_admit_exactly_one(self) -> None:
        redis = FakeRedis()
        tracker = tracker_with(redis, max_concurrent=2)
        assert tracker.admit("alice", "already-running").allowed
        results: list[bool] = []
        start = threading.Barrier(2, timeout=10)

        def arrive(token: str) -> None:
            start.wait()
            results.append(tracker.admit("alice", token).allowed)

        threads = [threading.Thread(target=arrive, args=(token,)) for token in ("b", "c")]
        [thread.start() for thread in threads]
        [thread.join(timeout=15) for thread in threads]

        assert sorted(results) == [False, True]
        assert redis.running("inflight:user:alice") == 2

    def test_admissions_on_many_threads_never_exceed_what_is_left(self) -> None:
        redis = FakeRedis()
        tracker = tracker_with(redis, reserve_tokens=4000)
        results: list[bool] = []
        start = threading.Barrier(32, timeout=10)

        def arrive(n: int) -> None:
            start.wait()
            results.append(tracker.admit("alice", f"t{n}").allowed)

        threads = [threading.Thread(target=arrive, args=(n,)) for n in range(32)]
        [t.start() for t in threads]
        [t.join(timeout=15) for t in threads]

        assert len(results) == 32 and sum(results) == 3
        assert redis.running("inflight:user:alice") == sum(results)


# ── a long run keeps its place: renewing the lease ───────────────────────────
#
# A place is good for ``inflight_ttl_seconds`` from when it was written, so a request that is still running after that long
# (an agent run can be) is renewed. Renewal extends a place that is there; it never puts one back.


def late_renewals() -> float:
    return REGISTRY.get_sample_value("limiter_fail_open_total", {"stage": "lease_late"}) or 0.0


def frozen_clock(monkeypatch, start: float = 1_000.0) -> list[float]:
    now = [start]
    monkeypatch.setattr(rate_limit.time, "time", lambda: now[0])
    return now


class TestRenew:
    def test_a_renewed_place_outlives_the_time_it_was_first_given(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        assert tracker.admit("alice", "run").allowed  # good until 1300
        now[0] = 1_200.0

        assert tracker.renew("alice", "run") == (1, 1)  # good until 1500

        now[0] = 1_400.0  # past the first time
        assert not tracker.admit("alice", "other").allowed, "the run is still counted"

    def test_a_renewed_place_still_lapses_once_it_is_not_renewed_again(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        now[0] = 1_200.0
        tracker.renew("alice", "run")

        now[0] = 1_501.0

        assert tracker.admit("alice", "later").allowed

    def test_the_organizations_place_is_renewed_with_the_persons(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        redis = FakeRedis()
        tracker = tracker_with(redis, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        tracker.admit_tenant("org_a", "run", max_concurrent=1)
        now[0] = 1_200.0

        assert tracker.renew("alice", "run", "org_a") == (2, 2)

        assert redis.sets["inflight:user:alice"]["run"] == 1_500.0
        assert redis.sets["inflight:tenant:org_a"]["run"] == 1_500.0

    def test_only_the_named_request_is_renewed(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        redis = FakeRedis()
        tracker = tracker_with(redis, inflight_ttl_seconds=300)
        tracker.admit("alice", "run-a")
        tracker.admit("alice", "run-b")
        now[0] = 1_200.0

        tracker.renew("alice", "run-a")

        assert redis.sets["inflight:user:alice"] == {"run-a": 1_500.0, "run-b": 1_300.0}

    def test_a_place_that_was_given_back_is_not_put_back(self) -> None:
        redis = FakeRedis()
        tracker = tracker_with(redis)
        tracker.admit("alice", "run")
        tracker.release("alice", "run")

        assert tracker.renew("alice", "run") == (0, 1)

        assert redis.running("inflight:user:alice") == 0

    def test_a_place_that_expired_and_was_dropped_is_not_put_back(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        redis = FakeRedis()
        tracker = tracker_with(redis, max_concurrent=1, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")  # good until 1300
        now[0] = 1_400.0
        assert tracker.admit("alice", "other").allowed, (
            "its time had passed: this admission dropped it"
        )

        assert tracker.renew("alice", "run") == (0, 1)

        assert set(redis.sets["inflight:user:alice"]) == {"other"}, (
            "put back, it would be a running request that no admission checked against the cap"
        )

    def test_a_place_past_its_time_that_nobody_dropped_yet_is_extended(self, monkeypatch) -> None:
        # Nobody acted on its absence and the request is still running: extending it is the accurate thing to do.
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")  # good until 1300
        now[0] = 1_350.0

        assert tracker.renew("alice", "run") == (1, 1)

        now[0] = 1_360.0
        assert not tracker.admit("alice", "other").allowed

    def test_a_place_renewed_after_its_time_is_counted_as_late(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")  # good until 1300
        now[0] = 1_350.0
        before = late_renewals()

        tracker.renew("alice", "run")

        assert late_renewals() == before + 1

    def test_each_place_that_was_late_is_counted(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        tracker.admit_tenant("org_a", "run", max_concurrent=1)
        now[0] = 1_350.0
        before = late_renewals()

        assert tracker.renew("alice", "run", "org_a") == (2, 2)

        assert late_renewals() == before + 2, "the person's place and the organization's"

    def test_a_renewal_on_time_is_not_late(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(inflight_ttl_seconds=300)
        tracker.admit("alice", "run")  # good until 1300
        before = late_renewals()
        # each renewal comes before the time the last one gave
        for at in (1_100.0, 1_200.0, 1_300.0):
            now[0] = at
            assert tracker.renew("alice", "run") == (1, 1)

        assert late_renewals() == before

    def test_a_renewal_exactly_at_its_time_is_late(self, monkeypatch) -> None:
        # An admission at that instant would already drop it (it removes what has a score up to now), so it counts as past.
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(inflight_ttl_seconds=300)
        tracker.admit("alice", "run")  # good until 1300
        now[0] = 1_300.0
        before = late_renewals()

        tracker.renew("alice", "run")

        assert late_renewals() == before + 1

    def test_a_place_that_is_gone_is_lost_not_late(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        now[0] = 1_400.0
        tracker.admit("alice", "other")  # drops it: its time had passed
        before = late_renewals()

        assert tracker.renew("alice", "run") == (0, 1)

        assert late_renewals() == before

    def test_a_place_dropped_between_the_read_and_the_write_is_not_put_back(
        self, monkeypatch
    ) -> None:
        class DroppedMeanwhile(FakeRedis):
            def zadd(self, key, mapping, xx=False, ch=False):
                self.sets.get(key, {}).clear()  # another request's admission drops it right now
                return super().zadd(key, mapping, xx=xx, ch=ch)

        now = frozen_clock(monkeypatch)
        redis = DroppedMeanwhile()
        tracker = tracker_with(redis, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        now[0] = 1_350.0  # late, so that a wrongly counted renewal would show
        before = late_renewals()

        assert tracker.renew("alice", "run") == (0, 1)

        assert redis.running("inflight:user:alice") == 0, "XX: nothing was added back"
        assert late_renewals() == before, "and a place that was lost is not also called late"

    def test_a_renewal_in_the_same_instant_as_the_last_is_not_taken_for_a_lost_place(
        self, monkeypatch
    ) -> None:
        # The score does not move (1000 + 300 again), which a ZADD ... CH reports as 0 changed: the place must still count as there.
        frozen_clock(monkeypatch)
        tracker = tracker_with(inflight_ttl_seconds=300)
        tracker.admit("alice", "run")

        assert tracker.renew("alice", "run") == (1, 1)

    def test_renewing_keeps_the_set_itself_alive(self) -> None:
        redis = FakeRedis()
        tracker = tracker_with(redis, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        redis.ttls["inflight:user:alice"] = 1  # about to go

        tracker.renew("alice", "run")

        assert redis.ttls["inflight:user:alice"] == 600

    def test_a_renewal_is_one_read_one_write_and_one_expiry_per_place(self, monkeypatch) -> None:
        now = frozen_clock(monkeypatch)
        redis = FakeRedis()
        tracker = tracker_with(redis, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        now[0] = 1_100.0
        redis.calls.clear()

        tracker.renew("alice", "run")

        assert redis.calls == ["zscore", "zadd", "expire"], (
            "the read only tells late from on time: Redis itself checks, in the write, that the place is there"
        )

    def test_a_process_that_dies_mid_run_loses_its_place_within_the_lease(
        self, monkeypatch
    ) -> None:
        # What a crash looks like from here: the renewals simply stop. There is no release and no exception to handle.
        now = frozen_clock(monkeypatch)
        tracker = tracker_with(max_concurrent=1, inflight_ttl_seconds=300)
        tracker.admit("alice", "run")
        for at in (1_100.0, 1_200.0):  # renewed twice while it was alive: good until 1500
            now[0] = at
            assert tracker.renew("alice", "run") == (1, 1)

        now[0] = 1_499.0
        assert not tracker.admit("alice", "other").allowed, "within the lease: still counted"
        now[0] = 1_501.0
        assert tracker.admit("alice", "other").allowed, "the lease ran out: the place is free"


# ── the connection (W2: no timeouts, a connection per request) ───────────────


class FakePool:
    created: ClassVar[list[tuple[str, dict[str, Any]]]] = []

    @classmethod
    def from_url(cls, url: str, **kwargs: Any) -> FakePool:
        cls.created.append((url, kwargs))
        return cls()


class FakeClient:
    def __init__(self, connection_pool: FakePool) -> None:
        self.pool = connection_pool
        self.pings = 0
        self.fail: Exception | None = None

    def ping(self) -> bool:
        self.pings += 1
        if self.fail:
            raise self.fail
        return True

    def get(self, key: str) -> Any:
        if self.fail:
            raise self.fail
        return None


@pytest.fixture
def connections(monkeypatch):
    import redis

    import ai_engineer_lab.clients.redis_state as redis_state

    FakePool.created = []
    monkeypatch.setattr(redis, "ConnectionPool", FakePool)
    monkeypatch.setattr(redis, "Redis", FakeClient)
    monkeypatch.setattr(redis_state, "_endpoints", {})
    monkeypatch.setattr(rate_limit, "_endpoints", redis_state._endpoints)
    settings = {"value": Settings(_env_file=None, redis_url="redis://cache:6379/0")}
    monkeypatch.setattr(rate_limit, "get_settings", lambda: settings["value"])
    return SimpleNamespace(settings=settings)


def test_every_call_has_a_timeout_and_a_bounded_pool(connections) -> None:
    with rate_limit.redis_token_budget_tracker():
        pass

    ((url, kwargs),) = FakePool.created
    assert url == "redis://cache:6379/0"
    assert kwargs["socket_timeout"] == 1.0 and kwargs["socket_connect_timeout"] == 1.0
    assert kwargs["max_connections"] == 64 and kwargs["decode_responses"] is True


def test_requests_share_one_pool_instead_of_connecting_each_time(connections) -> None:
    for _ in range(5):
        with rate_limit.redis_token_budget_tracker():
            pass

    assert len(FakePool.created) == 1


def test_the_connection_is_not_pinged_again_while_it_is_known_to_work(connections) -> None:
    with rate_limit.redis_token_budget_tracker() as first:
        first.usage_today("alice")
    client, _ = rate_limit._endpoint("redis://cache:6379/0", 1.0)
    pings = client.pings

    for _ in range(5):
        with rate_limit.redis_token_budget_tracker():
            pass

    assert client.pings == pings


def test_the_budget_goes_to_the_state_redis_when_there_is_one(connections) -> None:
    connections.settings["value"] = Settings(
        _env_file=None, redis_url="redis://cache:6379/0", redis_state_url="redis://state:6379/0"
    )

    with rate_limit.redis_token_budget_tracker():
        pass

    assert [url for url, _ in FakePool.created] == ["redis://state:6379/0"]


def test_the_limits_come_from_settings(connections) -> None:
    connections.settings["value"] = Settings(
        _env_file=None,
        daily_token_budget=777,
        budget_reserve_tokens=11,
        user_max_concurrent_requests=5,
        inflight_ttl_seconds=42,
    )

    with rate_limit.redis_token_budget_tracker() as tracker:
        assert (tracker._daily_limit, tracker._reserve_tokens) == (777, 11)
        assert (tracker._max_concurrent, tracker._inflight_ttl) == (5, 42)


def test_a_redis_that_fails_is_left_alone_for_the_retry_time(connections) -> None:
    connections.settings["value"] = Settings(_env_file=None, redis_retry_seconds=60)
    with rate_limit.redis_token_budget_tracker():
        pass
    client, _ = rate_limit._endpoint("redis://localhost:6379/0", 1.0)
    client.fail = TimeoutError("hung")
    # let the ping happen again: the last answer is "long ago"
    rate_limit._endpoints[("redis://localhost:6379/0", 1.0)][1]._answered_at = float("-inf")

    with pytest.raises(TimeoutError), rate_limit.redis_token_budget_tracker():
        pass
    pings = client.pings
    with pytest.raises(RedisUnavailable), rate_limit.redis_token_budget_tracker():
        pass

    assert client.pings == pings, "the second request did not ask the hung Redis anything"


def test_health_forgets_a_failure_once_the_retry_time_has_passed() -> None:
    now = [100.0]
    health = rate_limit._Health(lambda: now[0])
    health.failed(5)

    with pytest.raises(RedisUnavailable):
        health.check()
    now[0] += 5.1
    health.check()  # no longer raises


def test_an_answer_ends_the_wait_early() -> None:
    now = [100.0]
    health = rate_limit._Health(lambda: now[0])
    health.failed(60)

    health.answered()

    health.check()
    assert health.answered_within(2.0)
    now[0] += 3
    assert not health.answered_within(2.0)


def test_a_failing_call_is_reported_and_still_raised() -> None:
    health = rate_limit._Health()
    client = FakeClient(FakePool())
    client.fail = TimeoutError("hung")
    guarded = rate_limit._Guarded(client, health, 30)

    with pytest.raises(TimeoutError):
        guarded.get("k")

    with pytest.raises(RedisUnavailable):
        health.check()


def test_a_redis_that_accepts_and_never_answers_costs_one_timeout_and_then_is_left_alone(
    monkeypatch,
) -> None:
    # The real client against a real socket that never replies: what a hung Redis looks like. Without a timeout this
    # waits for as long as the operating system lets it.
    import socket
    import time

    import redis

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    import ai_engineer_lab.clients.redis_state as redis_state

    port = server.getsockname()[1]
    monkeypatch.setattr(redis_state, "_endpoints", {})
    monkeypatch.setattr(rate_limit, "_endpoints", redis_state._endpoints)
    monkeypatch.setattr(
        rate_limit,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            redis_url=f"redis://127.0.0.1:{port}/0",
            redis_timeout_seconds=0.3,
            redis_retry_seconds=30,
        ),
    )
    try:
        started = time.monotonic()
        with pytest.raises(redis.exceptions.TimeoutError), rate_limit.redis_token_budget_tracker():
            pass
        first = time.monotonic() - started

        started = time.monotonic()
        with pytest.raises(RedisUnavailable), rate_limit.redis_token_budget_tracker():
            pass
        second = time.monotonic() - started
    finally:
        server.close()

    assert 0.25 <= first < 2.0, "one timeout, not a hang and not a string of retries"
    assert second < 0.1, "and the next request does not ask again"


def test_a_redis_that_answers_with_a_refusal_is_not_treated_as_down() -> None:
    # A full noeviction Redis refuses writes with OOM. It is up, reads still work, and cutting it off would also stop the
    # budget being read.
    import redis

    health = rate_limit._Health()
    client = FakeClient(FakePool())
    client.fail = redis.exceptions.ResponseError(
        "OOM command not allowed when used memory > 'maxmemory'"
    )
    guarded = rate_limit._Guarded(client, health, 30)

    with pytest.raises(redis.exceptions.ResponseError):
        guarded.get("k")

    health.check()  # does not raise: the next request still asks


@pytest.mark.parametrize("failure", ["connection", "timeout", "os"])
def test_a_connection_that_fails_in_any_way_leaves_redis_alone(failure) -> None:
    import redis

    health = rate_limit._Health()
    client = FakeClient(FakePool())
    client.fail = {
        "connection": redis.exceptions.ConnectionError("refused"),
        "timeout": redis.exceptions.TimeoutError("hung"),
        "os": OSError("network unreachable"),
    }[failure]
    guarded = rate_limit._Guarded(client, health, 30)

    with pytest.raises(type(client.fail)):
        guarded.get("k")

    with pytest.raises(RedisUnavailable):
        health.check()


# ── renewing goes through the guarded client ─────────────────────────────────


class RecordingClient(FakeClient):
    """A client that records the options ZADD was given."""

    def zadd(self, key, mapping, **options):
        self.seen = (key, mapping, options)
        return 1

    def zscore(self, key, member):
        return 5.0

    def eval(self, script, numkeys, *keys_and_args):
        self.eval_seen = (script, numkeys, keys_and_args)
        return [1, 0, 0, 0]


def test_the_guarded_client_passes_zadd_options_and_zscore_through() -> None:
    client = RecordingClient(FakePool())
    guarded = rate_limit._Guarded(client, rate_limit._Health(), 30)

    guarded.zadd("k", {"t": 1.0}, xx=True, ch=True)

    assert client.seen == ("k", {"t": 1.0}, {"xx": True, "ch": True})
    assert guarded.zscore("k", "t") == 5.0


def test_the_guarded_client_executes_admission_as_one_redis_call() -> None:
    client = RecordingClient(FakePool())
    guarded = rate_limit._Guarded(client, rate_limit._Health(), 30)

    result = guarded.eval("return {1, 0, 0, 0}", 2, "inflight", "usage", "token")

    assert result == [1, 0, 0, 0]
    assert client.eval_seen == (
        "return {1, 0, 0, 0}",
        2,
        ("inflight", "usage", "token"),
    )
