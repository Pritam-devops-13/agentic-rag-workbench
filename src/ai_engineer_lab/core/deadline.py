"""One time limit for a whole agent run, handed down to every step of it.

Every timeout the app had was for one attempt: a model call (``LLM_TIMEOUT_SECONDS``, tried ``LLM_MAX_RETRIES + 1`` times) or a
tool (its own figure). A run is several of those in a row, so nothing bounded how long the run took: a model that answers each
call in 100 s, which never trips a 180 s timeout, keeps a run, a worker thread, a stream slot and the person's and the
organization's places in the limiter for as long as it takes to finish its steps.

A deadline is the time left of the *run*. It is set once, where the run starts (``run_deadline``), and is read by the places
that wait:

* **A model call** (``clients/llm.py``) is refused when no time is left, and otherwise sent with a timeout of at most the time
  left, so a call that is slow near the end cannot go on for its full timeout.
* **A tool** (``graphs/guards.py: safe_run_tool``) is given at most the time left, and is not started when there is none.

The next step of a run always begins with a model call, so no step starts after the deadline: its call raises
``DeadlineExceeded`` instead of being sent.

It is a ContextVar, like the model and the sampling a run uses, so it follows the run onto the threads that copy its context
(a tool runs on one) and is not seen by anything else on the process: a background job has its own deadline
(``async_jobs.deadline_at``) and sets none of these.

**What it does not do.** A timeout is not a cancellation. A model call that is in flight cannot be taken back: the provider may
go on with it and bill it, and a tool's thread keeps running after its result is no longer wanted. What a deadline guarantees
is that nothing *new* is started once it has passed and that a call or tool already running is not *waited for* beyond the time
left. One thing can still run over it: the model client retries a timed-out call, each try with the same (shortened) timeout, so
a call that was clamped can take up to ``LLM_MAX_RETRIES + 1`` times the time left. That is never longer than it would have
taken without a deadline (a clamp only applies when less than ``LLM_TIMEOUT_SECONDS`` is left).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

# What a person is told when a run is stopped for its time. It names no provider and no setting.
RUN_TIMED_OUT = (
    "This run took longer than the time allowed, so it was stopped before it could answer. "
    "Try a simpler question, or ask again."
)

# A model call is not started with less than this left: it could not finish, and would only be billed.
MIN_CALL_SECONDS = 1.0


class DeadlineExceeded(Exception):
    """The run's time is up. Raised before a model call is sent or a tool is started, never in the middle of one.

    The message is for the log; what a person is told is ``RUN_TIMED_OUT``."""

    def __init__(self, what: str = "the run") -> None:
        super().__init__(f"{what}: no time left in this run's deadline")


# The moment (on the monotonic clock) the run's time is up; None: this run has no deadline.
_deadline: ContextVar[float | None] = ContextVar("run_deadline", default=None)


def _now() -> float:
    # One place to read the clock, so a test can move it instead of waiting.
    return time.monotonic()


@contextmanager
def run_deadline(seconds: float | None) -> Iterator[None]:
    """Give the run inside this block ``seconds`` in all. ``None`` or 0 sets nothing (no limit).

    Inside a run that already has a deadline the earlier of the two applies: a step cannot be given more time than the run has
    left."""
    if not seconds or seconds <= 0:
        yield
        return
    moment = _now() + seconds
    current = _deadline.get()
    token = _deadline.set(moment if current is None else min(current, moment))
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining() -> float | None:
    """Seconds left in this run (zero or less: none), or None when it has no deadline."""
    moment = _deadline.get()
    return None if moment is None else moment - _now()


def clamp(timeout: float, *, at_least: float = 0.0, what: str = "the run") -> float:
    """``timeout``, shortened to the time left in this run. Raises ``DeadlineExceeded`` when there is no more than ``at_least``
    left (so nothing is started that cannot finish). With no deadline, ``timeout`` unchanged."""
    left = remaining()
    if left is None:
        return timeout
    if left <= at_least:
        raise DeadlineExceeded(what)
    return min(timeout, left)
