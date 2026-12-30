"""Prometheus metrics for one API replica: request rate, errors, latency, in-flight.

Prometheus scrapes each replica directly (``api:8001/metrics``, ``api-2:8001/metrics``)
rather than through the gateway, so every series carries its replica. The gateway
blocks ``/metrics`` publicly (docker/apisix/apisix.yaml, ``metrics-blocked``) and the
replicas publish no host port, so only the Compose network can read it.

This is a pure ASGI middleware rather than a ``BaseHTTPMiddleware``. ``/chat`` is a
streaming response whose body is only produced after ``call_next`` returns (see
``src/ai_engineer_lab/api/middleware.py``), so the duration has to be taken from the ASGI ``send`` calls:
it ends when the last body chunk goes out, not when the headers do. A single uvicorn
process serves each replica, so the default registry is enough (no multiprocess mode).

Label values are bounded on purpose: ``route`` is the matched route *template*
(``/documents/{document_id}``), never the raw path, and anything that matches no route
is ``unmatched``, so scanners cannot grow the series count.

Requests turned away by the authentication or token-budget middleware never reach the
router, so FastAPI has not recorded a route for them. Their route is resolved here
against the router instead; otherwise a 429 on ``/chat`` would be indistinguishable from
a scanner's 404.
"""

from __future__ import annotations

import time
from typing import Protocol

from fastapi import APIRouter
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.responses import Response
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ai_engineer_lab.api.paths import UNLOGGED_PATHS

# Chat streams run for minutes and evaluations for up to ten, so the buckets reach
# well past the usual web defaults.
_DURATION_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600)

_KNOWN_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}

UNMATCHED_ROUTE = "unmatched"

REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests handled by this replica.",
    ["method", "route", "status"],
)
DURATION = Histogram(
    "http_request_duration_seconds",
    "Time from request start until the last response byte was sent.",
    ["method", "route"],
    buckets=_DURATION_BUCKETS,
)
IN_PROGRESS = Gauge(
    "http_requests_in_progress",
    "Requests being handled right now (open /chat streams included).",
)

# /chat reports a model failure as an SSE `error` event inside an HTTP 200 (the
# stream has already started), and blocked prompts and cache hits are 200s too, so
# the HTTP metrics above cannot tell a failed chat from a good one. These can.
CHAT_OUTCOMES = Counter(
    "chat_outcomes_total",
    "How each /chat request ended: done (generated), cached, blocked (prompt injection or an unsafe request), error "
    "(failed before any of the answer was sent) or interrupted (the answer broke off after part of it was sent).",
    ["outcome", "model"],
)
CHAT_TOKENS = Counter(
    "chat_estimated_tokens_total",
    "Tokens in /chat question + answer: the model's own total when it reports one, else the "
    "app's estimate (a cache hit is always an estimate). 'generated' counts against the daily "
    "budget; 'cached' is what the cache saved. The name predates the real counts.",
    ["source", "model"],
)

OTHER_MODEL = "other"
# An interrupted answer's tokens were generated (and billed) too: they count against the budget like any other.
_TOKEN_SOURCE = {"done": "generated", "interrupted": "generated", "cached": "cached"}


class _ModelSettings(Protocol):
    """The two settings that decide which model names are legitimate."""

    llm_model: str
    llm_endpoints: list[str]


def record_chat_outcome(
    outcome: str, model: str, settings: _ModelSettings, *, tokens: int = 0
) -> None:
    """Count one finished /chat request.

    ``model`` is client-selectable, and when ``LLM_ENDPOINTS`` is empty any name is
    accepted, so anything that is not a configured model is recorded as ``other``
    to keep the label set bounded. A stream the client abandons mid-way is closed
    rather than finished and is not counted here (it still appears in
    ``http_requests_total`` for ``/chat``).
    """
    label = model if model in {settings.llm_model, *settings.llm_endpoints} else OTHER_MODEL
    CHAT_OUTCOMES.labels(outcome, label).inc()
    source = _TOKEN_SOURCE.get(outcome)
    if source and tokens > 0:
        CHAT_TOKENS.labels(source, label).inc(tokens)


def _match_route(scope: Scope) -> BaseRoute | None:
    """The route the router would pick for a request that never reached it."""
    router = getattr(scope.get("app"), "router", None)
    partial = None
    for candidate in getattr(router, "routes", ()):
        match, _ = candidate.matches(scope)
        if match is Match.FULL:
            return candidate
        if match is Match.PARTIAL and partial is None:
            partial = candidate
    return partial


def _route_template(scope: Scope) -> str:
    route = scope.get("route") or _match_route(scope)
    return getattr(route, "path", None) or UNMATCHED_ROUTE


class MetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Probe and scrape traffic is answered but not measured: a request every
        # couple of seconds per replica would dilute the latency percentiles.
        if scope["type"] != "http" or scope["path"] in UNLOGGED_PATHS:
            await self.app(scope, receive, send)
            return

        method = scope["method"] if scope["method"] in _KNOWN_METHODS else "OTHER"
        # If the app raises before responding, ServerErrorMiddleware sends the 500
        # after this middleware has already unwound, so 500 is recorded here.
        status = 500

        async def send_and_note_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        started = time.perf_counter()
        IN_PROGRESS.inc()
        try:
            await self.app(scope, receive, send_and_note_status)
        finally:
            IN_PROGRESS.dec()
            route = _route_template(scope)
            REQUESTS.labels(method, route, str(status)).inc()
            DURATION.labels(method, route).observe(time.perf_counter() - started)


router = APIRouter()


@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """Prometheus exposition. Unauthenticated: reachable only inside the Compose network."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
