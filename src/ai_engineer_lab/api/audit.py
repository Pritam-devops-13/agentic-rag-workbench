"""Centralized structured audit-event logging for API routes and services."""

from __future__ import annotations

import logging
from typing import Any


def record_audit_event(
    logger: logging.Logger,
    event: str,
    *,
    tenant_id: str | None = None,
    actor_id: str | None = None,
    request_id: str | None = None,
    **fields: Any,
) -> None:
    """Emit a structured JSON-friendly audit log record with consistent envelope fields."""
    payload: dict[str, Any] = {"event": event}
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    if actor_id is not None:
        payload["actor_id"] = actor_id
    if request_id is not None:
        payload["request_id"] = request_id
    payload.update(fields)
    logger.info(event, extra={"fields": payload})
