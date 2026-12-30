"""Counters for the live guardrails and the per-organization quotas.

Lives under ``core/`` (depending only on ``prometheus_client``) so ``clients/``,
``api/``, middleware, and quota code can all record metrics without upward imports.
Label values come from short fixed lists, never from user input, so the series count
stays bounded.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# stage: input | history | output | web_answer.  category: prompt_injection, violence, self_harm, illegal_activity, hate_speech,
# pii.  action: blocked (request refused), withheld (answer replaced), redacted (PII removed from an answer),
# monitored (found, but GUARDRAILS_MODE=monitor so nothing changed), flagged (an answer already streamed).
GUARDRAIL_EVENTS = Counter(
    "chat_guardrail_events_total",
    "What the live guardrails found and what they did about it.",
    ["stage", "category", "action"],
)

SWITCH_CHANGES = Counter(
    "switch_changes_total", "Times an operator switched a feature off or on at run time.", ["switch", "state"]
)
WEB_LINKS_REMOVED = Counter(
    "web_search_links_removed_total",
    "Links taken out of a web-searched answer because they pointed at a site the search did not return.",
    ["source"],
)
WEB_SEARCH_CALLS = Counter(
    "web_search_calls_total", "Web search calls, by where they came from and how they ended.", ["source", "model", "outcome"]
)
WEB_SEARCHES = Counter("web_searches_total", "Searches the model providers ran (and bill).", ["source", "model"])
WEB_SEARCH_SOURCES = Counter("web_search_sources_total", "Pages cited by web-searched answers.", ["source", "model"])

QUOTA_DENIED = Counter(
    "chat_quota_denied_total",
    "Requests refused with 429 because a daily budget or a rate limit was used up.",
    ["scope"],
)

LIMITER_FAIL_OPEN = Counter(
    "limiter_fail_open_total",
    "Requests that went on with a limit skipped or not counted because Redis could not be used.",
    ["stage"],
)

LIMITER_REDIS_SECONDS = Histogram(
    "limiter_redis_seconds",
    "How long one Redis call of the limiter took.",
    ["outcome"],
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)

LIMITER_BREAKER_OPEN = Gauge(
    "limiter_breaker_open",
    "1 while this process is leaving the limiter's Redis alone after a failure.",
)

PROVIDER_UTILIZATION = Gauge(
    "limiter_provider_utilization_ratio",
    "This minute's count of a model's provider figure over the figure set for it (1 = at the limit).",
    ["model", "scope"],
)

PROVIDER_PROBLEMS = Counter(
    "provider_problems_total",
    "Model calls that failed because the provider was busy or not answering, by kind.",
    ["kind"],
)

PROVIDER_CALLS = Counter(
    "provider_calls_total",
    "Model calls the app made (each may be sent more than once, see provider_attempts_total), by model.",
    ["model"],
)
PROVIDER_ATTEMPTS = Counter(
    "provider_attempts_total",
    "Requests the model client really sent to the gateway, retries included, by model and how each ended.",
    ["model", "outcome"],
)
PROVIDER_ATTEMPT_SECONDS = Histogram(
    "provider_attempt_seconds",
    "How long one attempt took to get its answer started (or to fail), by model.",
    ["model"],
    buckets=(0.25, 0.5, 1, 2, 5, 10, 20, 40, 60, 90, 120, 180, 300),
)

PROVIDER_BREAKER_OPEN = Gauge(
    "provider_breaker_open",
    "1 while this process is leaving a model alone after it failed several calls in a row.",
    ["model"],
)
PROVIDER_BREAKER_OPENED = Counter(
    "provider_breaker_opened_total",
    "Times a model's breaker opened in this process.",
    ["model"],
)
AGENT_RUN_CANCELLED = Counter(
    "agent_run_cancelled_total",
    "Agent runs that stopped before their next step because their person told them to (core/cancellation.py).",
)
AGENT_RUN_DEADLINE = Counter(
    "agent_run_deadline_exceeded_total",
    "Agent runs stopped because they used up the time one run has in all (AGENT_RUN_DEADLINE_SECONDS, core/deadline.py).",
)
