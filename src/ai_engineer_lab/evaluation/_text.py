"""Shared text-extraction and MLflow filter helpers used across ``evaluation/``."""

from __future__ import annotations

import json
import re
from typing import Any

_TAG_KEY_RE = re.compile(r"^[A-Za-z0-9_.:/-]+$")


def as_text(value: Any, prefer_key: str | None = None) -> str:
    """Coerce an ``inputs`` / ``outputs`` / ``expectations`` value into a plain string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if prefer_key and prefer_key in value:
            return str(value[prefer_key])
        return " ".join(str(v) for v in value.values())
    return str(value)


def question_text(inputs: Any) -> str:
    return as_text(inputs, prefer_key="question")


def expected_text(expectations: Any) -> str:
    if isinstance(expectations, dict):
        for key in ("expected_response", "expected_answer", "expected"):
            if key in expectations:
                return str(expectations[key])
    return as_text(expectations)


def extract_contexts(inputs: Any) -> list[str]:
    """Extract retrieved context strings from ``inputs['contexts']`` or ``inputs['context']``."""
    if not isinstance(inputs, dict):
        return []
    raw = inputs.get("contexts") or inputs.get("context") or []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return []


def extract_trace_field(value: Any, prefer_key: str | None = None) -> str:
    """Coerce a trace's request/response field (often a JSON string) to plain text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return value
    return as_text(value, prefer_key=prefer_key)


def validate_mlflow_tag_key(key: str) -> str:
    """Reject MLflow tag keys containing quotes, spaces, or filter syntax."""
    if not key or not _TAG_KEY_RE.fullmatch(key):
        raise ValueError(f"Invalid MLflow tag key: {key!r}")
    return key


def escape_mlflow_filter_value(value: str) -> str:
    """Escape a literal value for inclusion inside a single-quoted MLflow filter string."""
    return value.replace("\\", "\\\\").replace("'", "\\'")
