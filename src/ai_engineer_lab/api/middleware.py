"""Request IDs, structured logging, and per-user rate limiting.

Both are Starlette ``BaseHTTPMiddleware`` subclasses, wired onto the app in
``src/ai_engineer_lab/api/main.py``. Neither one logs/enforces ``/chat`` at the generic
``call_next()`` boundary — see ``src/ai_engineer_lab/api/routes.py``'s ``_stream_chat`` docstring
for why: a ``StreamingResponse``'s body isn't actually consumed until after
``call_next`` returns, so timing/token data here would be measuring the wrong
thing for that endpoint. This middleware still assigns the request_id/user_id
that ``_stream_chat`` reads back out, and still does the pre-flight budget
*check* (denying before a gateway call is ever made) — just not the post-hoc
recording. What it does do at the end of the response is let go of the request's
reservation (``rate_limit.py``: a request that is running counts against the
budget of the ones that arrive beside it), which needs the real end of the body.
A route whose work goes on after its response has ended (an agent run that the person
stopped, or whose tab they closed, still finishes) takes the reservation over with
``hold_until_run_ends`` and gives it back when the work ends instead.
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any, cast

import anyio
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ai_engineer_lab.api.guardrail_metrics import LIMITER_FAIL_OPEN, QUOTA_DENIED
from ai_engineer_lab.api.paths import UNLOGGED_PATHS
from ai_engineer_lab.api.rate_limit import BudgetDecision, QuotaDecision, redis_token_budget_tracker
from ai_engineer_lab.authz.principal import DEV_USER_ID
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.logging_config import log_request

logger = logging.getLogger(__name__)

# Every route a signed-in user can use to make the model spend tokens. /eval/* is left out on
# purpose: it is admin-only batch work, one request at a time at the gateway, and the judge does not
# report token counts. A new model-calling route must be added here, or it is not budgeted at all:
# tests/unit/test_token_budget_routes.py finds the routes from the app itself and fails if one is missing.
RATE_LIMITED_PATHS = {"/chat", "/chat/agent", "/chat/agent/stream", "/prompt-lab/run", "/rag/query"}

# Re-exported from api/paths.py so existing callers importing it from middleware keep working.
__all__ = [
    "RATE_LIMITED_PATHS",
    "UNLOGGED_PATHS",
    "RateLimitMiddleware",
    "RequestContextMiddleware",
    "Reservation",
    "hold_until_run_ends",
    "resolve_request_id",
]

# A gateway-issued request id is honoured only when it is a plain token of a
# sane length; anything else (spaces, newlines, huge values) is replaced, so a
# client can never inject log lines or oversized values through this header.
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,64}")


def resolve_request_id(inbound: str | None) -> str:
    if inbound and _REQUEST_ID_PATTERN.fullmatch(inbound):
        return inbound
    return str(uuid.uuid4())


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns request_id/user_id and logs every non-streaming response."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = resolve_request_id(request.headers.get("X-Request-Id"))
        request.state.request_id = request_id
        if not hasattr(request.state, "auth_user"):
            # Identity never comes from a client-supplied header (X-User-Id is
            # ignored). Without a verified session the only caller is the
            # local development principal, or an unauthenticated one.
            request.state.user_id = "anonymous" if get_settings().auth_enabled else DEV_USER_ID

        start = time.perf_counter()
        response = await call_next(request)
        latency_ms = (time.perf_counter() - start) * 1000

        response.headers["X-Request-Id"] = request_id
        instance = get_settings().api_instance_name
        if instance:
            response.headers["X-Served-By"] = instance

        if response.media_type != "text/event-stream" and request.url.path not in UNLOGGED_PATHS:
            log_request(
                request_id=request_id,
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                latency_ms=latency_ms,
                tokens=getattr(request.state, "tokens", 0),
                user_id=request.state.user_id,
            )

        return response


# A place that is being kept alive (below) is renewed this many times in one ``INFLIGHT_TTL_SECONDS``: with three tries before it
# could lapse, one or two renewals that fail or run late cost nothing.
RENEWALS_PER_TTL = 3
# After a renewal that failed (Redis did not answer) the next try comes this soon, not a whole interval later.
RENEW_RETRY_SECONDS = 5.0


def renew_interval(ttl_seconds: float) -> float:
    """How long a place that is being kept alive waits between renewals."""
    return ttl_seconds / RENEWALS_PER_TTL


class Reservation:
    """The places one admitted request holds while it runs: the person's and the organization's records of what is running
    (``TokenBudgetTracker.admit``), which the requests arriving beside it count against and which the caps are judged by.

    They are given back exactly once, by whoever comes to it first. Normally that is the response ending (``response_over``): a
    response ends when its work does. A route whose work goes on after its response has ended takes them over
    (``defer``, via ``hold_until_run_ends``) and the work gives them back when it is over (``release_after_run``); the response
    ending then leaves them alone.

    Every place has a lease: it is forgotten ``INFLIGHT_TTL_SECONDS`` after it was last written, so that a process killed
    mid-request cannot hold a place for ever. Work that outlives its response can outlive that time too, so the places it took
    over are renewed by a thread of their own (``start_renewing``) for as long as the work runs. That thread depends on nothing
    but the work being alive: not on the client, not on the response, not on the event loop.
    """

    _HELD, _DEFERRED, _RELEASED = "held", "deferred", "released"

    def __init__(self, user_id: str, tenant_id: str | None, token: str) -> None:
        self.user_id, self.tenant_id, self.token = user_id, tenant_id, token
        self._state = self._HELD
        self._lock = threading.Lock()
        # set once the places are given back: the renewal thread ends
        self._stop = threading.Event()
        self._renewer: threading.Thread | None = None

    def defer(self) -> bool:
        """The work outlives the response: it will give the places back. False when they were already given back."""
        with self._lock:
            if self._state != self._HELD:
                return False
            self._state = self._DEFERRED
            return True

    def start_renewing(self, every: float, max_seconds: float | None = None) -> None:
        """Keep the places this reservation took over alive, from a daemon thread of their own, until they are given back
        (``release_after_run``). Does nothing for places that were not taken over or are already given back, and starts at most
        one thread. Never raises into the work: see ``_keep_renewing`` for what a failing Redis does.

        ``max_seconds`` is the longest to keep renewing, counted from now (None or 0: no limit). It is a safety net for a
        renewal that outlives its run: past it the thread stops and the places lapse within one lease like any place."""
        with self._lock:
            if self._state != self._DEFERRED or self._renewer is not None:
                return
            give_up_at = time.monotonic() + max_seconds if max_seconds else None
            renewer = threading.Thread(
                target=self._keep_renewing,
                args=(every, give_up_at),
                name=f"lease-{self.token[:8]}",
                daemon=True,  # a process that is going away is not held up by it, and a dead one renews nothing
            )
            self._renewer = renewer
        renewer.start()

    def _should_stop_renewing(self, give_up_at: float | None) -> bool:
        with self._lock:
            if self._state != self._DEFERRED:
                return True
        if give_up_at is not None and time.monotonic() >= give_up_at:
            LIMITER_FAIL_OPEN.labels("lease_capped").inc()
            logger.warning(
                "reservation %s has run longer than INFLIGHT_MAX_SECONDS: no longer renewed, its places lapse within the lease",
                self.token,
            )
            return True
        return False

    def _keep_renewing(self, every: float, give_up_at: float | None = None) -> None:
        """Renew every ``every`` seconds until the places are given back, there is nothing left to renew, or ``give_up_at``
        (a ``time.monotonic()`` reading; None: never) has passed.

        * Redis did not answer: counted (``renew``), and tried again after ``RENEW_RETRY_SECONDS``; the lease only lapses if
          Redis stays away for a whole ``INFLIGHT_TTL_SECONDS``, which is what happens to any record when Redis is gone.
        * A place that is no longer there (given back or dropped as expired by someone else's admission) is not put back: it is
          counted once (``lease_lost``) because the run is now going on uncounted, and when none is left the thread ends.
        * The run has been going on past the maximum lifetime: counted once (``lease_capped``) and the thread ends. The places
          are not released (the run may still be going, and ``release_after_run`` will still find them); they simply stop being
          renewed, and lapse within one lease of the last renewal.
        """
        wait = every
        failing = False
        lost_reported = False
        while not self._stop.wait(wait):
            if self._should_stop_renewing(give_up_at):
                return
            try:
                extended, asked = _renew_sync(self.user_id, self.tenant_id, self.token)
            except Exception as exc:
                LIMITER_FAIL_OPEN.labels("renew").inc()
                log = logger.debug if failing else logger.warning
                log(
                    "reservation %s not renewed (%s); trying again in %.0fs",
                    self.token,
                    type(exc).__name__,
                    min(every, RENEW_RETRY_SECONDS),
                )
                failing = True
                wait = min(every, RENEW_RETRY_SECONDS)
                continue
            failing = False
            wait = every
            if extended < asked and not lost_reported:
                lost_reported = True
                LIMITER_FAIL_OPEN.labels("lease_lost").inc()
                logger.warning(
                    "reservation %s: %d of %d places were gone before they could be renewed; the run goes on uncounted",
                    self.token,
                    asked - extended,
                    asked,
                )
            if extended == 0:
                return

    def response_over(self) -> bool:
        """True when the response ending should give the places back: nobody has, and no run has taken them over."""
        with self._lock:
            if self._state != self._HELD:
                return False
            self._state = self._RELEASED
            return True

    def release_after_run(self) -> None:
        """For the work that took the places over: give them back now it is over. Meant for that work's own thread (it calls
        Redis, which is synchronous). Does nothing for places it did not take over or has already given back, and never
        raises: a record that could not be released expires by itself."""
        with self._lock:
            if self._state != self._DEFERRED:
                return
            self._state = self._RELEASED
        self._stop.set()  # no more renewals; one already under way cannot bring the places back (ZADD XX)
        try:
            _release_sync(self.user_id, self.tenant_id, self.token)
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("release").inc()
            logger.debug(
                "reservation %s not released (%s); it will expire", self.token, type(exc).__name__
            )


def hold_until_run_ends(
    request: Request, ttl_seconds: float | None = None, max_seconds: float | None = None
) -> Reservation | None:
    """For a route whose work goes on after its response has ended: keep this request's places taken until the work ends, not
    until the client leaves. An agent run is one: the person can press Stop or close the tab and the run still finishes
    (nobody is sent its steps), so counting the request as over at that point would let the same person, or their
    organization, start another beside it and pass the caps.

    ``ttl_seconds`` is the lease (``INFLIGHT_TTL_SECONDS``): given, the places are also renewed for as long as the work runs
    (``Reservation.start_renewing``), so a run that lasts longer than the lease does not lose them. Without it they are held
    but not renewed. ``max_seconds`` (``INFLIGHT_MAX_SECONDS``; None or 0: no limit) is the longest they are renewed in all.

    Returns the reservation to ``release_after_run()`` from the work's own thread, in a ``finally``; None when there is
    nothing to hand over (the request was not limited, or its places were already given back), in which case the work has
    nothing to release. Once this returns a reservation the work MUST reach that ``release_after_run()`` whatever happens
    (it is what ends the renewing); schedule the work straight after, with nothing in between that can fail."""
    reservation = getattr(request.state, "reservation", None)
    if isinstance(reservation, Reservation) and reservation.defer():
        if ttl_seconds:
            reservation.start_renewing(renew_interval(ttl_seconds), max_seconds)
        return reservation
    return None


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Denies the model-calling routes with 429 + Retry-After once a daily budget or a rate limit is used up.

    Two layers: the user's own daily token budget (and how many requests they have running), then the organization's
    quotas (a daily token quota, a requests-per-minute limit and how many requests its people have running at once, all
    off unless configured: ``TENANT_*`` settings).

    A request that is let in is recorded as running until its response has been sent in full, so the requests that arrive
    beside it are judged knowing it is there (``TokenBudgetTracker.admit``). Redis is called off the event loop: its
    client is synchronous, and a slow Redis must not stall every other request in the process.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path not in RATE_LIMITED_PATHS:
            return await call_next(request)

        user_id = getattr(request.state, "user_id", None) or "anonymous"
        tenant_id = getattr(request.state, "tenant_id", None)
        # Made here, never taken from the client: the request id header can be chosen by the caller, and many requests
        # under one id would be counted as one running request.
        token = uuid.uuid4().hex

        try:
            denial = await anyio.to_thread.run_sync(_admit, user_id, tenant_id, token)
        except Exception:
            # Rate-limiter unavailable shouldn't take /chat down entirely —
            # fail open, only the enforcement is degraded (and counted: LimiterFailingOpen).
            LIMITER_FAIL_OPEN.labels("admission").inc()
            return await call_next(request)
        if denial is not None:
            return denial

        # Visible to the route (``request.state`` is the scope's own), which may take the places over: hold_until_run_ends.
        reservation = Reservation(user_id, tenant_id, token)
        request.state.reservation = reservation
        try:
            # BaseHTTPMiddleware wraps downstream responses in a streaming response.
            response = cast(StreamingResponse, await call_next(request))
        except BaseException:
            if reservation.response_over():
                await _release(user_id, tenant_id, token)
            raise
        response.body_iterator = _release_at_the_end(
            response.body_iterator, user_id, tenant_id, token, reservation
        )
        return response


def _admit(user_id: str, tenant_id: str | None, token: str) -> JSONResponse | None:
    """The 429 for a request that may not go on, else None (and the request is now recorded as running)."""
    with redis_token_budget_tracker() as tracker:
        decision = tracker.admit(user_id, token)
        if not decision.allowed:
            return _user_denial(decision)
        if tenant_id:
            try:
                denial = _organization_denial(tracker, tenant_id, token)
            except BaseException:
                # Best-effort release so a partial failure in tenant rate checks doesn't leak the user's lease.
                with contextlib.suppress(Exception):
                    tracker.release(user_id, token, tenant_id)
                raise
            if denial is not None:
                tracker.release(user_id, token, tenant_id)  # refused after all: it is not running
                return denial
    return None


def _release_sync(user_id: str, tenant_id: str | None, token: str) -> None:
    with redis_token_budget_tracker() as tracker:
        tracker.release(user_id, token, tenant_id)


def _renew_sync(user_id: str, tenant_id: str | None, token: str) -> tuple[int, int]:
    """One renewal: ``(places extended, places asked)``. A Redis that does not answer raises, as it does for every limiter call."""
    with redis_token_budget_tracker() as tracker:
        return tracker.renew(user_id, token, tenant_id)


async def _release(user_id: str, tenant_id: str | None, token: str) -> None:
    """Never raises, and runs to the end even when the request was cancelled (a client that went away). If it cannot
    reach Redis the reservation expires by itself (``INFLIGHT_TTL_SECONDS``)."""
    with anyio.CancelScope(shield=True):
        try:
            await anyio.to_thread.run_sync(_release_sync, user_id, tenant_id, token)
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("release").inc()
            logger.debug(
                "reservation %s not released (%s); it will expire", token, type(exc).__name__
            )


async def _release_at_the_end(
    body: AsyncIterable[Any],
    user_id: str,
    tenant_id: str | None,
    token: str,
    reservation: Reservation | None = None,
) -> AsyncIterator[Any]:
    """The response body, unchanged, then (or when the client leaves) the release, unless the route's work outlives its
    response and took the places over (``reservation``): that work gives them back when it ends."""
    try:
        async for chunk in body:
            yield chunk
    finally:
        if reservation is None or reservation.response_over():
            await _release(user_id, tenant_id, token)


def _user_denial(decision: BudgetDecision) -> JSONResponse:
    QUOTA_DENIED.labels(
        {"exhausted": "user", "reserved": "user_reserved", "concurrent": "user_concurrent"}[
            decision.reason
        ]
    ).inc()
    details = {
        "exhausted": "daily token budget exceeded",
        "reserved": "daily token budget is reserved by requests still running",
        "concurrent": "too many requests running at once",
    }
    return JSONResponse(
        status_code=429,
        content={
            "detail": details[decision.reason],
            "daily_limit": decision.daily_limit,
            "tokens_used_today": decision.tokens_used_today,
        },
        headers={"Retry-After": str(decision.retry_after_seconds)},
    )


def _token_quota_denial(tokens: QuotaDecision) -> JSONResponse:
    if tokens.reason == "concurrent":
        QUOTA_DENIED.labels("organization_concurrent").inc()
        return JSONResponse(
            status_code=429,
            content={
                "detail": "organization has too many requests running at once",
                "scope": "organization",
                "max_concurrent_requests": tokens.limit,
            },
            headers={"Retry-After": str(tokens.retry_after_seconds)},
        )
    reserved = tokens.reason == "reserved"
    QUOTA_DENIED.labels("organization_reserved" if reserved else "organization_tokens").inc()
    return JSONResponse(
        status_code=429,
        content={
            "detail": "organization daily token quota is reserved by requests still running"
            if reserved
            else "organization daily token quota exceeded",
            "scope": "organization",
            "daily_limit": tokens.limit,
            "tokens_used_today": tokens.used,
        },
        headers={"Retry-After": str(tokens.retry_after_seconds)},
    )


def _organization_denial(tracker: Any, tenant_id: str, token: str) -> JSONResponse | None:
    """The 429 for an organization that has used up its token quota or its request rate, or that has as many requests
    running as it may, else None."""
    settings = get_settings()
    tokens_limit, rate_limit = settings.quota_for(tenant_id)
    max_concurrent = settings.max_concurrent_for(tenant_id)
    if tokens_limit or max_concurrent:
        tokens: QuotaDecision = tracker.admit_tenant(
            tenant_id, token, token_limit=tokens_limit, max_concurrent=max_concurrent
        )
        if not tokens.allowed:
            return _token_quota_denial(tokens)
    if rate_limit:
        rate = tracker.hit_tenant_rate(tenant_id, rate_limit)
        if not rate.allowed:
            QUOTA_DENIED.labels("organization_rate").inc()
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "organization request rate exceeded",
                    "scope": "organization",
                    "requests_per_minute": rate.limit,
                },
                headers={"Retry-After": str(rate.retry_after_seconds)},
            )
    return None
