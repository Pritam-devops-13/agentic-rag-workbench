"""Small stdlib-only helpers shared across ``clients/`` (and ``caching/``) without extra deps."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from ai_engineer_lab.core._types import is_real_int, is_real_number

__all__ = [
    "canonical_json_sha256",
    "gateway_endpoints_of",
    "is_real_int",
    "is_real_number",
    "min_output_tokens_for",
    "parse_iso_datetime",
]


def parse_iso_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 string (accepting trailing ``Z``), returning ``None`` when invalid."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def canonical_json_sha256(payload: Mapping[str, Any]) -> str:
    """Return the SHA-256 hex digest of a key-order-independent JSON encoding."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def gateway_endpoints_of(settings: Any) -> tuple[Any, ...]:
    """Return configured gateway endpoints as a tuple, tolerating partial settings stubs."""
    return tuple(getattr(settings, "llm_gateway_endpoints", None) or ())


def min_output_tokens_for(settings: Any, model: str) -> int | None:
    """Return ``LLM_MIN_OUTPUT_TOKENS`` for ``model``, or ``None`` when unset."""
    value = (getattr(settings, "llm_min_output_tokens", None) or {}).get(model)
    return int(value) if is_real_int(value) and value > 0 else None
