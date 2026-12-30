"""A request that is let in counts as running until its response is over (W1), and the limiter's Redis calls stay off the
event loop (W2). Driven through the real ``RateLimitMiddleware`` on a tiny app, over the in-memory Redis."""

from __future__ import annotations

import itertools
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import anyio
import pytest
from prometheus_client import REGISTRY
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from tests.unit.redis_fakes import FakeRedis

import ai_engineer_lab.api.middleware as middleware
from ai_engineer_lab.api.rate_limit import TokenBudgetTracker
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit

USER_KEY = "inflight:user:alice"
TENANT_KEY = "inflight:tenant:org_a"


def denied(scope: str) -> float:
    return REGISTRY.get_sample_value("chat_quota_denied_total", {"scope": scope}) or 0.0


@pytest.fixture
def world(monkeypatch):
    redis = FakeRedis()
    state = {
        "tenant": "org_a",
        "user": "alice",
        "settings": Settings(_env_file=None),
        "gate": threading.Event(),
        "run_gate": threading.Event(),  # opens the work that outlives its response
        "run_over": threading.Event(),  # set when that work has ended and given its places back
        "lease_ttl": None,  # the lease that work is to renew (None: its places are held, not renewed)
        "lease_max": None,  # the longest it renews them in all (None: no cap)
        "seen": [],
        "tracker_args": {"daily_limit": 10_000},
        "tracker_threads": [],
    }

    @contextmanager
    def open_tracker():
        tracker = TokenBudgetTracker(redis, **state["tracker_args"])
        state["tracker_threads"].append(threading.get_ident())
        yield tracker

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", open_tracker)
    monkeypatch.setattr(middleware, "get_settings", lambda: state["settings"])

    async def quick(request: Request):
        state["seen"].append(redis.running(USER_KEY))
        state["loop_thread"] = threading.get_ident()
        return JSONResponse({"ok": True})

    async def held(request: Request):
        state["seen"].append(redis.running(USER_KEY))
        await anyio.to_thread.run_sync(state["gate"].wait, 10)
        return JSONResponse({"ok": True})

    async def broken(request: Request):
        raise RuntimeError("the route failed")

    async def stream(request: Request):
        async def body():
            yield b"one"
            state["seen"].append(redis.running(USER_KEY))  # still running between chunks
            yield b"two"

        return StreamingResponse(body())

    async def background(request: Request):
        # Like an agent run: the response is over at once, the work goes on, and it gives the places back when it ends.
        taken = middleware.hold_until_run_ends(
            request, ttl_seconds=state["lease_ttl"], max_seconds=state["lease_max"]
        )

        def work() -> None:
            state["run_gate"].wait(10)
            if taken is not None:
                taken.release_after_run()
            state["run_over"].set()

        threading.Thread(target=work, daemon=True).start()
        return JSONResponse({"started": True})

    class Identify:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})
                scope["state"]["tenant_id"] = state["tenant"]
                scope["state"]["user_id"] = state["user"]
            await self.app(scope, receive, send)

    app = Starlette(
        routes=[
            Route("/chat", quick, methods=["POST"]),
            Route("/chat/agent", held, methods=["POST"]),
            Route("/chat/agent/stream", stream, methods=["POST"]),
            Route("/prompt-lab/run", broken, methods=["POST"]),
            Route("/rag/query", background, methods=["POST"]),
        ]
    )
    app.add_middleware(middleware.RateLimitMiddleware)
    app.add_middleware(Identify)
    state.update(app=app, redis=redis, client=TestClient(app, raise_server_exceptions=False))
    return state


def in_a_thread(app, path: str, results: list, headers: dict | None = None) -> threading.Thread:
    def send():
        results.append(TestClient(app).post(path, headers=headers or {}))

    thread = threading.Thread(target=send)
    thread.start()
    return thread


def wait_until(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


# ── a request counts as running until its response is over ───────────────────


def test_a_request_is_running_while_it_is_handled_and_not_after(world) -> None:
    assert world["client"].post("/chat").status_code == 200

    assert world["seen"] == [1]
    assert world["redis"].running(USER_KEY) == 0


def test_a_streamed_response_counts_as_running_until_its_last_chunk(world) -> None:
    response = world["client"].post("/chat/agent/stream")

    assert response.status_code == 200 and response.content == b"onetwo"
    assert world["seen"] == [1]
    assert world["redis"].running(USER_KEY) == 0


def test_a_route_that_fails_releases_what_it_held(world) -> None:
    assert world["client"].post("/prompt-lab/run").status_code == 500

    assert world["redis"].running(USER_KEY) == 0


def test_the_organization_is_released_too(world) -> None:
    world["settings"] = Settings(_env_file=None, tenant_daily_token_quota=100_000)
    world["tracker_args"] = {"daily_limit": 10_000, "reserve_tokens": 100}

    world["client"].post("/chat")

    assert world["redis"].running("inflight:tenant:org_a") == 0


def test_a_body_that_is_closed_early_still_releases() -> None:
    # What happens when the client goes away in the middle of a stream.
    released = []

    async def body():
        yield b"one"
        yield b"two"

    async def run() -> None:
        async def release(*args) -> None:
            released.append(args)

        original = middleware._release
        middleware._release = release
        try:
            stream = middleware._release_at_the_end(body(), "alice", "org_a", "t1")
            assert await stream.__anext__() == b"one"
            await stream.aclose()
        finally:
            middleware._release = original

    anyio.run(run)

    assert released == [("alice", "org_a", "t1")]


# ── what the running requests do to the ones that arrive beside them ─────────


def test_a_second_request_while_one_runs_is_refused_when_only_one_is_allowed(world) -> None:
    world["tracker_args"] = {"daily_limit": 10_000, "max_concurrent": 1}
    results: list = []
    before = denied("user_concurrent")
    first = in_a_thread(world["app"], "/chat/agent", results)
    wait_until(lambda: world["redis"].running(USER_KEY) == 1)

    second = world["client"].post("/chat/agent")

    assert second.status_code == 429
    assert second.json()["detail"] == "too many requests running at once"
    assert second.headers["Retry-After"] == "5"
    assert denied("user_concurrent") == before + 1
    world["gate"].set()
    first.join(timeout=10)
    assert results[0].status_code == 200
    assert world["redis"].running(USER_KEY) == 0
    assert world["client"].post("/chat").status_code == 200, (
        "and once it is over, the next one is let in"
    )


def test_a_second_person_of_the_organization_is_refused_while_it_is_at_its_cap(world) -> None:
    world["settings"] = Settings(_env_file=None, tenant_max_concurrent_requests=1)
    results: list = []
    before = denied("organization_concurrent")
    first = in_a_thread(world["app"], "/chat/agent", results)  # alice's
    wait_until(lambda: world["redis"].running(TENANT_KEY) == 1)
    world["user"] = "bob"

    second = world["client"].post("/chat/agent")

    assert second.status_code == 429
    assert second.json()["detail"] == "organization has too many requests running at once"
    assert second.json()["max_concurrent_requests"] == 1
    assert second.headers["Retry-After"] == "5"
    assert denied("organization_concurrent") == before + 1
    assert world["redis"].running("inflight:user:bob") == 0, "bob is not left running either"
    world["gate"].set()
    first.join(timeout=10)
    assert results[0].status_code == 200
    assert world["redis"].running(TENANT_KEY) == 0
    assert world["client"].post("/chat").status_code == 200, (
        "and once alice's is over, the next one is let in"
    )


# ── work that outlives its response keeps the places until it ends ───────────
#
# An agent run goes on after the client has left (Stop, a closed tab). If the places were given back when the connection
# closed, the same person could start another beside it, and an organization pass its cap.


def test_a_run_that_outlives_its_response_keeps_the_places_until_it_ends(world) -> None:
    world["settings"] = Settings(_env_file=None, tenant_max_concurrent_requests=1)

    # the response is over; the work is not
    assert world["client"].post("/rag/query").status_code == 200

    assert world["redis"].running(USER_KEY) == 1
    assert world["redis"].running(TENANT_KEY) == 1
    world["user"] = "bob"
    assert world["client"].post("/chat").status_code == 429, "the organization is still at its cap"
    world["run_gate"].set()
    assert world["run_over"].wait(10)
    assert world["redis"].running(USER_KEY) == 0
    assert world["redis"].running(TENANT_KEY) == 0
    assert world["client"].post("/chat").status_code == 200, "and once the work is over, room again"


def test_the_same_person_is_refused_while_their_run_goes_on_after_its_response(world) -> None:
    world["tracker_args"] = {"daily_limit": 10_000, "max_concurrent": 1}
    before = denied("user_concurrent")
    assert world["client"].post("/rag/query").status_code == 200

    second = world["client"].post("/chat")

    assert second.status_code == 429
    assert denied("user_concurrent") == before + 1
    world["run_gate"].set()
    assert world["run_over"].wait(10)
    assert world["client"].post("/chat").status_code == 200


@pytest.fixture
def gave_back(monkeypatch):
    """What the reservation gave back to Redis, with Redis itself replaced."""
    calls: list[tuple] = []
    monkeypatch.setattr(middleware, "_release_sync", lambda *args: calls.append(args))
    return calls


def test_places_nobody_took_over_are_the_responses_to_give_back(gave_back) -> None:
    reservation = middleware.Reservation("alice", "org_a", "t1")

    assert reservation.response_over() is True
    assert reservation.response_over() is False, "only once"
    reservation.release_after_run()

    assert gave_back == [], "work that never took them over has nothing to give back"


def test_places_taken_over_are_given_back_by_the_work_once(gave_back) -> None:
    reservation = middleware.Reservation("alice", "org_a", "t1")

    assert reservation.defer() is True
    assert reservation.response_over() is False, "the response ending leaves them alone"
    reservation.release_after_run()
    reservation.release_after_run()

    assert gave_back == [("alice", "org_a", "t1")]


def test_places_already_given_back_cannot_be_taken_over(gave_back) -> None:
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.response_over()
    request = SimpleNamespace(state=SimpleNamespace(reservation=reservation))

    assert reservation.defer() is False
    assert middleware.hold_until_run_ends(request) is None


def test_the_reservation_goes_to_the_work_that_asks_for_it_once() -> None:
    reservation = middleware.Reservation("alice", "org_a", "t1")
    request = SimpleNamespace(state=SimpleNamespace(reservation=reservation))

    assert middleware.hold_until_run_ends(request) is reservation
    assert middleware.hold_until_run_ends(request) is None


def test_a_request_the_limiter_did_not_see_has_nothing_to_hold() -> None:
    assert middleware.hold_until_run_ends(SimpleNamespace(state=SimpleNamespace())) is None


def test_a_failure_to_give_back_is_counted_and_never_raises(monkeypatch) -> None:
    def down(*args):
        raise ConnectionError("no redis")

    monkeypatch.setattr(middleware, "_release_sync", down)
    stage = {"stage": "release"}
    before = REGISTRY.get_sample_value("limiter_fail_open_total", stage) or 0.0
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()

    reservation.release_after_run()  # it expires by itself instead

    assert (REGISTRY.get_sample_value("limiter_fail_open_total", stage) or 0.0) == before + 1


# ── keeping the places alive while the work runs ─────────────────────────────


@pytest.fixture
def renewals(monkeypatch):
    """What the renewal thread asked Redis for (with Redis replaced) and what each renewal is to get: ``answer`` returns
    ``(extended, asked)``, or an exception to raise."""
    state = SimpleNamespace(calls=[], answer=lambda: (2, 2))

    def renew(user_id, tenant_id, token):
        state.calls.append((user_id, tenant_id, token, time.monotonic()))
        result = state.answer()
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(middleware, "_renew_sync", renew)
    monkeypatch.setattr(middleware, "RENEW_RETRY_SECONDS", 0.01)
    return state


def fail_open_count(stage: str) -> float:
    return REGISTRY.get_sample_value("limiter_fail_open_total", {"stage": stage}) or 0.0


def taken_over(every: float) -> middleware.Reservation:
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()
    reservation.start_renewing(every)
    return reservation


def thread_ended(reservation: middleware.Reservation) -> bool:
    return reservation._renewer is not None and not reservation._renewer.is_alive()


def test_places_a_run_took_over_are_renewed_until_it_ends(renewals, gave_back) -> None:
    reservation = taken_over(0.01)

    wait_until(lambda: len(renewals.calls) >= 3)  # again and again while the work goes on
    assert renewals.calls[0][:3] == ("alice", "org_a", "t1")
    reservation.release_after_run()
    wait_until(lambda: thread_ended(reservation))  # and the thread ends with the work
    settled = len(renewals.calls)
    time.sleep(0.1)

    assert len(renewals.calls) == settled
    assert gave_back == [("alice", "org_a", "t1")]


def test_places_that_were_not_taken_over_are_not_renewed(renewals) -> None:
    reservation = middleware.Reservation(
        "alice", "org_a", "t1"
    )  # still the response's to give back

    reservation.start_renewing(0.01)
    time.sleep(0.1)

    assert reservation._renewer is None and renewals.calls == []


def test_places_already_given_back_are_not_renewed(renewals, gave_back) -> None:
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()
    reservation.release_after_run()

    reservation.start_renewing(0.01)
    time.sleep(0.1)

    assert reservation._renewer is None and renewals.calls == []


def test_renewing_starts_one_thread_however_often_it_is_asked(renewals, gave_back) -> None:
    reservation = taken_over(0.01)
    first = reservation._renewer

    reservation.start_renewing(0.01)

    assert reservation._renewer is first
    reservation.release_after_run()


def test_a_redis_that_does_not_answer_is_counted_and_tried_again_soon(renewals, gave_back) -> None:
    refusals = [ConnectionError("no redis"), ConnectionError("no redis")]
    renewals.answer = lambda: refusals.pop(0) if refusals else (2, 2)
    renewed_before, lost_before = fail_open_count("renew"), fail_open_count("lease_lost")

    reservation = taken_over(0.3)  # an interval much longer than the retry
    wait_until(lambda: len(renewals.calls) >= 4)
    reservation.release_after_run()

    stamps = [call[3] for call in renewals.calls]
    gaps = [later - earlier for earlier, later in itertools.pairwise(stamps)]
    assert fail_open_count("renew") == renewed_before + 2
    assert gaps[0] < 0.15 and gaps[1] < 0.15, "tried again soon after each failure"
    assert gaps[2] >= 0.2, "and back to the normal interval once Redis answered"
    assert fail_open_count("lease_lost") == lost_before, "a Redis that did not answer lost nothing"


def test_a_place_that_is_gone_is_counted_once_and_the_thread_ends(renewals, gave_back) -> None:
    renewals.answer = lambda: (0, 2)
    before = fail_open_count("lease_lost")

    reservation = taken_over(0.01)
    wait_until(lambda: thread_ended(reservation))

    assert len(renewals.calls) == 1, "nothing is put back, so there is nothing to keep trying"
    assert fail_open_count("lease_lost") == before + 1
    reservation.release_after_run()


def test_a_place_that_is_partly_gone_is_counted_once_and_the_rest_keeps_being_renewed(
    renewals, gave_back
) -> None:
    renewals.answer = lambda: (1, 2)
    before = fail_open_count("lease_lost")

    reservation = taken_over(0.01)
    wait_until(lambda: len(renewals.calls) >= 5)

    assert fail_open_count("lease_lost") == before + 1, "once, not on every renewal"
    assert not thread_ended(reservation)
    reservation.release_after_run()


def renewal_starts(monkeypatch) -> list[tuple]:
    """``start_renewing`` replaced by a record of the ``(every, max_seconds)`` it was asked for."""
    started: list[tuple] = []
    monkeypatch.setattr(
        middleware.Reservation,
        "start_renewing",
        lambda self, every, max_seconds=None: started.append((every, max_seconds)),
    )
    return started


def test_the_work_is_handed_the_lease_to_renew_at_a_third_of_its_length(monkeypatch) -> None:
    started = renewal_starts(monkeypatch)
    reservation = middleware.Reservation("alice", "org_a", "t1")
    request = SimpleNamespace(state=SimpleNamespace(reservation=reservation))

    assert middleware.hold_until_run_ends(request, ttl_seconds=300) is reservation

    assert started == [(100.0, None)]


def test_the_work_is_handed_the_maximum_lifetime_too(monkeypatch) -> None:
    started = renewal_starts(monkeypatch)
    reservation = middleware.Reservation("alice", "org_a", "t1")
    request = SimpleNamespace(state=SimpleNamespace(reservation=reservation))

    middleware.hold_until_run_ends(request, ttl_seconds=300, max_seconds=3600)

    assert started == [(100.0, 3600)]


def test_without_a_lease_the_places_are_held_but_not_renewed(monkeypatch) -> None:
    started = renewal_starts(monkeypatch)
    reservation = middleware.Reservation("alice", "org_a", "t1")
    request = SimpleNamespace(state=SimpleNamespace(reservation=reservation))

    assert middleware.hold_until_run_ends(request) is reservation

    assert started == []


# ── the safety cap: renewing does not go on for ever ─────────────────────────


def test_renewing_stops_at_the_maximum_lifetime_and_is_counted_once(renewals, gave_back) -> None:
    before = fail_open_count("lease_capped")
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()

    reservation.start_renewing(0.01, max_seconds=0.15)
    wait_until(lambda: thread_ended(reservation))

    assert len(renewals.calls) >= 3, "renewed for as long as it was allowed"
    assert fail_open_count("lease_capped") == before + 1
    settled = len(renewals.calls)
    time.sleep(0.1)
    assert len(renewals.calls) == settled, "and not after"
    assert gave_back == [], "the places were not released: the run may still be going"
    reservation.release_after_run()
    assert gave_back == [("alice", "org_a", "t1")], "and when it ends it still gives them back"


@pytest.mark.parametrize("no_cap", [None, 0])
def test_without_a_maximum_lifetime_renewing_goes_on_as_long_as_the_run(
    renewals, gave_back, no_cap
) -> None:
    before = fail_open_count("lease_capped")
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()

    reservation.start_renewing(0.01, max_seconds=no_cap)
    wait_until(lambda: len(renewals.calls) >= 15)

    assert not thread_ended(reservation)
    assert fail_open_count("lease_capped") == before
    reservation.release_after_run()


def test_a_run_that_ends_before_the_maximum_is_not_counted_as_capped(renewals, gave_back) -> None:
    before = fail_open_count("lease_capped")
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()
    reservation.start_renewing(0.01, max_seconds=60)
    wait_until(lambda: len(renewals.calls) >= 3)

    reservation.release_after_run()
    wait_until(lambda: thread_ended(reservation))

    assert fail_open_count("lease_capped") == before


def test_the_maximum_lifetime_defaults_to_an_hour_and_zero_turns_it_off() -> None:
    assert Settings(_env_file=None).inflight_max_seconds == 3600
    assert Settings(_env_file=None, inflight_max_seconds=0).inflight_max_seconds == 0


def test_a_negative_maximum_lifetime_is_refused() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, inflight_max_seconds=-1)


def test_the_renewal_interval_is_a_third_of_the_lease() -> None:
    assert middleware.renew_interval(300) == 100.0
    assert middleware.renew_interval(10) == pytest.approx(10 / 3)


LEASE_ONE_SECOND = {"daily_limit": 10_000, "max_concurrent": 1, "inflight_ttl_seconds": 1}


def test_a_run_longer_than_the_lease_keeps_its_place_because_it_is_renewed(world) -> None:
    # The whole chain, over the in-memory Redis: the route takes the places over, the thread renews them through the real
    # tracker, and a request arriving long after the first lease ran out still finds the run counted.
    world["tracker_args"] = LEASE_ONE_SECOND
    world["lease_ttl"] = 0.6  # renewed every 0.2 s
    assert (
        world["client"].post("/rag/query").status_code == 200
    )  # the response is over; the run goes on

    time.sleep(1.6)  # well past the 1 s lease: only the renewals can be keeping the place

    assert world["redis"].running(USER_KEY) == 1
    assert world["client"].post("/chat").status_code == 429, "the run is still counted"
    world["run_gate"].set()
    assert world["run_over"].wait(10)
    assert world["redis"].running(USER_KEY) == 0


def test_without_renewal_the_same_run_loses_its_place_when_the_lease_runs_out(world) -> None:
    # The control for the test above: the same timings, nothing renewing.
    world["tracker_args"] = LEASE_ONE_SECOND
    assert world["client"].post("/rag/query").status_code == 200

    time.sleep(1.3)

    assert world["client"].post("/chat").status_code == 200, "the lease ran out with the run going"
    world["run_gate"].set()
    assert world["run_over"].wait(10)


def test_a_run_past_the_maximum_lifetime_lets_its_place_lapse(world) -> None:
    # The same chain as the renewal test, with the safety cap: renewed at 0.2 s and 0.4 s, given up on at 0.6 s. The last
    # renewal's 1 s lease has run out long before the request below arrives, so the run is no longer counted.
    world["tracker_args"] = LEASE_ONE_SECOND
    world["lease_ttl"] = 0.6  # renewed every 0.2 s
    world["lease_max"] = 0.5  # but only for half a second in all
    assert world["client"].post("/rag/query").status_code == 200

    time.sleep(2.0)

    assert world["client"].post("/chat").status_code == 200, (
        "nothing was keeping the place any more"
    )
    world["run_gate"].set()
    assert world["run_over"].wait(10)


def end_of_body(reservation: middleware.Reservation | None) -> list[tuple]:
    """What the end of a response body gives back, for a request holding ``reservation``."""
    released: list[tuple] = []

    async def body():
        yield b"one"

    async def run() -> None:
        async def release(*args) -> None:
            released.append(args)

        original = middleware._release
        middleware._release = release
        try:
            async for _ in middleware._release_at_the_end(
                body(), "alice", "org_a", "t1", reservation
            ):
                pass
        finally:
            middleware._release = original

    anyio.run(run)
    return released


def test_a_body_that_ends_gives_back_places_nobody_took_over() -> None:
    assert end_of_body(middleware.Reservation("alice", "org_a", "t1")) == [("alice", "org_a", "t1")]


def test_a_body_that_ends_leaves_places_the_work_took_over() -> None:
    reservation = middleware.Reservation("alice", "org_a", "t1")
    reservation.defer()

    assert end_of_body(reservation) == []


def test_a_repeated_request_id_does_not_make_many_requests_look_like_one(world) -> None:
    world["tracker_args"] = {"daily_limit": 10_000, "max_concurrent": 1}
    headers = {"X-Request-Id": "the-same-id-every-time"}
    results: list = []
    first = in_a_thread(world["app"], "/chat/agent", results, headers)
    wait_until(lambda: world["redis"].running(USER_KEY) == 1)

    second = world["client"].post("/chat/agent", headers=headers)

    assert second.status_code == 429
    world["gate"].set()
    first.join(timeout=10)


def test_what_a_running_request_is_expected_to_cost_is_held_back_from_the_next(world) -> None:
    world["tracker_args"] = {"daily_limit": 4_000, "reserve_tokens": 4_000}
    results: list = []
    before = denied("user_reserved")
    first = in_a_thread(world["app"], "/chat/agent", results)
    wait_until(lambda: world["redis"].running(USER_KEY) == 1)

    second = world["client"].post("/chat/agent")

    assert second.status_code == 429
    assert second.json()["detail"] == "daily token budget is reserved by requests still running"
    assert second.headers["Retry-After"] == "5"
    assert denied("user_reserved") == before + 1
    world["gate"].set()
    first.join(timeout=10)


def test_a_refused_request_leaves_nothing_running(world) -> None:
    world["tracker_args"] = {"daily_limit": 10_000}
    world["redis"].incrby(f"budget:alice:{time.strftime('%Y-%m-%d', time.gmtime())}", 10_000)

    assert world["client"].post("/chat").status_code == 429

    assert world["redis"].running(USER_KEY) == 0


def test_an_organization_refusal_does_not_leave_the_user_running(world) -> None:
    world["settings"] = Settings(_env_file=None, tenant_requests_per_minute=1)
    assert world["client"].post("/chat").status_code == 200

    assert world["client"].post("/chat").status_code == 429

    assert world["redis"].running(USER_KEY) == 0


# ── the event loop (W2) ──────────────────────────────────────────────────────


def test_redis_is_called_off_the_event_loop(world) -> None:
    world["client"].post("/chat")

    assert world["tracker_threads"], "the limiter opened a tracker"
    assert world["loop_thread"] not in world["tracker_threads"]


def test_a_slow_redis_does_not_hold_up_the_loop(world, monkeypatch) -> None:
    # The first request waits inside Redis for a second; a request on a route that has no limit must not wait for it.
    gate = threading.Event()

    @contextmanager
    def slow_tracker():
        gate.wait(5)
        raise ConnectionError("redis hung and then gave up")
        yield  # pragma: no cover

    monkeypatch.setattr(middleware, "redis_token_budget_tracker", slow_tracker)

    async def other(request: Request):
        return JSONResponse({"free": True})

    app = Starlette(
        routes=[
            Route("/chat", lambda request: JSONResponse({"ok": True}), methods=["POST"]),
            Route("/livez", other, methods=["GET"]),
        ]
    )
    app.add_middleware(middleware.RateLimitMiddleware)
    results: list = []
    stuck = in_a_thread(app, "/chat", results)
    time.sleep(0.2)

    started = time.monotonic()
    other_response = TestClient(app).get("/livez")
    waited = time.monotonic() - started
    gate.set()
    stuck.join(timeout=10)

    assert other_response.status_code == 200 and waited < 2
    assert results[0].status_code == 200, "and the request that waited failed open"
