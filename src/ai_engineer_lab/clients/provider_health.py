"""What the model client really sends, and how to stop sending it to a model that is down.

Two things the app could not see or do before, both at the one place a model is called (``clients/llm.py``):

* **Attempts, not only calls.** The app makes one call; the OpenAI client may send it more than once (a timeout, a 429 or a 5xx is
  tried again, ``LLM_MAX_RETRIES`` times), and the agent's own loops make more calls on top. The provider sees every send, and may
  bill it or count it against its limits. ``CountingTransport`` counts every request that leaves the client, by model and how it
  ended, and how long it took: ``provider_attempts_total`` over ``provider_calls_total`` is the multiplier. What counts is the
  answer as far as ``send`` sees it: all of it for a call that is not streamed, the start of it for a streamed one (an answer that
  stalls halfway through a stream is not an attempt that failed here).
* **A breaker per model.** A model that is down does not answer, so each call to it holds its run, its stream slot and its
  person's and organization's places for a whole timeout (and a retry). Eight such runs fill a replica's stream slots, and the
  models that are fine are then unreachable too. ``EndpointBreaker`` counts calls that got no answer, in a row, per model: after
  ``LLM_BREAKER_FAILURES`` of them it opens, and every call to that model is refused at once (``ProviderCircuitOpen``, told as
  503 "not answering" with a short ``Retry-After``) for ``LLM_BREAKER_OPEN_SECONDS``. Then exactly one call is let through to
  find out: if it is answered the breaker closes, if not it opens again. The other models are untouched.

  What is a failure is what ``describe_provider_error`` calls "unavailable": a timeout, a connection that failed, a 5xx. A 429 is
  not (the model answered, it is busy: that is the provider limits' business), nor is any other 4xx (the model answered, the
  request was wrong). A call that ends in something else (a bug) is no verdict either way.

  It lives in the process, not in Redis, on purpose: it has to keep working when Redis is the thing that is down, it costs no
  call, and each replica needs only a few of its own calls to find out. Its limits: it sees a call until the answer starts, not
  what happens in the middle of a stream; and it sees a 5xx the model gives for one bad request like any other, so a model that
  answers five requests in a row with a 500 is left alone for a while whoever sent them.
"""

from __future__ import annotations

import contextlib
import logging
import math
import random
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from openai import APIStatusError, DefaultHttpxClient

from ai_engineer_lab.clients.provider_limits import ProviderCircuitOpen, describe_provider_error
from ai_engineer_lab.core import cancellation, deadline, token_allowance
from ai_engineer_lab.core.guardrail_metrics import (
    PROVIDER_ATTEMPT_SECONDS,
    PROVIDER_ATTEMPTS,
    PROVIDER_BREAKER_OPEN,
    PROVIDER_BREAKER_OPENED,
    PROVIDER_CALLS,
)

T = TypeVar("T")

logger = logging.getLogger(__name__)

# What a call that arrives while the one test call is still under way is told to wait.
PROBE_WAIT_SECONDS = 2

# ── attempts ─────────────────────────────────────────────────────────────────

# The model this call is for, set around the call in ``clients/llm.py`` (the transport below sees a request, not the model it is
# for). A request outside such a call is "unguarded".
_attempt_model: ContextVar[str] = ContextVar("llm_attempt_model", default="unguarded")


@contextmanager
def attempts_for(model: str) -> Iterator[None]:
    """Count the requests sent inside this block under ``model``."""
    token = _attempt_model.set(model)
    try:
        yield
    finally:
        _attempt_model.reset(token)


def attempt_outcome(status_code: int) -> str:
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "server_error"
    if status_code >= 400:
        return "client_error"
    return "ok"


class CountingClient(DefaultHttpxClient):
    """The HTTP client the model client sends through: the SDK's own defaults (timeout, connection limits, redirects, proxies
    from the environment), and every request it sends counted (each retry is one), with how it ended and how long it took.
    Changes nothing about the request or the response.

    It overrides ``send``, which the SDK calls once per attempt, and not the transport: giving httpx a transport of its own turns
    off the proxy settings of the environment. For a call that is not streamed ``send`` returns when the whole answer has been
    read, so a read that times out half-way is counted too; for a streamed one it returns at the start of the answer."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._clock = clock

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        model = _attempt_model.get()
        started = self._clock()
        try:
            response = super().send(request, **kwargs)
        except httpx.TimeoutException:
            self._count(model, "timeout", started)
            raise
        except httpx.TransportError:
            self._count(model, "connection_error", started)
            raise
        self._count(model, attempt_outcome(response.status_code), started)
        return response

    def _count(self, model: str, outcome: str, started: float) -> None:
        PROVIDER_ATTEMPTS.labels(model, outcome).inc()
        PROVIDER_ATTEMPT_SECONDS.labels(model).observe(max(self._clock() - started, 0.0))

    def __del__(self) -> None:
        # What the SDK's own default client does: a client made for one model client is closed when it goes, not left holding
        # its connections.
        if self.is_closed:
            return
        with contextlib.suppress(Exception):
            self.close()


# ── the breaker ──────────────────────────────────────────────────────────────


def verdict(exc: BaseException) -> bool | None:
    """What a failed call says about the model: ``False`` it is not answering (a timeout, a failed connection, a 5xx), ``True`` it
    answered (a 429, any other 4xx), ``None`` nothing either way (not an error of a model call at all)."""
    problem = describe_provider_error(exc)
    if problem is not None:
        return problem.kind != "unavailable"
    if isinstance(exc, APIStatusError):
        return True
    return None


@dataclass
class _State:
    failures: int = 0  # calls in a row that got no answer
    open_until: float | None = None  # None: closed
    probing: bool = False  # the one test call after the open time is under way


class EndpointBreaker:
    """One breaker per model, in this process (see the module doc). ``failures`` 0 turns it off."""

    def __init__(
        self,
        failures: int = 5,
        open_seconds: float = 30.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._failures = failures
        self._open_seconds = open_seconds
        self._clock = clock
        self._rng = rng
        self._lock = threading.Lock()
        # Made on a model's first failure and dropped when it answers, so it holds only models that are failing now.
        self._states: dict[str, _State] = {}

    def configure(self, failures: int, open_seconds: float) -> None:
        with self._lock:
            self._failures = failures
            self._open_seconds = open_seconds

    def reset(self) -> None:
        with self._lock:
            for model in self._states:
                PROVIDER_BREAKER_OPEN.labels(model).set(0)
            self._states.clear()

    def is_open(self, model: str) -> bool:
        with self._lock:
            state = self._states.get(model)
            return state is not None and state.open_until is not None

    def before_call(self, model: str) -> bool:
        """Let a call to ``model`` go, or raise ``ProviderCircuitOpen``. Returns True when this call is the one test call of a
        breaker whose open time is over: its outcome decides (``after_call(..., probe=True)``)."""
        if not self._failures:
            return False
        with self._lock:
            state = self._states.get(model)
            if state is None or state.open_until is None:
                return False
            now = self._clock()
            if now < state.open_until:
                raise ProviderCircuitOpen(model, math.ceil(state.open_until - now))
            if state.probing:
                raise ProviderCircuitOpen(model, PROBE_WAIT_SECONDS)
            state.probing = True
            return True

    def after_call(self, model: str, answered: bool | None, probe: bool = False) -> None:
        """Record how a call that ``before_call`` let through ended: ``answered`` True (the model answered), False (it did not),
        None (no verdict). ``probe`` is what ``before_call`` returned."""
        if not self._failures:
            return
        with self._lock:
            state = self._states.get(model)
            if probe:
                if state is None:  # reset while the test call was under way
                    return
                state.probing = False
                if answered:
                    self._close(model)
                elif answered is False:
                    self._open(model, state)
                return  # None: still open, and the next call is the test call
            if answered is None:
                return
            if answered:
                # Failures in a row: one answer ends the row. A late answer to a call that started before the breaker opened says
                # nothing new about a model that has since failed several calls in a row; the test call will decide.
                if state is not None and state.open_until is None:
                    del self._states[model]
                return
            if state is None:
                state = self._states[model] = _State()
            if state.open_until is not None:  # already open: a late failure adds nothing
                return
            state.failures += 1
            if state.failures >= self._failures:
                self._open(model, state)

    def _open(self, model: str, state: _State) -> None:
        # Give or take a quarter, so the replicas that opened together do not all test the model in the same moment.
        seconds = self._open_seconds * (0.75 + 0.5 * self._rng())
        state.open_until = self._clock() + seconds
        state.probing = False
        PROVIDER_BREAKER_OPEN.labels(model).set(1)
        PROVIDER_BREAKER_OPENED.labels(model).inc()
        logger.warning(
            "model %s: %d calls in a row got no answer; calls to it are refused for %.0f s, then one is let through",
            model,
            state.failures,
            seconds,
        )

    def _close(self, model: str) -> None:
        self._states.pop(model, None)
        PROVIDER_BREAKER_OPEN.labels(model).set(0)
        logger.info("model %s answered its test call; calls to it go through again", model)


# The one breaker of this process, set from the settings each time a client is made (``clients/llm.py``).
breaker = EndpointBreaker()


def run_guarded_call(
    *,
    model: str,
    label: str,
    invoke: Callable[[float | None], T],
    breaker_instance: EndpointBreaker | None = None,
    check_allowed: Callable[[str], None] | None = None,
    check_limits: Callable[[], None] | None = None,
    check_token_allowance: bool = False,
    messages: Any = None,
    max_output_tokens: int | None = None,
    attempt_seconds: float | None = None,
    timeout_error_types: tuple[type[BaseException], ...] = (httpx.TimeoutException, TimeoutError),
    is_timeout_error: Callable[[BaseException], bool] | None = None,
    on_result: Callable[[T], None] | None = None,
) -> T:
    """Execute one logical provider call with uniform guard ordering and telemetry.

    Order of checks: model allowlist -> cooperative cancellation -> forward token allowance ->
    run deadline clamp -> circuit breaker -> per-minute provider limits -> invoke.
    ``PROVIDER_CALLS`` is incremented once per logical call (never per parameter-fallback retry).
    """
    if check_allowed is not None:
        check_allowed(model)
    cancellation.checkpoint(f"model call to {label}")
    if check_token_allowance:
        token_allowance.check_call(messages, max_output_tokens)
    clamped_seconds: float | None = None
    clamped = False
    if deadline.remaining() is not None and attempt_seconds is not None:
        seconds = deadline.clamp(
            attempt_seconds, at_least=deadline.MIN_CALL_SECONDS, what=f"model call to {label}"
        )
        if seconds < attempt_seconds:
            clamped_seconds = seconds
            clamped = True
    active_breaker = breaker if breaker_instance is None else breaker_instance
    probe = active_breaker.before_call(model)
    answered: bool | None = None
    try:
        if check_limits is not None:
            check_limits()
        with attempts_for(label):
            PROVIDER_CALLS.labels(label).inc()
            try:
                result = invoke(clamped_seconds)
            except Exception as exc:
                timed_out = (
                    is_timeout_error(exc)
                    if is_timeout_error is not None
                    else isinstance(exc, timeout_error_types)
                )
                if clamped and timed_out:
                    # Cut short by the run's deadline, not by the model's own timeout: no verdict.
                    answered = None
                    raise deadline.DeadlineExceeded(f"model call to {label}") from exc
                answered = verdict(exc)
                raise
            answered = True
            if on_result is not None:
                on_result(result)
            return result
    finally:
        active_breaker.after_call(model, answered, probe)
