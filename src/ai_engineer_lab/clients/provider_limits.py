"""What the model providers allow, and what to say when a model cannot be used right now.

Two halves of one problem: a provider's account has limits (requests, input tokens and output tokens per minute, shared by
every organization that uses this app), and when one is reached, or the provider is not answering, the person must be told
in words they can act on, with a time to try again.

* **Before a call** (``check_provider_limits``): an endpoint that has figures in ``LLM_GATEWAY_ENDPOINTS`` (``rpm``, ``tpm``,
  ``input_tpm``, ``output_tpm``, see ``GatewayEndpoint``) is checked against this minute's count in Redis, and refused with
  ``ProviderBusy`` *before* the provider would refuse it. An endpoint with no figures is never asked about. Like every limiter
  here it fails open: a Redis that does not answer skips the check (and is counted) instead of taking chat down.
* **After a failure** (``provider_problem``): the provider's own 429, a gateway or provider 5xx, a timeout and our own
  ``ProviderBusy`` all become one ``ProviderProblem``: 429 (busy, try again shortly) or 503 (not answering), with a message
  that names no provider and no limit, and a ``Retry-After``.
* **A model that keeps failing** (``ProviderCircuitOpen``, raised by ``clients/provider_health.py``): refused at once, as 503
  "not answering", instead of waiting out another timeout.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from openai import APIConnectionError, InternalServerError, RateLimitError

from ai_engineer_lab.clients.style_call import error_text
from ai_engineer_lab.core.config import GatewayEndpoint
from ai_engineer_lab.core.guardrail_metrics import (
    LIMITER_FAIL_OPEN,
    PROVIDER_PROBLEMS,
    QUOTA_DENIED,
)

logger = logging.getLogger(__name__)

RETRY_DEFAULT_SECONDS = 10  # when the provider did not say how long
# A provider that asks for longer is not made a reason to keep someone waiting for minutes.
RETRY_MAX_SECONDS = 60

BUSY_MESSAGE = "The model is busy right now. Please try again in a few seconds."
UNAVAILABLE_MESSAGE = "The model is not answering right now. Please try again shortly."

# What a gateway that wraps a provider's 429 in a 5xx of its own still says in the text.
_RATE_LIMIT_WORDS = ("rate limit", "rate_limit", "too many requests")


class ProviderBusy(Exception):
    """A call refused here, before it was made, because the provider's per-minute figure for that model is used up.

    The message is for the log; what a person is told is ``BUSY_MESSAGE``."""

    def __init__(self, endpoint: str, scope: str, retry_after: int) -> None:
        super().__init__(f"{endpoint}: this minute's {scope} limit is used up")
        self.endpoint = endpoint
        self.scope = scope
        self.retry_after = max(int(retry_after), 1)


class ProviderCircuitOpen(Exception):
    """A call refused here, before it was made, because that model's breaker is open: it has failed several calls in a row and is
    being left alone for a while (clients/provider_health.py). Like ``ProviderBusy`` nothing was sent and nothing was spent, so a
    job that meets it does not lose an attempt (jobs/errors.py).

    The message is for the log (and never contains the word "temperature", which one caller reads as a reason to try again
    without it); what a person is told is ``UNAVAILABLE_MESSAGE``."""

    def __init__(self, endpoint: str, retry_after: int) -> None:
        super().__init__(
            f"{endpoint}: left alone after repeated failures, open for {retry_after} s more"
        )
        self.endpoint = endpoint
        self.retry_after = min(max(int(retry_after), 1), RETRY_MAX_SECONDS)


class ProviderHTTPError(Exception):
    """A call made over plain HTTP (the gateway's passthrough routes, clients/web_search.py) that the provider or the gateway
    answered with an error status. The OpenAI client raises its own errors for the calls it makes; this is the same thing for the
    calls it does not make, so both are told to the person in the same words."""

    def __init__(self, status_code: int, body: str = "", retry_after: str | None = None) -> None:
        super().__init__(f"HTTP {status_code}: {body[:300]}")
        self.status_code = status_code
        self.body = body
        self.retry_header = retry_after

    @property
    def retry_after(self) -> str | None:
        """Alias matching the constructor argument name (kept alongside ``retry_header``)."""
        return self.retry_header


class ProviderUnreachable(Exception):
    """A call over plain HTTP that got no answer (a timeout, a refused connection)."""

    def __init__(self, message: str = "", *, is_timeout: bool = False) -> None:
        super().__init__(message)
        self.is_timeout = is_timeout


@dataclass(frozen=True)
class ProviderProblem:
    """A model call that cannot be served now, as the person is told."""

    status: int  # 429: busy, try again shortly. 503: not answering.
    message: str
    retry_after: int  # seconds
    kind: str  # limit (refused here), rate_limited (the provider's 429), unavailable, circuit_open (refused here, breaker open)


ProviderLimitChecker = Callable[[GatewayEndpoint], Any]

_limit_checker: ProviderLimitChecker | None = None


def configure_limit_checker(checker: ProviderLimitChecker | None) -> None:
    """Register the per-minute provider limit checker (typically during API startup).

    Passing ``None`` falls back to the lazy ``api.rate_limit`` lookup so standalone workers and
    CLIs that do not boot FastAPI still enforce provider limits.
    """
    global _limit_checker
    _limit_checker = checker


def _default_limit_checker(endpoint: GatewayEndpoint) -> Any:
    from ai_engineer_lab.api.rate_limit import redis_token_budget_tracker

    with redis_token_budget_tracker() as tracker:
        return tracker.provider_denial(
            endpoint.name,
            rpm=endpoint.rpm,
            tpm=endpoint.tpm,
            input_tpm=endpoint.input_tpm,
            output_tpm=endpoint.output_tpm,
        )


def check_provider_limits(
    endpoint: GatewayEndpoint | None, *, checker: ProviderLimitChecker | None = None
) -> None:
    """Raise ``ProviderBusy`` when a call to ``endpoint`` would pass what its provider allows this minute.

    Counts the call as a request when it is let through. ``None``, or an endpoint with no figures, is never checked."""
    if endpoint is None or not endpoint.has_limits:
        return
    active_checker = checker or _limit_checker or _default_limit_checker

    try:
        denial = active_checker(endpoint)
    except Exception as exc:  # Redis hiccup: the call goes on unchecked
        LIMITER_FAIL_OPEN.labels("provider").inc()
        logger.warning("provider limits: %s not checked (%s)", endpoint.name, type(exc).__name__)
        return
    if denial is not None:
        QUOTA_DENIED.labels(f"provider_{denial.scope}").inc()
        logger.warning(
            "provider limits: %s refused, %s %d of %d this minute",
            endpoint.name,
            denial.scope,
            denial.used,
            denial.limit,
        )
        raise ProviderBusy(endpoint.name, denial.scope, denial.retry_after_seconds)


def _retry_after(exc: BaseException) -> int:
    """The provider's ``Retry-After`` (seconds), kept between 1 and ``RETRY_MAX_SECONDS``; a default when it gave none."""
    headers = getattr(getattr(exc, "response", None), "headers", None)
    value = headers.get("retry-after") if headers is not None else getattr(exc, "retry_header", None)
    try:
        parsed = float(value)  # type: ignore[arg-type]
        if not math.isfinite(parsed):
            return RETRY_DEFAULT_SECONDS
        seconds = int(parsed)
    except (TypeError, ValueError, OverflowError):
        return RETRY_DEFAULT_SECONDS
    return min(max(seconds, 1), RETRY_MAX_SECONDS)


def _says_rate_limited(exc: BaseException) -> bool:
    text = error_text(exc)
    return any(word in text for word in _RATE_LIMIT_WORDS)


def describe_provider_error(exc: BaseException) -> ProviderProblem | None:
    """Is ``exc`` a model that is busy or not answering? ``None`` for any other error (a bug, a refused setting, ...)."""
    if isinstance(exc, ProviderBusy):
        return ProviderProblem(429, BUSY_MESSAGE, exc.retry_after, "limit")
    if isinstance(exc, ProviderCircuitOpen):
        return ProviderProblem(503, UNAVAILABLE_MESSAGE, exc.retry_after, "circuit_open")
    if isinstance(exc, ProviderUnreachable):
        return ProviderProblem(503, UNAVAILABLE_MESSAGE, RETRY_DEFAULT_SECONDS, "unavailable")
    if isinstance(exc, ProviderHTTPError):
        if exc.status_code == 429 or (exc.status_code >= 500 and _says_rate_limited(exc)):
            return ProviderProblem(429, BUSY_MESSAGE, _retry_after(exc), "rate_limited")
        if exc.status_code >= 500:  # the provider's or the gateway's own, overloaded (529) included
            return ProviderProblem(503, UNAVAILABLE_MESSAGE, _retry_after(exc), "unavailable")
        return None
    if isinstance(exc, RateLimitError):
        return ProviderProblem(429, BUSY_MESSAGE, _retry_after(exc), "rate_limited")
    if isinstance(exc, APIConnectionError):  # includes a timeout
        return ProviderProblem(503, UNAVAILABLE_MESSAGE, RETRY_DEFAULT_SECONDS, "unavailable")
    # The gateway's or the provider's 5xx, overloaded (529) included.
    if isinstance(exc, InternalServerError):
        if _says_rate_limited(exc):
            return ProviderProblem(429, BUSY_MESSAGE, _retry_after(exc), "rate_limited")
        return ProviderProblem(503, UNAVAILABLE_MESSAGE, _retry_after(exc), "unavailable")
    return None


# Every exception class ``describe_provider_error`` handles, so FastAPI cannot drift out of sync with this module.
PROVIDER_ERRORS: tuple[type[Exception], ...] = (
    ProviderBusy,
    ProviderCircuitOpen,
    ProviderUnreachable,
    ProviderHTTPError,
    RateLimitError,
    APIConnectionError,
    InternalServerError,
)


def provider_problem(exc: BaseException) -> ProviderProblem | None:
    """``describe_provider_error``, and one count of it. Call it once per failed request."""
    problem = describe_provider_error(exc)
    if problem is not None:
        PROVIDER_PROBLEMS.labels(problem.kind).inc()
    return problem
