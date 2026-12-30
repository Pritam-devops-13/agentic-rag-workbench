"""Readable error text for any HTTP error response, including non-JSON ones.

The API answers errors with JSON (``{"detail": ...}``), but a gateway or proxy in
front of it can answer with an HTML page (413, 502, 504) or its own JSON shape.
Calling ``response.json()`` on those raises and shows the user a traceback; this
helper never raises.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import httpx

_MAX_TEXT = 200


class BaseApiClient:
    """Minimal shared base for thin ``httpx.AsyncClient`` API wrappers with safe path escaping."""

    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        self._client = client
        self._base = base_url.rstrip("/")

    def _url(self, *segments: str) -> str:
        """Build a URL under ``base_url`` with every dynamic path segment percent-encoded."""
        encoded = "/".join(quote(segment, safe="") for segment in segments)
        return f"{self._base}/{encoded}" if encoded else self._base


def error_detail(response: httpx.Response) -> str:
    """Return a short, human-readable description of a failed response."""
    try:
        body = response.json()
    except ValueError:
        body = None

    if isinstance(body, dict):
        for key in ("detail", "error_msg", "message"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                # A refusal by the guardrails: {"blocked": true, "message": ..., "explanation": ...}.
                explanation = value.get("explanation")
                if isinstance(explanation, str) and explanation:
                    return f"{value['message']} ({explanation})"
                return value["message"]
            if value is not None:
                # e.g. FastAPI 422 validation errors arrive as a list of objects.
                return json.dumps(value)[:_MAX_TEXT]

    text = response.text.strip()
    if text and not text.startswith("<"):
        return text[:_MAX_TEXT]

    reason = response.reason_phrase or "error"
    return f"HTTP {response.status_code} {reason}"
