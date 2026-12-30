"""Run-time switches: a feature an operator can turn off (or on) without a deploy.

A switch is one small JSON value in the state Redis (``switch:<name>``), so every API replica sees a change within
``CACHE_SECONDS``. It records who changed it, when and why. Reading it is cached for a few seconds in each process (a search
request should not cost a Redis round trip each) and **fails open**: a Redis that cannot be read leaves the feature as the settings
say, as every limiter here does. Writing is not forgiving: an operator who flips a switch must know whether it took, so a write
that fails raises.

The feature's own setting (``WEB_SEARCH_ENABLED``) is the other half: either one off means off.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ai_engineer_lab.core.cache import TenantTTLCache
from ai_engineer_lab.core.guardrail_metrics import LIMITER_FAIL_OPEN, SWITCH_CHANGES

logger = logging.getLogger(__name__)

CACHE_SECONDS = 5.0
WEB_SEARCH = "web_search"
KNOWN = (WEB_SEARCH,)
MAX_REASON_CHARS = 200

RedisClientFactory = Callable[[Any], Any]


@dataclass(frozen=True)
class SwitchState:
    off: bool = False
    reason: str = ""
    by: str = ""
    at: str = ""


_cache: TenantTTLCache[str, SwitchState] = TenantTTLCache(
    CACHE_SECONDS, clock=lambda: time.monotonic()
)
_client_factory: RedisClientFactory | None = None


def configure_redis_client_factory(factory: RedisClientFactory | None) -> None:
    """Register the shared Redis client factory (typically ``clients.redis_state.state_redis`` at API startup).

    Pass ``None`` to revert to the standalone ``_client(settings)`` fallback.
    """
    global _client_factory
    _client_factory = factory


def _key(name: str) -> str:
    return f"switch:{name}"


def _client(settings: Any) -> Any:
    """A Redis client on the state Redis, with the same short timeouts as the limiters."""
    import redis

    timeout = float(getattr(settings, "redis_timeout_seconds", 1.0))
    url = getattr(settings, "redis_state_url", None) or settings.redis_url
    return redis.Redis.from_url(
        url, socket_timeout=timeout, socket_connect_timeout=timeout, decode_responses=True
    )


def _get_client(settings: Any, client: Any | None) -> Any:
    if client is not None:
        return client
    if _client_factory is not None:
        return _client_factory(settings)
    return _client(settings)


def _parse(raw: Any) -> SwitchState:
    try:
        data = json.loads(raw)
        return SwitchState(
            off=bool(data.get("off")),
            reason=str(data.get("reason") or "")[:MAX_REASON_CHARS],
            by=str(data.get("by") or ""),
            at=str(data.get("at") or ""),
        )
    except (TypeError, ValueError, AttributeError):
        return SwitchState()


def forget() -> None:
    """Drop what this process remembers of the switches (a change made here, and the tests)."""
    _cache.invalidate(None)


def switch_state(
    name: str, settings: Any | None = None, *, client: Any | None = None
) -> SwitchState:
    """The switch as the replicas share it. Never raises: when Redis cannot be read the switch is taken as on (not switched off)."""

    def load() -> SwitchState:
        from ai_engineer_lab.core.config import get_settings

        try:
            raw = _get_client(settings or get_settings(), client).get(_key(name))
            return _parse(raw) if raw else SwitchState()
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("switch").inc()
            logger.warning("switch %s not read (%s): taken as on", name, type(exc).__name__)
            return SwitchState()

    return _cache.get_or_load(None, name, load)


def set_switch(
    name: str,
    *,
    off: bool,
    reason: str = "",
    by: str = "",
    settings: Any | None = None,
    client: Any | None = None,
) -> SwitchState:
    """Turn a switch off or on for every replica. Raises when it could not be written."""
    if name not in KNOWN:
        raise ValueError(f"unknown switch {name!r}")
    from ai_engineer_lab.core.config import get_settings

    state = SwitchState(
        off=off,
        reason=reason.strip()[:MAX_REASON_CHARS],
        by=by,
        at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    payload = {"off": state.off, "reason": state.reason, "by": state.by, "at": state.at}
    _get_client(settings or get_settings(), client).set(_key(name), json.dumps(payload))
    # Uses put() so a slow in-flight switch_state() cannot overwrite the value just written.
    _cache.put(None, name, state)
    SWITCH_CHANGES.labels(name, "off" if off else "on").inc()
    try:
        from ai_engineer_lab.core.logging_config import configure_logging

        configure_logging().warning(
            "switch_changed",
            extra={"fields": {"event": "switch_changed", "switch": name, **payload}},
        )
    except Exception:  # the change is made and counted; its log line is not worth failing it
        logger.warning("switch %s changed but its log line failed", name, exc_info=True)
    return state
