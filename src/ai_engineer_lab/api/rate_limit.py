"""Redis-backed per-user token budgets and per-organization quotas.

An organization's people share its quotas (``TENANT_*`` settings, docs/guardrails.md): a daily token quota, a
requests-per-minute limit and how many requests they may have running at once, each 0 (unlimited) by default and
overridable per organization. They are counted in the same Redis, under keys that carry the organization id.

Three properties this module is careful about, because the limits sit in front of every model call:

* **A budget is checked before an answer exists and spent after it.** Left like that, every request sent in the same
  moment sees the same unspent budget and passes. ``admit`` therefore also *reserves*: it records the request as
  running, and the next request counts what the running ones are expected to spend (``budget_reserve_tokens`` each)
  before it is let in. The same record bounds how many requests one person has running at once. A reservation is
  released when the response ends, and forgotten after ``inflight_ttl_seconds`` if nothing released it. A route whose work
  outlives its response (an agent run) renews it while the work goes on (``renew``, kept up by api/middleware.py), so a
  long run keeps its place and a crashed process still loses it within ``inflight_ttl_seconds``.
* **Redis is slow or gone sometimes, and the limits fail open** (a limiter must not be what takes chat down). So every
  call has a timeout, connections are pooled, and after a failure Redis is not asked again for a few seconds: one
  hung Redis costs one timeout per few seconds per process, not one per request.
* **Budgets live in their own Redis when ``REDIS_STATE_URL`` is set** (see ``Settings.redis_state_url``): a cache
  that evicts under memory pressure must not hold counters.
* **Admission is one Redis operation.** A Lua script reads the spent budget, drops expired leases, checks the token and
  concurrency capacity, and adds the new lease without another client interleaving. Under contention it therefore fills
  every available slot without ever admitting past the configured limit.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from ai_engineer_lab.api.guardrail_metrics import (
    LIMITER_BREAKER_OPEN,
    LIMITER_FAIL_OPEN,
    LIMITER_REDIS_SECONDS,
    PROVIDER_UTILIZATION,
)
from ai_engineer_lab.clients import redis_state as _redis_state
from ai_engineer_lab.clients.redis_state import (
    MAX_CONNECTIONS as _MAX_CONNECTIONS,  # noqa: F401
)
from ai_engineer_lab.clients.redis_state import (
    RedisHealth as _Health,
)
from ai_engineer_lab.clients.redis_state import (
    RedisUnavailable,  # noqa: F401
)
from ai_engineer_lab.clients.redis_state import (
    is_unreachable as _unreachable,  # noqa: F401
)
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.persistence.usage_ledger import UsageEvent, record_usage

_KEY_TTL_SECONDS = 172_800  # 2 days — outlives the day the key is for, then irrelevant
BUSY_RETRY_SECONDS = 5  # what a refusal caused by requests still running tells the client to wait
_PING_AFTER_SECONDS = 2.0  # a connection that answered this recently is not pinged again

# Redis runs a script without interleaving commands from another client. Keep the spent-budget read in the same script as
# the lease decision: an answer recording its usage and a new request being admitted then have a definite order too. This
# stack uses a single Redis instance; a future Redis Cluster deployment must put both keys in one hash slot.
_ADMIT_SCRIPT = """
-- atomic inflight admission v1
local inflight_key = KEYS[1]
local usage_key = KEYS[2]
local token = ARGV[1]
local now = tonumber(ARGV[2])
local deadline = tonumber(ARGV[3])
local key_ttl = tonumber(ARGV[4])
local max_concurrent = tonumber(ARGV[5])
local reserve_tokens = tonumber(ARGV[6])
local budget_limit = tonumber(ARGV[7])

local used = 0
-- A negative limit means this scope has only a concurrency cap. Zero remains a real user budget, matching the existing
-- per-user behavior; organization quotas pass -1 when their token limit is disabled.
if budget_limit >= 0 then
    used = tonumber(redis.call('GET', usage_key) or '0')
    if used >= budget_limit then
        return {0, used, 0, 3}
    end
end

redis.call('ZREMRANGEBYSCORE', inflight_key, '-inf', now)
local active = redis.call('ZCARD', inflight_key)

-- Server-generated tokens are unique. Treat a retry with the same token as the existing implementation did, though:
-- refresh that member and judge it against the number of *other* requests rather than counting it twice.
local others = active
if redis.call('ZSCORE', inflight_key, token) then
    others = math.max(active - 1, 0)
end

if max_concurrent > 0 and others >= max_concurrent then
    return {0, used, others, 1}
end
if budget_limit >= 0 and reserve_tokens > 0 and used + (others * reserve_tokens) >= budget_limit then
    return {0, used, others, 2}
end

redis.call('ZADD', inflight_key, deadline, token)
redis.call('EXPIRE', inflight_key, key_ttl)
return {1, used, others, 0}
"""

_ADMISSION_REASONS = {1: "concurrent", 2: "reserved", 3: "exhausted"}

logger = logging.getLogger(__name__)


class RedisLike(Protocol):
    """Subset of redis-py's synchronous API used by the budget tracker."""

    def get(self, key: str) -> Any: ...

    def incrby(self, key: str, amount: int) -> int: ...

    def expire(self, key: str, seconds: int) -> Any: ...

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any: ...

    def zadd(self, key: str, mapping: dict[str, float], **options: Any) -> Any: ...

    def zrem(self, key: str, *members: str) -> Any: ...

    def zcard(self, key: str) -> int: ...

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> Any: ...

    def exists(self, key: str) -> int: ...

    def delete(self, key: str) -> int: ...

    def zscore(self, key: str, member: str) -> Any: ...

    def zremrangebyscore(self, key: str, minimum: Any, maximum: Any) -> Any: ...


def _daily_key(user_id: str, day: date | None = None) -> str:
    return f"budget:{user_id}:{(day or datetime.now(UTC).date()).isoformat()}"


def _tenant_tokens_key(tenant_id: str, day: date | None = None) -> str:
    return f"quota:tenant:{tenant_id}:tokens:{(day or datetime.now(UTC).date()).isoformat()}"


def _tenant_rate_key(tenant_id: str, minute: int) -> str:
    return f"quota:tenant:{tenant_id}:rpm:{minute}"


def _tenant_minute_tokens_key(tenant_id: str, minute: int) -> str:
    return f"quota:tenant:{tenant_id}:tpm:{minute}"


def _provider_key(endpoint: str, kind: str, minute: int) -> str:
    """One model's count for one minute. kind: rpm (requests), in (input tokens), out (output tokens), tok (all tokens)."""
    return f"quota:provider:{endpoint}:{kind}:{minute}"


def _user_inflight_key(user_id: str) -> str:
    return f"inflight:user:{user_id}"


def _tenant_inflight_key(tenant_id: str) -> str:
    return f"inflight:tenant:{tenant_id}"


def _seconds_until_midnight_utc() -> int:
    now = datetime.now(UTC)
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    return int((tomorrow - now).total_seconds())


@dataclass(frozen=True)
class BudgetDecision:
    """Result of a pre-flight budget check.

    ``reason`` says why a request was refused: ``exhausted`` (the day's budget is spent), ``reserved`` (what is left is
    spoken for by requests still running) or ``concurrent`` (the person already has as many running as allowed). The
    last two clear in seconds, so ``retry_after_seconds`` is short for them.
    """

    allowed: bool
    tokens_used_today: int
    daily_limit: int
    retry_after_seconds: int
    reason: str = "exhausted"


@dataclass(frozen=True)
class QuotaDecision:
    """Result of an organization-level check (tokens per day, requests per minute, or requests running at once).

    ``reason`` says why a request was refused: ``exhausted`` (the day's quota is spent), ``reserved`` (what is left is spoken
    for by requests still running) or ``concurrent`` (the organization already has as many running as it may, ``used`` of
    ``limit``). The last two clear in seconds.
    """

    allowed: bool
    used: int
    limit: int
    retry_after_seconds: int
    reason: str = "exhausted"


@dataclass(frozen=True)
class ProviderDecision:
    """A model call refused because one of its provider's per-minute figures is used up (``scope``: rpm, tpm, input_tpm,
    output_tpm)."""

    scope: str
    used: int
    limit: int
    retry_after_seconds: int


# ── how close each provider figure is to its limit ───────────────────────────
#
# ``limiter_provider_utilization_ratio{model,scope}`` is this minute's count over the figure set on the endpoint (1 = a call is
# refused). The counts live in Redis; what is shown is the highest this process saw in the current minute, noted from reads and
# writes it makes anyway, so neither a call nor a scrape costs a Redis call for it. A process that has seen nothing in the
# current minute shows 0 for it, and so does every new minute (the count restarts). The replicas share one count, so the one
# that served a call shows it: read it as ``max by (model, scope)``.
# (model, scope) -> (minute, used, figure)
_utilization: dict[tuple[str, str], tuple[int, int, int]] = {}
_utilization_lock = threading.Lock()

# The kinds of count ``record_provider_usage`` writes (``_provider_key``) and the figure each is held against.
_FIGURE_OF_KIND = {"in": "input_tpm", "out": "output_tpm", "tok": "tpm"}


def _observe_provider(model: str, scope: str, minute: int, used: int, figure: int) -> None:
    """Note that ``scope``'s count for ``model`` was ``used`` against ``figure`` in ``minute``. A figure of 0 is not
    enforced and is not shown. Never raises: a gauge must not be what fails a call."""
    if figure <= 0:
        return
    try:
        key = (model, scope)
        with _utilization_lock:
            seen = _utilization.get(key)
            if seen is not None and seen[0] > minute:
                return  # a call that took long to get here, from a minute that is already over
            if seen is not None and seen[0] == minute:
                # the peak of the minute, whatever order the calls arrived in
                used = max(used, seen[1])
            _utilization[key] = (minute, used, figure)
        if seen is None:
            PROVIDER_UTILIZATION.labels(model, scope).set_function(
                lambda: _provider_utilization(model, scope)
            )
    except Exception:  # pragma: no cover - defensive
        logger.debug("provider utilization for %s/%s not noted", model, scope, exc_info=True)


def _provider_utilization(model: str, scope: str) -> float:
    """What the gauge reports for one series: the peak noted in the current minute, else 0."""
    with _utilization_lock:
        seen = _utilization.get((model, scope))
    if seen is None:
        return 0.0
    minute, used, figure = seen
    if minute != int(datetime.now(UTC).timestamp() // 60):
        return 0.0
    return used / figure


class TokenBudgetTracker:
    """Wraps a Redis-compatible client to enforce a per-user daily token budget.

    ``reserve_tokens`` and ``max_concurrent`` are what ``admit`` adds to the plain check; at 0 (the defaults) it is the
    plain check.
    """

    def __init__(
        self,
        backend: RedisLike,
        *,
        daily_limit: int,
        reserve_tokens: int = 0,
        max_concurrent: int = 0,
        inflight_ttl_seconds: int = 300,
    ) -> None:
        self._backend = backend
        self._daily_limit = daily_limit
        self._reserve_tokens = reserve_tokens
        self._max_concurrent = max_concurrent
        self._inflight_ttl = inflight_ttl_seconds

    def is_over_budget(self, user_id: str) -> BudgetDecision:
        """Read only: has the user spent today's budget? Says nothing of requests still running."""
        used = int(self._backend.get(_daily_key(user_id)) or 0)
        over = used >= self._daily_limit
        return BudgetDecision(
            allowed=not over,
            tokens_used_today=used,
            daily_limit=self._daily_limit,
            retry_after_seconds=_seconds_until_midnight_utc() if over else 0,
        )

    def record_usage(self, user_id: str, tokens: int) -> int:
        key = _daily_key(user_id)
        used_after = self._backend.incrby(key, tokens)
        self._backend.expire(key, _KEY_TTL_SECONDS)
        return used_after

    def usage_today(self, user_id: str) -> int:
        return int(self._backend.get(_daily_key(user_id)) or 0)

    # ── requests that are running ────────────────────────────────────────────

    def _reserve(
        self,
        key: str,
        usage_key: str,
        token: str,
        *,
        budget_limit: int,
        max_concurrent: int,
    ) -> tuple[bool, int, int, str | None]:
        """Atomically check capacity and, when allowed, record ``token`` as running.

        Returns ``(allowed, used, others, reason)``. Redis performs the usage read, expired-lease cleanup, capacity checks,
        and insert as one script, so competing replicas cannot both consume one slot or both reject it after temporarily
        inserting themselves.
        """
        now = time.time()
        result = self._backend.eval(
            _ADMIT_SCRIPT,
            2,
            key,
            usage_key,
            token,
            now,
            now + self._inflight_ttl,
            self._inflight_ttl * 2,
            max_concurrent,
            self._reserve_tokens,
            budget_limit,
        )
        allowed, used, others, reason_code = (int(value) for value in result)
        return bool(allowed), used, others, _ADMISSION_REASONS.get(reason_code)

    def _unreserve(self, key: str, token: str) -> None:
        self._backend.zrem(key, token)

    def renew(self, user_id: str, token: str, tenant_id: str | None = None) -> tuple[int, int]:
        """Push this request's expiry forward by a full ``inflight_ttl_seconds``, so a request that really is still running keeps
        its place past the time it was first given (``_reserve``). Returns ``(extended, asked)``: of the ``asked`` places (the
        person's, and the organization's when ``tenant_id`` is given) how many were still there to extend.

        A place that is gone is **not** put back (``ZADD XX`` updates only a member that exists, and Redis decides that in the
        same command that writes): it was given back, or it expired and a later admission dropped it, and whatever was admitted
        since was admitted without it counting. Putting it back would add a running request that no admission checked against
        a cap. A place that has passed its time but has not been dropped yet is extended: nobody has acted on its absence, and
        the request it stands for is still running. It is counted, though (``lease_late``, per place): its renewals missed a
        whole lease, a Redis that was away for that long or a thread that was starved, and only luck (no admission in the gap)
        kept the place from being dropped.
        """
        now = time.time()
        deadline = now + self._inflight_ttl
        keys = [_user_inflight_key(user_id)]
        if tenant_id:
            keys.append(_tenant_inflight_key(tenant_id))
        return sum(self._extend(key, token, now, deadline) for key in keys), len(keys)

    def _extend(self, key: str, token: str, now: float, deadline: float) -> bool:
        # Where its time stands now: read only to tell a late renewal from an on-time one.
        seen = self._backend.zscore(key, token)
        if seen is None:
            return False
        # CH counts a member as changed when its score moved. 0 then means the member was dropped since the read, or its score
        # did not move (renewed twice in the same instant): only in that case is the member asked for again.
        moved = self._backend.zadd(key, {token: deadline}, xx=True, ch=True)
        if not moved and self._backend.zscore(key, token) is None:
            return False
        self._backend.expire(key, self._inflight_ttl * 2)
        if float(seen) <= now:
            LIMITER_FAIL_OPEN.labels("lease_late").inc()
            logger.warning(
                "reservation %s was renewed %.0fs after its time had passed: renewals were missed for a whole lease",
                token,
                now - float(seen),
            )
        return True

    def admit(self, user_id: str, token: str) -> BudgetDecision:
        """Let a request in, or refuse it, and if let in, record it as running until ``release(user_id, token)``.

        ``token`` must be unique to the request and made by the server: a client-chosen one (the request id header
        can be) would let a person send many requests under one token and be counted as one.

        A request that finds nothing else running is judged exactly as ``is_over_budget`` judges it, so one request at a
        time behaves as it always did. Beside running requests it is also refused when the budget left would be spent
        by them (each assumed to cost ``reserve_tokens``), or when the person already has ``max_concurrent`` running.
        The request that crosses the token line is still let through and finishes, as before: this is a soft limit. The
        spent-budget read and the lease decision are one Redis script, so simultaneous requests fill the available capacity
        without exceeding it or conservatively rejecting every contender.
        """
        key = _user_inflight_key(user_id)
        allowed, used, _, reason = self._reserve(
            key,
            _daily_key(user_id),
            token,
            budget_limit=self._daily_limit,
            max_concurrent=self._max_concurrent,
        )
        if allowed:
            return BudgetDecision(True, used, self._daily_limit, 0)
        retry = _seconds_until_midnight_utc() if reason == "exhausted" else BUSY_RETRY_SECONDS
        return BudgetDecision(False, used, self._daily_limit, retry, reason or "exhausted")

    def admit_tenant(
        self, tenant_id: str, token: str, *, token_limit: int = 0, max_concurrent: int = 0
    ) -> QuotaDecision:
        """``admit`` for an organization: its daily token quota (``token_limit``) and how many requests its people may have
        running at once (``max_concurrent``). Either at 0 is off; with both off nothing is recorded and the request is let in.

        The people of one organization share one record of what is running (``inflight:tenant:<id>``, in the one Redis every
        API replica uses), so the cap holds across replicas and across every route that calls a model. The check and insert
        are atomic like ``admit``: requests arriving together consume the available places one at a time, and a request that
        crosses the token line still finishes (a soft limit). A cap bounds how much of the shared capacity one organization
        can hold; it does not reserve any for another.
        """
        if not token_limit and not max_concurrent:
            return QuotaDecision(True, 0, 0, 0)
        key = _tenant_inflight_key(tenant_id)
        allowed, used, others, reason = self._reserve(
            key,
            _tenant_tokens_key(tenant_id),
            token,
            budget_limit=token_limit if token_limit else -1,
            max_concurrent=max_concurrent,
        )
        if not allowed:
            if reason == "concurrent":
                return QuotaDecision(False, others, max_concurrent, BUSY_RETRY_SECONDS, reason)
            retry = _seconds_until_midnight_utc() if reason == "exhausted" else BUSY_RETRY_SECONDS
            return QuotaDecision(False, used, token_limit, retry, reason or "exhausted")
        return QuotaDecision(True, used, token_limit, 0)

    def admit_tenant_tokens(self, tenant_id: str, limit: int, token: str) -> QuotaDecision:
        """``admit_tenant`` for the organization's daily token quota alone (``limit`` 0 is never asked about)."""
        return self.admit_tenant(tenant_id, token, token_limit=limit)

    def release(self, user_id: str, token: str, tenant_id: str | None = None) -> None:
        """The request is over (answered, failed or abandoned): it no longer counts as running."""
        self._unreserve(_user_inflight_key(user_id), token)
        if tenant_id:
            self._unreserve(_tenant_inflight_key(tenant_id), token)

    # ── organization quotas ──────────────────────────────────────────────────

    def tenant_usage_today(self, tenant_id: str) -> int:
        return int(self._backend.get(_tenant_tokens_key(tenant_id)) or 0)

    def record_tenant_usage(self, tenant_id: str, tokens: int) -> int:
        key = _tenant_tokens_key(tenant_id)
        used_after = self._backend.incrby(key, tokens)
        self._backend.expire(key, _KEY_TTL_SECONDS)
        # The same tokens in this minute's window, which the organization's tokens-per-minute limit reads.
        minute_key = _tenant_minute_tokens_key(tenant_id, int(datetime.now(UTC).timestamp() // 60))
        self._backend.incrby(minute_key, tokens)
        self._backend.expire(minute_key, 120)
        return used_after

    def tenant_minute_tokens(self, tenant_id: str) -> tuple[int, int]:
        """``(tokens spent in this minute, seconds until the minute ends)``: a fixed one-minute window, so up to twice a
        limit can pass across a boundary, and a single request can overshoot by its own size."""
        now = datetime.now(UTC)
        used = int(
            self._backend.get(_tenant_minute_tokens_key(tenant_id, int(now.timestamp() // 60))) or 0
        )
        return used, 60 - now.second

    def check_tenant_tokens(self, tenant_id: str, limit: int) -> QuotaDecision:
        """Has the organization spent today's token quota? (Read only; ``limit`` 0 is never asked about.)"""
        used = self.tenant_usage_today(tenant_id)
        over = used >= limit
        return QuotaDecision(not over, used, limit, _seconds_until_midnight_utc() if over else 0)

    def hit_tenant_rate(self, tenant_id: str, limit: int) -> QuotaDecision:
        """Count one request in this minute's window; refuse it when the window already holds ``limit``.

        A fixed window: up to twice the limit can pass across a minute boundary. A refused request is counted too,
        so a client that keeps hammering stays refused until the minute ends.
        """
        now = datetime.now(UTC)
        key = _tenant_rate_key(tenant_id, int(now.timestamp() // 60))
        used = self._backend.incrby(key, 1)
        self._backend.expire(key, 120)
        over = used > limit
        return QuotaDecision(not over, used, limit, 60 - now.second if over else 0)

    # ── a model's provider limits (every organization together) ──────────────

    def provider_denial(
        self, endpoint: str, *, rpm: int = 0, tpm: int = 0, input_tpm: int = 0, output_tpm: int = 0
    ) -> ProviderDecision | None:
        """``None`` when a call to ``endpoint`` may go on (and it is now counted as one request), else why not.

        The token figures are read (they are spent when an answer ends, ``record_provider_usage``), so a burst can pass
        them by what is in flight: the margin under the provider's figure has to cover that. The request count is
        incremented first and put back when it is over, so a refused call, which never reaches the provider, is not counted
        and a client that keeps retrying does not hold the count up. A fixed one-minute window, like the organization's.
        """
        now = datetime.now(UTC)
        minute = int(now.timestamp() // 60)
        retry = 60 - now.second
        for scope, kind, limit in (
            ("input_tpm", "in", input_tpm),
            ("output_tpm", "out", output_tpm),
            ("tpm", "tok", tpm),
        ):
            if limit:
                used = int(self._backend.get(_provider_key(endpoint, kind, minute)) or 0)
                _observe_provider(endpoint, scope, minute, used, limit)
                if used >= limit:
                    return ProviderDecision(scope, used, limit, retry)
        if rpm:
            key = _provider_key(endpoint, "rpm", minute)
            used = self._backend.incrby(key, 1)
            self._backend.expire(key, 120)
            # a call that is over is put back below, so it is not counted past the figure
            _observe_provider(endpoint, "rpm", minute, min(used, rpm), rpm)
            if used > rpm:
                self._backend.incrby(key, -1)
                return ProviderDecision("rpm", used - 1, rpm, retry)
        return None

    def record_provider_usage(
        self,
        endpoint: str,
        *,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        estimated_tokens: int = 0,
        figures: Mapping[str, int] | None = None,
    ) -> None:
        """Count what an answer spent against its model's provider figures, in the minute it ended.

        Tokens that are only an estimate (the provider gave no split) are added to the output count as well as the total:
        output is the tight figure (Anthropic's is a sixth of its input's), so an estimate errs toward refusing early.

        ``figures`` is the endpoint's own (``input_tpm``, ``output_tpm``, ``tpm``): given, the count just written is also
        noted against them for ``limiter_provider_utilization_ratio``, at no extra Redis call."""
        minute = int(datetime.now(UTC).timestamp() // 60)
        for kind, amount in (
            ("in", input_tokens),
            ("out", output_tokens + estimated_tokens),
            ("tok", total_tokens),
        ):
            if amount > 0:
                key = _provider_key(endpoint, kind, minute)
                count = self._backend.incrby(key, amount)
                self._backend.expire(key, 120)
                if figures:
                    scope = _FIGURE_OF_KIND[kind]
                    _observe_provider(endpoint, scope, minute, count, figures.get(scope, 0))


# ── the connection ───────────────────────────────────────────────────────────


def _observe_redis_call(outcome: str, elapsed: float) -> None:
    LIMITER_REDIS_SECONDS.labels(outcome).observe(elapsed)


class _Guarded(_redis_state.GuardedRedis):
    """Compat wrapper defaulting ``on_call`` to Prometheus ``LIMITER_REDIS_SECONDS``."""

    def __init__(
        self,
        client: Any,
        health: _Health,
        retry_seconds: float,
        *,
        on_call: Any = _observe_redis_call,
    ) -> None:
        super().__init__(client, health, retry_seconds, on_call=on_call)


_endpoints = _redis_state._endpoints
_endpoint = _redis_state.endpoint


def _breaker_open() -> int:
    return _redis_state.any_breaker_open()


LIMITER_BREAKER_OPEN.set_function(_breaker_open)


def state_redis() -> _redis_state.GuardedRedis:
    """The state Redis on the shared pool, with its health record (what the limiter uses). Raises ``RedisUnavailable`` straight
    away while it is being left alone after a failure, so a caller that can do without it does not wait."""
    settings = get_settings()
    return _redis_state.state_redis(
        redis_url=settings.redis_state_url or settings.redis_url,
        timeout_seconds=settings.redis_timeout_seconds,
        retry_seconds=settings.redis_retry_seconds,
        on_call=_observe_redis_call,
    )


@contextmanager
def redis_token_budget_tracker(
    redis_url: str | None = None,
    *,
    daily_limit: int | None = None,
) -> Iterator[TokenBudgetTracker]:
    """A token budget tracker on the shared connection pool, using project settings.

    Raises when Redis cannot be reached (a ``RedisUnavailable`` straight away while it is being left alone after a
    failure), so a caller can fail open without waiting.
    """
    try:
        import redis  # noqa: F401
    except ImportError as error:  # pragma: no cover - exercised after dependency installation
        raise RuntimeError("Install the 'redis' package to use the token budget tracker") from error

    settings = get_settings()
    client, health = _redis_state.endpoint(
        redis_url or settings.redis_state_url or settings.redis_url, settings.redis_timeout_seconds
    )
    health.check()
    guarded = _Guarded(client, health, settings.redis_retry_seconds, on_call=_observe_redis_call)
    if not health.answered_within(_PING_AFTER_SECONDS):
        guarded.ping()  # fail fast, before the request does any work that needs Redis
    yield TokenBudgetTracker(
        guarded,
        daily_limit=settings.daily_token_budget if daily_limit is None else daily_limit,
        reserve_tokens=settings.budget_reserve_tokens,
        max_concurrent=settings.user_max_concurrent_requests,
        inflight_ttl_seconds=settings.inflight_ttl_seconds,
    )


def log_usage_event(user_id: str, tokens: int, request_id: str) -> None:
    """Best-effort usage log to an optional Postgres table.

    Never raises: this is purely for historical reporting, and a missing or
    unreachable table must never take down the request it's logging.
    """
    try:
        import psycopg

        with psycopg.connect(get_settings().postgres_tracking_uri) as connection:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS api_usage (
                        id SERIAL PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        tokens INTEGER NOT NULL,
                        request_id TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
                cur.execute(
                    "INSERT INTO api_usage (user_id, tokens, request_id) VALUES (%s, %s, %s)",
                    (user_id, tokens, request_id),
                )
            connection.commit()
    except Exception as exc:
        logger.warning("skipping optional usage log for request %s: %s", request_id, exc)


def _record_provider_usage(
    tracker: TokenBudgetTracker, usage: Sequence[UsageEvent] | None, request_id: str
) -> None:
    """Count the answer's tokens against the provider figures of each model it used (only a model that has figures). The
    events are the ones the usage ledger is written from, so a request with no organization has none and is not counted.
    Never raises."""
    if not usage:
        return
    limited = {
        e.name: e
        for e in getattr(get_settings(), "llm_gateway_endpoints", None) or ()
        if e.has_limits
    }
    for event in usage:
        endpoint = limited.get(event.model)
        if endpoint is None:
            continue
        try:
            tracker.record_provider_usage(
                event.model,
                input_tokens=event.input_tokens,
                output_tokens=event.output_tokens,
                total_tokens=event.total_tokens,
                estimated_tokens=event.estimated_tokens,
                figures={
                    "input_tpm": endpoint.input_tpm,
                    "output_tpm": endpoint.output_tpm,
                    "tpm": endpoint.tpm,
                },
            )
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("provider_record").inc()
            logger.warning(
                "could not count %s's tokens for request %s: %s", event.model, request_id, exc
            )


def record_tokens(
    tracker: TokenBudgetTracker | None,
    user_id: str,
    tokens: int,
    request_id: str,
    tenant_id: str | None = None,
    usage: Sequence[UsageEvent] | None = None,
) -> None:
    """Spend ``tokens`` of the user's daily budget (and the organization's quota) and log the event. Never raises.

    Called after the answer exists, so a Redis hiccup must not turn a finished answer into an
    error. ``tracker`` is None when Redis was unreachable at the start of the request.

    ``usage`` is the same spend by model, for the usage ledger (persistence/usage_ledger.py): the report, where the
    Redis counters above are the limit. Callers that pass none are simply not in the report.
    """
    if tokens <= 0:
        return
    if tracker is not None:
        try:
            tracker.record_usage(user_id, tokens)
            if tenant_id:
                tracker.record_tenant_usage(tenant_id, tokens)
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("record").inc()
            logger.warning("could not record %d tokens for request %s: %s", tokens, request_id, exc)
        _record_provider_usage(tracker, usage, request_id)
    log_usage_event(user_id, tokens, request_id)
    if usage:
        record_usage(usage, request_id=request_id)
