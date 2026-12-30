"""Retry delays: exponential, capped, with equal jitter.

Equal jitter keeps half of the delay fixed and randomizes the other half. Retries of many jobs that
failed together (a database restart) therefore spread out instead of returning in lock step, while no
retry comes back sooner than half its nominal delay.
"""

from __future__ import annotations

import random
from collections.abc import Callable


def retry_delay(
    failures: int,
    *,
    base: float = 5.0,
    cap: float = 300.0,
    retry_after: float | None = None,
    rng: Callable[[], float] = random.random,
) -> float:
    """Seconds to wait before the next try, after ``failures`` failures (1 for the first)."""
    nominal = min(cap, base * (2 ** max(0, failures - 1)))
    delay = nominal / 2 + rng() * nominal / 2
    if retry_after is not None:
        # Honour a server's own Retry-After, but never wait longer than the cap for it.
        delay = max(delay, min(retry_after, cap))
    return delay
