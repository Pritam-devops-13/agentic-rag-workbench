"""Shared lightweight helpers for job handlers (tenant mapping and resumable job snapshots)."""

from __future__ import annotations

import json
import logging
import zlib
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from ai_engineer_lab.authz.principal import DEV_TENANT_ID

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


def effective_tenant(job_tenant_id: str) -> str | None:
    """The organization to read and write for, or None for local development (authentication off), where the
    API's tenant is a placeholder that has no MLflow workspace. The one place that mapping is made."""
    return None if job_tenant_id == DEV_TENANT_ID else job_tenant_id


def encode_snapshot(version: int, payload: Mapping[str, Any]) -> bytes:
    """Compress a versioned JSON snapshot stored in ``async_job_blobs``."""
    return zlib.compress(json.dumps({"v": version, **payload}).encode())


def decode_snapshot(
    blob: bytes | None,
    *,
    version: int,
    validate: Callable[[dict[str, Any]], _T],
    warning: str,
    log: logging.Logger = logger,
) -> _T | None:
    """Decode and validate a saved snapshot, or return ``None`` if absent or unreadable."""
    if not blob:
        return None
    try:
        data = json.loads(zlib.decompress(blob))
        if not isinstance(data, dict) or data.get("v") != version:
            raise ValueError("unrecognized snapshot")
        return validate(data)
    except (zlib.error, ValueError, KeyError, TypeError):
        log.warning("%s", warning)
        return None
