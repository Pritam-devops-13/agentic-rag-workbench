"""Thread-safe concurrency limiter for long-running streaming agent endpoints."""

from __future__ import annotations

import threading

AGENT_STREAMS_BUSY = "Too many agent runs are streaming right now. Try again in a few seconds."


class AgentStreamLimiter:
    """Bounded in-process counter guarding concurrent blocking agent streams."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    def is_full(self, limit: int) -> bool:
        with self._lock:
            return self._active >= limit

    def try_acquire(self, limit: int) -> bool:
        with self._lock:
            if self._active >= limit:
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)
