"""Shared, circuit-broken synchronous Redis state client pool.

Lives under ``clients/`` so both ``api/rate_limit.py`` and run-control callers
share a single bounded connection pool and health breaker without upward imports.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from ai_engineer_lab.core.config import get_settings

MAX_CONNECTIONS = 64

MetricHook = Callable[[str, float], None]


class RedisUnavailable(RuntimeError):
    """Redis was asked recently and did not answer; it is not asked again until the retry time has passed."""


class RedisHealth:
    """What this process last learned about one Redis: when it answered, and until when to leave it alone."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._down_until = 0.0
        self._answered_at = float("-inf")
        # Incremented on every failure so a stale in-flight success cannot clear a newer cooldown.
        self._failure_epoch = 0

    def snapshot(self) -> int:
        with self._lock:
            return self._failure_epoch

    def check(self) -> None:
        if self.is_open():
            raise RedisUnavailable("Redis did not answer a moment ago; not asking again yet")

    def answered(self, expected_epoch: int | None = None) -> None:
        with self._lock:
            if expected_epoch is not None and self._failure_epoch != expected_epoch:
                return
            self._answered_at = self._clock()
            self._down_until = 0.0

    def failed(self, retry_seconds: float) -> None:
        with self._lock:
            self._failure_epoch += 1
            self._down_until = self._clock() + retry_seconds

    def answered_within(self, seconds: float) -> bool:
        with self._lock:
            return self._clock() - self._answered_at < seconds

    def is_open(self) -> bool:
        with self._lock:
            return self._clock() < self._down_until


def is_unreachable(exc: Exception) -> bool:
    """Did the call fail to get an answer (refused, reset, timed out), as opposed to getting an error for an answer?"""
    import redis.exceptions

    return isinstance(
        exc, OSError | redis.exceptions.ConnectionError | redis.exceptions.TimeoutError
    )


class GuardedRedis:
    """A Redis client that reports every call's outcome to its ``RedisHealth``."""

    def __init__(
        self,
        client: Any,
        health: RedisHealth,
        retry_seconds: float,
        *,
        on_call: MetricHook | None = None,
    ) -> None:
        self._client = client
        self._health = health
        self._retry = retry_seconds
        self._on_call = on_call

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        epoch = self._health.snapshot()
        outcome = "ok"
        try:
            result = getattr(self._client, name)(*args, **kwargs)
        except Exception as exc:
            if is_unreachable(exc):
                outcome = "unreachable"
                self._health.failed(self._retry)
            else:
                # Redis answered with a refusal (e.g. OOM on noeviction, wrong type): it is up.
                outcome = "refused"
                self._health.answered(expected_epoch=epoch)
            raise
        else:
            self._health.answered(expected_epoch=epoch)
            return result
        finally:
            if self._on_call is not None:
                self._on_call(outcome, time.perf_counter() - started)

    def ping(self) -> Any:
        return self._call("ping")

    def get(self, key: str) -> Any:
        return self._call("get", key)

    def incrby(self, key: str, amount: int) -> int:
        return self._call("incrby", key, amount)

    def expire(self, key: str, seconds: int) -> Any:
        return self._call("expire", key, seconds)

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        return self._call("eval", script, numkeys, *keys_and_args)

    def zadd(self, key: str, mapping: dict[str, float], **options: Any) -> Any:
        return self._call("zadd", key, mapping, **options)

    def zrem(self, key: str, *members: str) -> Any:
        return self._call("zrem", key, *members)

    def zcard(self, key: str) -> int:
        return self._call("zcard", key)

    def zscore(self, key: str, member: str) -> Any:
        return self._call("zscore", key, member)

    def zremrangebyscore(self, key: str, minimum: Any, maximum: Any) -> Any:
        return self._call("zremrangebyscore", key, minimum, maximum)

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> Any:
        return self._call("set", key, value, ex=ex, nx=nx)

    def exists(self, key: str) -> int:
        return self._call("exists", key)

    def delete(self, key: str) -> int:
        return self._call("delete", key)


_endpoints: dict[tuple[str, float], tuple[Any, RedisHealth]] = {}
_endpoints_lock = threading.Lock()


def any_breaker_open() -> int:
    with _endpoints_lock:
        healths = [health for _, health in _endpoints.values()]
    return int(any(health.is_open() for health in healths))


def reset_endpoints(*, close: bool = False) -> None:
    """Clear cached Redis pools (optionally closing them). Useful for tests and clean shutdown."""
    with _endpoints_lock:
        entries = list(_endpoints.values())
        _endpoints.clear()
    if close:
        for client, _ in entries:
            pool = getattr(client, "connection_pool", None)
            disconnect = getattr(pool, "disconnect", None)
            if callable(disconnect):
                disconnect()


def endpoint(url: str, timeout: float) -> tuple[Any, RedisHealth]:
    """The one connection pool (and health record) this process keeps for ``url``."""
    with _endpoints_lock:
        found = _endpoints.get((url, timeout))
        if found is None:
            from redis import ConnectionPool, Redis

            pool = ConnectionPool.from_url(
                url,
                decode_responses=True,
                socket_timeout=timeout,
                socket_connect_timeout=timeout,
                max_connections=MAX_CONNECTIONS,
            )
            found = (Redis(connection_pool=pool), RedisHealth())
            _endpoints[(url, timeout)] = found
        return found


def state_redis(
    *,
    redis_url: str | None = None,
    timeout_seconds: float | None = None,
    retry_seconds: float | None = None,
    on_call: MetricHook | None = None,
) -> GuardedRedis:
    """Return the guarded state Redis client on the shared pool; fails fast while breaker is open."""
    settings = get_settings()
    url = redis_url or settings.redis_state_url or settings.redis_url
    timeout = settings.redis_timeout_seconds if timeout_seconds is None else timeout_seconds
    retry = settings.redis_retry_seconds if retry_seconds is None else retry_seconds
    client, health = endpoint(url, timeout)
    health.check()
    return GuardedRedis(client, health, retry, on_call=on_call)
