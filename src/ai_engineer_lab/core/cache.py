"""Thread-safe, tenant-scoped TTL cache with stale-on-error fallback."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")

DEFAULT_MAX_ENTRIES = 1024


class TenantTTLCache(Generic[K, V]):
    """Cache keyed by ``(tenant_id, item_key)`` so one organization's entries never mix with another's.

    ``tenant_id`` is stored verbatim (``None`` and ``""`` do not collide). Exceptions in
    ``uncached_errors`` are re-raised immediately; any other failure serves the last loaded value
    for that key when one exists (calling ``on_stale`` if given) and otherwise re-raises.
    """

    def __init__(
        self,
        ttl_seconds: Callable[[], float] | float,
        clock: Callable[[], float] = time.monotonic,
        *,
        max_entries: int | None = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self._ttl = ttl_seconds if callable(ttl_seconds) else (lambda: ttl_seconds)
        self._clock = clock
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[tuple[str | None, K], tuple[float, V]] = {}
        # Bumped on invalidate()/put() so a slow in-flight load cannot write back stale data.
        self._tenant_epochs: dict[str | None, int] = {}
        self._key_epochs: dict[tuple[str | None, K], int] = {}

    def _prune_locked(self, now: float) -> None:
        if self._max_entries is None or len(self._entries) < self._max_entries:
            return
        expired = [key for key, (expires_at, _) in self._entries.items() if now >= expires_at]
        for key in expired:
            del self._entries[key]
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries, key=lambda key: self._entries[key][0])
            del self._entries[oldest]

    def get_or_load(
        self,
        tenant_id: str | None,
        item_key: K,
        load: Callable[[], V],
        *,
        uncached_errors: tuple[type[BaseException], ...] = (KeyError,),
        on_stale: Callable[[K], None] | None = None,
    ) -> V:
        key = (tenant_id, item_key)
        now = self._clock()
        with self._lock:
            hit = self._entries.get(key)
            tenant_epoch = self._tenant_epochs.get(tenant_id, 0)
            key_epoch = self._key_epochs.get(key, 0)
        if hit is not None and now < hit[0]:
            return hit[1]
        try:
            value = load()
        except uncached_errors:
            raise
        except Exception:
            if hit is not None:
                if on_stale is not None:
                    on_stale(item_key)
                return hit[1]
            raise
        loaded_at = self._clock()
        with self._lock:
            # Skip caching if invalidate() or put() updated this scope while load() was in flight.
            if (
                self._tenant_epochs.get(tenant_id, 0) == tenant_epoch
                and self._key_epochs.get(key, 0) == key_epoch
            ):
                self._prune_locked(loaded_at)
                self._entries[key] = (loaded_at + self._ttl(), value)
        return value

    def put(self, tenant_id: str | None, item_key: K, value: V) -> None:
        """Store ``value`` directly and invalidate any older in-flight load for the same key."""
        key = (tenant_id, item_key)
        now = self._clock()
        with self._lock:
            self._key_epochs[key] = self._key_epochs.get(key, 0) + 1
            self._prune_locked(now)
            self._entries[key] = (now + self._ttl(), value)

    def invalidate(self, tenant_id: str | None = None) -> None:
        """Drop every cached entry belonging to ``tenant_id``."""
        with self._lock:
            self._tenant_epochs[tenant_id] = self._tenant_epochs.get(tenant_id, 0) + 1
            for key in [k for k in self._entries if k[0] == tenant_id]:
                del self._entries[key]
