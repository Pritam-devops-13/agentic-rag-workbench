"""Optional Sentry (or GlitchTip) error tracking shared by the API, relay, workers, and watcher.

Disabled cleanly when ``SENTRY_DSN`` is unset. Privacy-by-default via Sentry v3 ``data_collection``
(``user_info=False``, cookies/query params off, ``http_bodies=[]``, ``stack_frame_variables=False``,
gen_ai/mcp/graphql/db/queue payloads off), plus ``before_send`` / ``before_send_span`` scrubbing of
headers, query parameters, bodies, cookies, user PII, and sensitive extra/tag fields.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ai_engineer_lab.core.log_context import current_log_fields

if TYPE_CHECKING:
    from ai_engineer_lab.core.config import Settings

REDACTED = "[Filtered]"

_SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "csrf",
    "api_key",
    "apikey",
    "x-api-key",
    "password",
    "passwd",
    "secret",
    "token",
    "sealed_session",
    "verifier",
    "dsn",
)

_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "code",
        "state",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "code_verifier",
        "api_key",
        "apikey",
        "key",
        "secret",
        "password",
        "signature",
        "sig",
    }
)

_initialized_dsn: str | None = None


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _scrub_mapping(
    data: Mapping[Any, Any], *, extra_keys: frozenset[str] = frozenset()
) -> dict[Any, Any]:
    cleaned: dict[Any, Any] = {}
    for key, value in data.items():
        name = str(key).lower()
        if name in extra_keys or _is_sensitive_key(name):
            cleaned[key] = REDACTED
        else:
            cleaned[key] = _scrub_value(value, extra_keys=extra_keys)
    return cleaned


def _scrub_value(value: Any, *, extra_keys: frozenset[str] = frozenset()) -> Any:
    if isinstance(value, Mapping):
        return _scrub_mapping(value, extra_keys=extra_keys)
    if isinstance(value, list):
        return [_scrub_value(item, extra_keys=extra_keys) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_value(item, extra_keys=extra_keys) for item in value)
    return value


def _scrub_query_string(query: str) -> str:
    if not query:
        return query
    pairs = parse_qsl(query, keep_blank_values=True)
    if not pairs:
        return query
    cleaned = [
        (key, REDACTED if key.lower() in _SENSITIVE_QUERY_KEYS or _is_sensitive_key(key) else value)
        for key, value in pairs
    ]
    return urlencode(cleaned)


def scrub_url(url: str) -> str:
    """Redact sensitive query parameters from a URL string."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    return urlunsplit(parts._replace(query=_scrub_query_string(parts.query)))


def _scrub_request(event: dict[str, Any]) -> None:
    request = event.get("request")
    if not isinstance(request, dict):
        return
    # Prompts, uploaded document bodies, and credentials must never leave the service in error reports.
    request.pop("data", None)
    request.pop("cookies", None)
    headers = request.get("headers")
    if isinstance(headers, Mapping):
        request["headers"] = _scrub_mapping(headers)
    url = request.get("url")
    if isinstance(url, str):
        request["url"] = scrub_url(url)
    query_string = request.get("query_string")
    if isinstance(query_string, str):
        request["query_string"] = _scrub_query_string(query_string)
    elif isinstance(query_string, Mapping):
        request["query_string"] = _scrub_mapping(query_string, extra_keys=_SENSITIVE_QUERY_KEYS)


def _scrub_user(event: dict[str, Any]) -> None:
    user = event.get("user")
    if not isinstance(user, Mapping):
        return
    # Keep only an opaque identifier when present; strip email, username, IP address, etc.
    user_id = user.get("id")
    if user_id is not None:
        event["user"] = {"id": user_id}
    else:
        event.pop("user", None)


def _attach_log_context(event: dict[str, Any]) -> None:
    fields = current_log_fields()
    if not fields:
        return
    tags = dict(event.get("tags") or {})
    for key, value in fields.items():
        if key not in tags and isinstance(value, str | int | float | bool):
            tags[key] = REDACTED if _is_sensitive_key(key) else value
    event["tags"] = tags


def _scrub_common(event: dict[str, Any]) -> dict[str, Any]:
    _scrub_request(event)
    _scrub_user(event)
    if isinstance(event.get("extra"), Mapping):
        event["extra"] = _scrub_mapping(event["extra"])
    if isinstance(event.get("contexts"), Mapping):
        event["contexts"] = _scrub_mapping(event["contexts"])
    if isinstance(event.get("tags"), Mapping):
        event["tags"] = _scrub_mapping(event["tags"])
    _attach_log_context(event)
    return event


def scrub_event(event: Any, _hint: Any) -> Any:
    """Sentry ``before_send`` hook that strips secrets, request bodies, and PII."""
    if not isinstance(event, dict):
        return event
    return _scrub_common(event)


def scrub_transaction(event: Any, _hint: Any) -> Any:
    """Sentry ``before_send_transaction`` hook applying the same scrubbing to traces."""
    if not isinstance(event, dict):
        return event
    return _scrub_common(event)


def init_sentry(settings: Settings | None = None, *, service: str | None = None) -> bool:
    """Initialize Sentry if ``SENTRY_DSN`` is configured; return whether it is active."""
    global _initialized_dsn

    if settings is None:
        from ai_engineer_lab.core.config import get_settings

        settings = get_settings()

    dsn = settings.sentry_dsn.get_secret_value().strip() if settings.sentry_dsn else ""
    if not dsn:
        return False
    if _initialized_dsn == dsn:
        return True

    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.sentry_environment or settings.environment,
        release=settings.sentry_release or None,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "denylist", "terms": list(_SENSITIVE_KEY_PARTS)}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "graphql": {"document": False, "variables": False},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
        before_send=scrub_event,
        before_send_span=scrub_transaction,
        integrations=[
            StarletteIntegration(),
            FastApiIntegration(),
            # Keep INFO breadcrumbs, but do not promote arbitrary logger.error() strings into events
            # (explicit capture_exception and unhandled exceptions stay clean and deduplicated).
            LoggingIntegration(level=logging.INFO, event_level=None),
        ],
    )
    if service:
        sentry_sdk.set_tag("service", service)
    _initialized_dsn = dsn
    return True


def capture_exception(exc: BaseException, **tags: str) -> str | None:
    """Report ``exc`` to Sentry when initialized; safe no-op otherwise."""
    if _initialized_dsn is None:
        return None
    import sentry_sdk

    with sentry_sdk.new_scope() as scope:
        for key, value in tags.items():
            scope.set_tag(key, REDACTED if _is_sensitive_key(key) else value)
        event_id = sentry_sdk.capture_exception(exc)
    return str(event_id) if event_id is not None else None


def reset_sentry_state_for_tests() -> None:
    """Reset the module-level initialization guard between unit tests."""
    global _initialized_dsn
    _initialized_dsn = None
