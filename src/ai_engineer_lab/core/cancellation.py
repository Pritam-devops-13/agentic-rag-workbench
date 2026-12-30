"""A person's "stop" reaching a run that is already going: asked at the places a run starts something, never in the middle of one.

Closing the tab or pressing Stop used to end only the *stream*: the run itself went on to its end on the server, spending the
person's tokens and holding their places in the limiter (``docs/execution_manifest.md``). A stop is now a flag that the run looks at
where it is about to do something that costs: the next model call (``clients/llm.py``) and the next tool (``graphs/guards.py``).
Every step of every graph begins with one or the other, so no step starts after the flag is seen; this is the same set of
places the deadline (``core/deadline.py``) and the token allowance guard, for the same reason.

**What it does not do.** It is cooperative. A model call that is in flight is not taken back (the provider may bill it) and a
tool's thread keeps running until it ends by itself; what is promised is only that nothing *new* is started. A run that is past
its last model call finishes and answers, and the person gets the answer (the stop came too late).

The flag lives outside the process (``api/run_control.py``: the state Redis) because the request that stops a run can reach a
different replica from the one running it. This module knows nothing of that: it holds a question, "has this run been stopped?",
in a ContextVar, like the deadline, so it follows the run onto the threads that copy its context and is invisible to anything
else on the process. A question that cannot be answered counts as "no": a stop is a courtesy, and an unreachable Redis must not be
what ends runs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

# What the person is told. It names no setting and no provider.
RUN_CANCELLED = "The run was stopped at your request."


class RunCancelled(Exception):
    """The run was told to stop. Raised before a model call is sent or a tool is started, never in the middle of one."""

    def __init__(self, what: str = "the run") -> None:
        super().__init__(f"{what}: the run was stopped before it started")


_is_cancelled: ContextVar[Callable[[], bool] | None] = ContextVar("run_is_cancelled", default=None)


@contextmanager
def cancellable(is_cancelled: Callable[[], bool]) -> Iterator[None]:
    """Make the run inside this block stoppable: ``is_cancelled`` is asked at each of its boundaries. It must not raise."""
    token = _is_cancelled.set(is_cancelled)
    try:
        yield
    finally:
        _is_cancelled.reset(token)


def checkpoint(what: str = "the run") -> None:
    """Raise ``RunCancelled`` when the run has been told to stop. Nothing happens outside a ``cancellable`` block."""
    ask = _is_cancelled.get()
    if ask is not None and ask():
        raise RunCancelled(what)
