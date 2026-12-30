"""What an agent run reports while it runs, for a screen that shows the steps as they happen.

The graph nodes call ``emit_agent_event`` at the points that matter to a person watching: an agent starts, a tool is called, a tool
answers, a hand-off. Outside a streamed run nothing is listening and the call does nothing, so the blocking endpoint, the
evaluation jobs and the tests run exactly as before. A listener that fails is never allowed to fail the run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger(__name__)

Listener = Callable[[str, dict[str, Any]], None]
_listener: ContextVar[Listener | None] = ContextVar("agent_event_listener", default=None)


@contextmanager
def listen_to_agent(listener: Listener | None) -> Iterator[None]:
    """Hand the events of the run inside this block to ``listener`` (None: nobody listens)."""
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


def emit_agent_event(kind: str, **data: Any) -> None:
    listener = _listener.get()
    if listener is None:
        return
    try:
        listener(kind, data)
    except Exception:  # a broken screen must not break an answer
        logger.warning("agent event listener failed for %r", kind, exc_info=True)
