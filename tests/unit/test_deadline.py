"""One time limit for a whole agent run (core/deadline.py), as it is enforced at the two places that wait: a model call
(clients/llm.py) and a tool (graphs/guards.py).

The deadline takes a clock, so no test waits for real time to pass, except the two that prove a tool's timeout returns to the
caller when it fires and not when the tool ends: those use a tool that blocks on an event and check how long the caller waited.
"""

from __future__ import annotations

import contextvars
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import APITimeoutError, InternalServerError

import ai_engineer_lab.clients.llm as llm_module
from ai_engineer_lab.clients.provider_health import EndpointBreaker
from ai_engineer_lab.core import deadline
from ai_engineer_lab.core.deadline import DeadlineExceeded, clamp, remaining, run_deadline
from ai_engineer_lab.graphs.guards import safe_run_tool

pytestmark = pytest.mark.unit

REQUEST = httpx.Request("POST", "http://gateway/v1/chat/completions")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> Clock:
    moving = Clock()
    monkeypatch.setattr(deadline, "_now", moving)
    return moving


# ── the deadline itself ──────────────────────────────────────────────────────


def test_a_run_with_no_deadline_has_no_time_limit_and_nothing_is_shortened() -> None:
    assert remaining() is None
    assert clamp(180.0) == 180.0


def test_the_time_left_shrinks_as_the_run_goes_on_and_shortens_what_is_asked_for(clock) -> None:
    with run_deadline(100):
        assert remaining() == 100
        clock.advance(30)
        assert remaining() == 70
        assert clamp(180) == 70  # asks for more than is left: gets what is left
        assert clamp(10) == 10  # asks for less: gets that


def test_nothing_is_started_when_no_time_is_left(clock) -> None:
    with run_deadline(100):
        clock.advance(100)

        with pytest.raises(DeadlineExceeded):
            clamp(5)


def test_a_floor_refuses_what_could_not_finish_in_the_time_left(clock) -> None:
    with run_deadline(100):
        clock.advance(99.5)

        assert clamp(5) == 0.5  # a tool may still be tried
        with pytest.raises(DeadlineExceeded):
            clamp(5, at_least=deadline.MIN_CALL_SECONDS)  # a model call may not


def test_inside_a_run_the_earlier_deadline_applies_never_a_later_one(clock) -> None:
    with run_deadline(100):
        with run_deadline(500):
            assert remaining() == 100  # a step cannot be given more than the run has
        with run_deadline(20):
            assert remaining() == 20


def test_the_deadline_ends_with_its_block(clock) -> None:
    with run_deadline(100):
        pass

    assert remaining() is None


@pytest.mark.parametrize("off", [None, 0, 0.0, -5])
def test_no_figure_means_no_limit_even_inside_a_run_that_has_one(clock, off) -> None:
    with run_deadline(100), run_deadline(off):
        assert remaining() == 100  # unchanged, not removed
    with run_deadline(off):
        assert remaining() is None


def test_it_follows_a_copied_context_onto_a_thread_and_nothing_else(clock) -> None:
    seen: dict[str, float | None] = {}

    def look(key: str) -> None:
        seen[key] = remaining()

    with run_deadline(100):
        clock.advance(40)
        copied = contextvars.copy_context()
        with_context = threading.Thread(target=copied.run, args=(look, "copied"))
        without = threading.Thread(target=look, args=("plain",))
        for thread in (with_context, without):
            thread.start()
            thread.join()

    assert seen == {
        "copied": 60,
        "plain": None,
    }  # a tool's thread gets a copy; any other thread has no deadline


# ── a model call (clients/llm.py) ────────────────────────────────────────────


class Completions:
    """What ``chat.completions`` is: ``handler(kwargs)`` returns the answer or raises what the SDK would."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.handler(kwargs)


@pytest.fixture
def breaker(monkeypatch, clock) -> EndpointBreaker:
    """A breaker that opens on the first call that gets no answer, so one wrongly counted failure shows. It keeps time with the
    same clock as the deadline."""
    fresh = EndpointBreaker(1, 30.0, clock=clock, rng=lambda: 0.5)
    monkeypatch.setattr(llm_module, "breaker", fresh)
    return fresh


def guarded(handler, *, timeout: float = 180.0):
    completions = Completions(handler)
    sdk = SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
        timeout=httpx.Timeout(timeout, connect=5.0),
    )
    return llm_module._guarded(sdk, None, None), completions


def ask(client, model: str = "m1", **kwargs):
    return client.chat.completions.create(model=model, messages=[], **kwargs)


def timed_out(kwargs):
    raise APITimeoutError(request=REQUEST)


def test_a_call_with_less_time_left_than_its_timeout_is_sent_with_the_time_left(
    clock, breaker
) -> None:
    client, completions = guarded(lambda kwargs: "answer", timeout=180.0)

    with run_deadline(30):
        clock.advance(10)
        assert ask(client) == "answer"

    sent = completions.calls[0]["timeout"]
    assert (
        sent.read == 20 and sent.connect == 5.0
    )  # the time left; connecting still has its own short limit


def test_the_connect_limit_is_never_longer_than_the_time_left(clock, breaker) -> None:
    client, completions = guarded(lambda kwargs: "answer")

    with run_deadline(3):
        ask(client)

    assert completions.calls[0]["timeout"].connect == 3


def test_a_call_with_plenty_of_time_left_keeps_the_clients_own_timeout(clock, breaker) -> None:
    client, completions = guarded(lambda kwargs: "answer", timeout=180.0)

    with run_deadline(1000):
        ask(client)

    assert "timeout" not in completions.calls[0]  # nothing was shortened, so nothing is passed


def test_a_call_outside_any_run_is_sent_exactly_as_before(breaker) -> None:
    client, completions = guarded(lambda kwargs: "answer")

    ask(client, temperature=0)

    assert completions.calls == [{"model": "m1", "messages": [], "temperature": 0}]


def test_a_timeout_a_caller_asked_for_is_the_one_that_is_shortened(clock, breaker) -> None:
    client, completions = guarded(lambda kwargs: "answer", timeout=180.0)

    with run_deadline(100):
        ask(client, timeout=60)  # shorter than the time left: its own stays
        ask(client, timeout=500)  # longer than the time left: shortened to it

    assert completions.calls[0]["timeout"] == 60  # its own, untouched
    assert completions.calls[1]["timeout"].read == 100


def test_no_call_is_sent_when_the_run_has_no_time_left(clock, breaker) -> None:
    client, completions = guarded(lambda kwargs: "answer")

    with run_deadline(100):
        clock.advance(100)
        with pytest.raises(DeadlineExceeded):
            ask(client)

    assert completions.calls == []  # nothing reached the provider, so nothing is billed


def test_no_call_is_sent_with_less_than_a_second_left(clock, breaker) -> None:
    client, completions = guarded(lambda kwargs: "answer")

    with run_deadline(100):
        clock.advance(99.5)
        with pytest.raises(DeadlineExceeded):
            ask(client)

    assert completions.calls == []


def test_a_call_refused_for_want_of_time_is_not_the_test_call_of_an_open_breaker(
    clock, breaker
) -> None:
    # An open breaker whose time is over lets exactly one call through. If that call were refused here, after the breaker had
    # marked it the test call, nothing would ever end it and the model would stay closed to everyone.
    breaker.after_call("m1", False)  # one failure opens it (failures=1)
    clock.advance(31)  # open time over: the next call is the test call
    client, _ = guarded(lambda kwargs: "answer")

    with run_deadline(100):
        clock.advance(100)
        with pytest.raises(DeadlineExceeded):
            ask(client)
    probe = breaker.before_call("m1")  # still available to the next real call

    assert probe is True


def test_a_call_that_times_out_on_the_runs_time_is_the_deadlines_not_the_models(
    clock, breaker
) -> None:
    client, completions = guarded(timed_out, timeout=180.0)

    with run_deadline(30), pytest.raises(DeadlineExceeded) as stopped:
        ask(client)

    assert isinstance(stopped.value.__cause__, APITimeoutError)
    assert completions.calls[0]["timeout"].read == 30  # it was the shortened timeout that ran out
    assert not breaker.is_open(
        "m1"
    )  # a model that was slow for 30 s of a run that had 30 s is not "not answering"


def test_a_call_that_times_out_on_its_own_timeout_is_still_the_models_failure(
    clock, breaker
) -> None:
    client, _ = guarded(timed_out, timeout=180.0)

    with run_deadline(1000), pytest.raises(APITimeoutError):
        ask(client)

    assert breaker.is_open("m1")  # not shortened, so this is the model's own timeout: it counts


def test_an_error_that_is_not_a_timeout_inside_a_shortened_call_is_still_the_models(
    clock, breaker
) -> None:
    def broken(kwargs):
        raise InternalServerError("boom", response=httpx.Response(500, request=REQUEST), body=None)

    client, _ = guarded(broken, timeout=180.0)

    with run_deadline(30), pytest.raises(InternalServerError):
        ask(client)

    assert breaker.is_open("m1")


def test_a_message_for_the_log_does_not_contain_the_word_a_caller_reads_as_a_reason_to_retry() -> (
    None
):
    # graphs/model_routing.py calls again, without it, when an error mentions "temperature"
    assert "temperature" not in str(DeadlineExceeded("model call to chat-fast")).lower()


# ── a tool (graphs/guards.py) ────────────────────────────────────────────────


def blocking_tool(release: threading.Event):
    def tool(value: str) -> str:
        release.wait(
            timeout=5
        )  # a tool that does not end by itself; the test lets it go at the end
        return "late"

    return tool


def test_a_tool_that_times_out_returns_when_the_timeout_fires_not_when_the_tool_ends() -> None:
    release = threading.Event()
    started = time.perf_counter()
    try:
        result = safe_run_tool(blocking_tool(release), "x", timeout_s=0.2)
        waited = time.perf_counter() - started
    finally:
        release.set()

    assert "timed out" in result
    assert (
        waited < 2.0
    )  # it used to wait the whole 5 s: leaving a ``with ThreadPoolExecutor`` waits for the thread


def test_a_tool_is_given_no_more_than_the_time_left_in_the_run() -> None:
    release = threading.Event()
    started = time.perf_counter()
    try:
        with run_deadline(0.3):  # real clock: the wait itself is what is measured
            result = safe_run_tool(blocking_tool(release), "x", timeout_s=60)
        waited = time.perf_counter() - started
    finally:
        release.set()

    assert "timed out" in result
    assert waited < 3.0  # not the tool's own 60 s


def test_a_tool_is_not_started_when_the_run_has_no_time_left(clock) -> None:
    ran: list[str] = []

    with run_deadline(10):
        clock.advance(11)
        result = safe_run_tool(lambda value: ran.append(value) or "ok", "x", timeout_s=5)

    assert ran == []
    assert result.startswith("tool error:") and "time allowed" in result


def test_a_tool_runs_inside_the_deadline_of_the_run_that_called_it(clock) -> None:
    with run_deadline(100):
        clock.advance(25)
        result = safe_run_tool(lambda value: str(remaining()), "x", timeout_s=5)

    assert result == "75.0"  # its thread got a copy of the run's context


def test_a_tool_outside_any_run_behaves_as_it_did() -> None:
    assert safe_run_tool(lambda value: f"ok:{value}", "input") == "ok:input"
    assert "boom" in safe_run_tool(lambda value: (_ for _ in ()).throw(ValueError("boom")), "input")
