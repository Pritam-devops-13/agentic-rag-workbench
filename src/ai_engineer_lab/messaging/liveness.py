"""Process liveness for containers.

The event loop calls ``beat()`` every second. That does two things:

- it touches a file, which the Docker healthcheck reads (``docker/docker-compose.messaging.yml``), and
- it feeds a watchdog thread that ends the process when the loop has stalled. A stalled loop can neither
  heartbeat a lease nor acknowledge a message, and Docker restarts a container that *exits* but not one that is
  merely unhealthy, so the process has to die by itself.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

STALLED_EXIT_CODE = 70  # EX_SOFTWARE


class Liveness:
    def __init__(
        self, path: Path, *, stall_seconds: float | None, check_every: float = 5.0
    ) -> None:
        """``stall_seconds=None`` writes the file but never kills the process (tests run in-process)."""
        self._path = path
        self._stall_seconds = stall_seconds
        self._check_every = check_every
        self._last = time.monotonic()
        self._stopped = threading.Event()

    def beat(self) -> None:
        self._last = time.monotonic()
        with contextlib.suppress(OSError):
            self._path.write_text(str(time.time()))

    def start(self) -> None:
        if self._stall_seconds is not None:
            threading.Thread(target=self._watch, name="watchdog", daemon=True).start()

    def stop(self) -> None:
        self._stopped.set()

    def _watch(self) -> None:
        assert self._stall_seconds is not None
        while not self._stopped.wait(self._check_every):
            if time.monotonic() - self._last > self._stall_seconds:
                logger.critical(
                    "event loop stalled for %.0fs; exiting so that the container restarts",
                    self._stall_seconds,
                )
                os._exit(STALLED_EXIT_CODE)
