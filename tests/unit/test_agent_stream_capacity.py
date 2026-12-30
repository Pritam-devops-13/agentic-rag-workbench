"""POST /chat/agent/stream must not cost the process worker threads while it only waits (W7).

The route used to be a plain generator: every wait for the next step parked one of the worker threads that all ``def``
routes share, beside the thread the run itself uses. Now the generator is ``async`` and a stream holds one thread, the
run's, and a process runs at most ``AGENT_STREAM_MAX_CONCURRENCY`` of them.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from types import SimpleNamespace

import anyio
import pytest
from tests.unit.test_chat_agent_version import api  # noqa: F401  (the fixture of the sibling tests)

from ai_engineer_lab.api import middleware
from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit


def a_run(limit: int = 8, state: SimpleNamespace | None = None) -> SimpleNamespace:
    """What the stream route reads of an ``_AgentRun``. ``state`` is the request's own: the middleware puts a reservation
    there for a request it let in, and none for one it did not limit."""
    return SimpleNamespace(
        settings=Settings(_env_file=None, agent_stream_max_concurrency=limit),
        request=SimpleNamespace(state=state if state is not None else SimpleNamespace()),
        request_id="req-1",
    )


@pytest.fixture
def runs(monkeypatch):
    """``_agent_execute`` replaced by a run that waits on a gate, and a record of who is inside it."""
    state = SimpleNamespace(
        gate=threading.Event(), inside=0, ran=0, lock=threading.Lock(), fail=None
    )

    def execute(run, listener=None):
        with state.lock:
            state.inside += 1
        try:
            listener("agent", {"agent": "billing"})
            state.gate.wait(10)
            if state.fail:
                raise state.fail
            with state.lock:
                state.ran += 1
            return SimpleNamespace(model_dump=lambda mode: {"final_answer": "done"})
        finally:
            with state.lock:
                state.inside -= 1

    monkeypatch.setattr(routes_module, "_agent_execute", execute)
    monkeypatch.setattr(routes_module, "_agent_streams", 0)
    yield state
    state.gate.set()


async def first_event(stream):
    return await asyncio.wait_for(stream.__anext__(), 5)


def test_the_route_is_an_async_generator() -> None:
    assert inspect.isasyncgenfunction(routes_module.chat_agent_stream)


def test_many_streams_waiting_hold_one_worker_thread_each_not_two(runs) -> None:
    async def scenario() -> int:
        streams = [routes_module.chat_agent_stream(a_run()) for _ in range(5)]
        for stream in streams:
            await first_event(stream)  # each run is inside its (blocked) agent now
        limiter = anyio.to_thread.current_default_thread_limiter()
        borrowed = limiter.borrowed_tokens
        runs.gate.set()
        for stream in streams:
            async for _ in stream:
                pass
        return borrowed

    assert anyio.run(scenario) == 5


def test_the_waiting_does_not_block_the_event_loop(runs) -> None:
    async def scenario() -> bool:
        stream = routes_module.chat_agent_stream(a_run())
        await first_event(stream)
        ticks = 0

        async def pulse():
            nonlocal ticks
            for _ in range(20):
                await asyncio.sleep(0.01)
                ticks += 1

        waiting = asyncio.ensure_future(stream.__anext__())  # parked, as a stream is between steps
        await pulse()
        runs.gate.set()
        await waiting
        return ticks == 20

    assert anyio.run(scenario)


def test_the_steps_come_in_order_and_the_reply_comes_last(runs) -> None:
    async def scenario() -> list[str]:
        runs.gate.set()
        return [event.event async for event in routes_module.chat_agent_stream(a_run())]

    assert anyio.run(scenario) == ["agent", "done"]


# ── how many may stream at once ──────────────────────────────────────────────


def test_a_stream_that_would_be_one_too_many_is_an_error_event_not_a_waiting_thread(runs) -> None:
    async def scenario():
        held = routes_module.chat_agent_stream(a_run(limit=1))
        await first_event(held)
        refused = [event async for event in routes_module.chat_agent_stream(a_run(limit=1))]
        runs.gate.set()
        async for _ in held:
            pass
        return refused

    [event] = anyio.run(scenario)
    assert event.event == "error" and event.data["status"] == 503
    assert event.data["message"] == routes_module.AGENT_STREAMS_BUSY
    assert runs.ran == 1, "and the one that was running finished"


def test_the_place_is_given_back_when_the_run_ends(runs) -> None:
    async def scenario() -> None:
        runs.gate.set()
        async for _ in routes_module.chat_agent_stream(a_run(limit=1)):
            pass
        again = [event.event async for event in routes_module.chat_agent_stream(a_run(limit=1))]
        assert again == ["agent", "done"]

    anyio.run(scenario)
    assert routes_module._agent_streams == 0


def test_the_place_is_given_back_when_the_run_fails(runs) -> None:
    runs.fail = RuntimeError("the model fell over")

    async def scenario() -> list[str]:
        runs.gate.set()
        return [event.event async for event in routes_module.chat_agent_stream(a_run(limit=1))]

    assert anyio.run(scenario) == ["agent", "error"]
    assert routes_module._agent_streams == 0


def test_a_client_that_leaves_does_not_stop_the_run_and_its_place_is_freed(runs) -> None:
    async def scenario() -> None:
        stream = routes_module.chat_agent_stream(a_run(limit=1))
        await first_event(stream)
        await stream.aclose()  # the browser went away mid-run
        assert routes_module._agent_streams == 1, "the run is still going: its place is still taken"
        runs.gate.set()
        deadline = time.monotonic() + 5
        while routes_module._agent_streams and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

    anyio.run(scenario)

    assert routes_module._agent_streams == 0
    assert runs.ran == 1, (
        "the run finished and recorded what it spent although nobody was listening"
    )


def test_a_process_at_its_limit_refuses_with_an_ordinary_503(api, runs, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(
        routes_module, "_agent_streams", Settings(_env_file=None).agent_stream_max_concurrency
    )

    refused = api.as_role("member").post(
        "/chat/agent/stream", json={"question": "hi", "agent": "billing"}
    )

    assert refused.status_code == 503
    assert refused.headers["Retry-After"] == "5"
    assert refused.json()["detail"] == routes_module.AGENT_STREAMS_BUSY
    assert runs.ran == 0


# ── the person's and the organization's places (api/middleware.py) ───────────
#
# The stream slot above is given back when the run ends, not when the client leaves. The places the limiter holds for the
# request (what the per-person and per-organization caps count) follow the same rule: otherwise Stop, or a closed tab, would
# free them while the run is still going and let the same person start another beside it.


@pytest.fixture
def reserved(monkeypatch):
    """A request that the middleware let in (it left a reservation on the request) and a record of what was given back."""
    given_back: list[tuple] = []
    monkeypatch.setattr(
        middleware,
        "_release_sync",
        lambda user, tenant, token: given_back.append((user, tenant, token)),
    )
    state = SimpleNamespace(reservation=middleware.Reservation("alice", "org_a", "t1"))
    return state, given_back


def wait_until(condition, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return bool(condition())


def test_the_places_are_given_back_when_the_run_ends(runs, reserved) -> None:
    state, given_back = reserved

    async def scenario() -> None:
        runs.gate.set()
        async for _ in routes_module.chat_agent_stream(a_run(state=state)):
            pass

    anyio.run(scenario)

    assert wait_until(lambda: given_back == [("alice", "org_a", "t1")])


def test_the_places_are_given_back_when_the_run_fails(runs, reserved) -> None:
    state, given_back = reserved
    runs.fail = RuntimeError("the model fell over")

    async def scenario() -> None:
        runs.gate.set()
        async for _ in routes_module.chat_agent_stream(a_run(state=state)):
            pass

    anyio.run(scenario)

    assert wait_until(lambda: given_back == [("alice", "org_a", "t1")])


def test_a_client_that_leaves_does_not_free_the_places_the_run_still_holds(runs, reserved) -> None:
    state, given_back = reserved

    async def scenario() -> None:
        stream = routes_module.chat_agent_stream(a_run(limit=1, state=state))
        await first_event(stream)
        await stream.aclose()  # the browser went away mid-run
        assert given_back == [], "the run is still going: its places are still taken"
        assert state.reservation.response_over() is False, (
            "so the response ending leaves them alone"
        )
        runs.gate.set()
        deadline = time.monotonic() + 5
        while not given_back and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

    anyio.run(scenario)

    assert given_back == [("alice", "org_a", "t1")], "given back once, by the run, when it ended"
    assert runs.ran == 1


def test_a_stream_the_process_refuses_does_not_take_the_places_over(runs, reserved) -> None:
    # Refused at once (no room in this process): nothing runs, so the response ending gives the places back as always.
    state, given_back = reserved

    async def scenario():
        held = routes_module.chat_agent_stream(a_run(limit=1))
        await first_event(held)
        refused = [
            event async for event in routes_module.chat_agent_stream(a_run(limit=1, state=state))
        ]
        runs.gate.set()
        async for _ in held:
            pass
        return refused

    [event] = anyio.run(scenario)

    assert event.event == "error" and event.data["status"] == 503
    assert state.reservation.response_over() is True, "still the response's to give back"
    assert given_back == []


def test_a_request_that_was_not_limited_streams_as_before(runs) -> None:
    # No reservation on the request (the limiter was off or failed open): nothing to take over, nothing to give back.
    async def scenario() -> list[str]:
        runs.gate.set()
        return [event.event async for event in routes_module.chat_agent_stream(a_run())]

    assert anyio.run(scenario) == ["agent", "done"]


# ── keeping the places alive for as long as the run goes on ──────────────────


def test_the_places_keep_being_renewed_after_the_client_leaves_and_stop_with_the_run(
    runs, reserved, monkeypatch
) -> None:
    state, given_back = reserved
    renewed: list[tuple] = []
    monkeypatch.setattr(middleware, "_renew_sync", lambda *args: renewed.append(args) or (2, 2))
    monkeypatch.setattr(middleware, "renew_interval", lambda ttl: 0.02)

    async def scenario() -> None:
        stream = routes_module.chat_agent_stream(a_run(limit=1, state=state))
        await first_event(stream)
        await stream.aclose()  # the browser went away mid-run: nobody is listening
        seen = len(renewed)
        deadline = time.monotonic() + 5
        while len(renewed) < seen + 3 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert len(renewed) >= seen + 3, "the run goes on, so its places are still being renewed"
        runs.gate.set()
        deadline = time.monotonic() + 5
        while not given_back and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

    anyio.run(scenario)

    assert given_back == [("alice", "org_a", "t1")]
    settled = len(renewed)
    time.sleep(0.1)
    assert len(renewed) <= settled + 1, "and once the run has ended nothing renews them any more"


def test_a_run_that_could_not_be_started_ends_the_stream_and_gives_everything_back(
    runs, reserved, monkeypatch
) -> None:
    # The run's task fails before its thread ever runs (no thread could be started, the loop is closing): its own ``finally``
    # never executes, so nothing else would end the stream, free this process's place or stop the renewing.
    state, given_back = reserved

    async def no_thread(*args, **kwargs):
        raise RuntimeError("no thread could be started")

    monkeypatch.setattr(anyio.to_thread, "run_sync", no_thread)

    async def scenario() -> list:
        return [
            event async for event in routes_module.chat_agent_stream(a_run(limit=1, state=state))
        ]

    assert anyio.run(scenario) == [], "the stream ends instead of waiting for ever"
    assert routes_module._agent_streams == 0, "this process's place is free again"
    assert wait_until(lambda: given_back == [("alice", "org_a", "t1")])
    assert state.reservation.response_over() is False, (
        "and the places are no longer anyone's to hold"
    )


def test_a_run_that_started_is_not_given_back_twice_when_its_task_ends(runs, reserved) -> None:
    # The normal case: the run's thread gives everything back, and the task ending afterwards must add nothing.
    state, given_back = reserved

    async def scenario() -> None:
        runs.gate.set()
        async for _ in routes_module.chat_agent_stream(a_run(limit=1, state=state)):
            pass

    anyio.run(scenario)
    assert wait_until(lambda: given_back == [("alice", "org_a", "t1")])
    time.sleep(0.1)

    assert given_back == [("alice", "org_a", "t1")], "once"
    assert routes_module._agent_streams == 0, "and this process's place was not given back twice"


def test_the_route_hands_the_run_the_lease_and_the_maximum_lifetime_from_the_settings(
    runs, reserved, monkeypatch
) -> None:
    state, given_back = reserved
    started: list[tuple] = []
    monkeypatch.setattr(
        middleware.Reservation,
        "start_renewing",
        lambda self, every, max_seconds=None: started.append((every, max_seconds)),
    )
    run = a_run(limit=1, state=state)
    run.settings = Settings(
        _env_file=None,
        agent_stream_max_concurrency=1,
        inflight_ttl_seconds=30,
        inflight_max_seconds=123,
    )

    async def scenario() -> None:
        runs.gate.set()
        async for _ in routes_module.chat_agent_stream(run):
            pass

    anyio.run(scenario)

    assert started == [(10.0, 123)], "renewed every third of the 30 s lease, for at most 123 s"
    assert wait_until(lambda: given_back == [("alice", "org_a", "t1")])
