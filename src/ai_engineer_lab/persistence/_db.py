"""Shared connection bootstrap and thread-safe per-DSN setup cache for persistence stores."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row

from ai_engineer_lab.core.config import Settings, get_settings

_READY_LOCK = threading.Lock()
_ready_keys: set[tuple[str, str]] = set()


def ensure_ready(
    name: str, connection: psycopg.Connection[Any], setup: Callable[[], None]
) -> None:
    """Run ``setup()`` once per ``(name, connection.info.dsn)`` in this process.

    ``setup()`` runs outside ``_READY_LOCK`` so slow DDL on one store never blocks another;
    each store serializes concurrent first-run DDL in PostgreSQL via ``pg_advisory_xact_lock``.
    """
    key = (name, connection.info.dsn)
    with _READY_LOCK:
        if key in _ready_keys:
            return
    setup()
    with _READY_LOCK:
        _ready_keys.add(key)


def reset_ready_cache() -> None:
    """Clear the process-local setup cache (for tests)."""
    with _READY_LOCK:
        _ready_keys.clear()


@contextmanager
def open_store_connection(
    settings: Settings | None = None,
    conn_string: str | None = None,
    *,
    connect_timeout: int | None = None,
) -> Iterator[psycopg.Connection[Any]]:
    """Open an autocommit ``dict_row`` PostgreSQL connection using settings when no URI is given."""
    uri = conn_string or (settings or get_settings()).postgres_tracking_uri
    kwargs: dict[str, Any] = {"row_factory": dict_row, "autocommit": True}
    if connect_timeout is not None:
        kwargs["connect_timeout"] = connect_timeout
    with psycopg.connect(uri, **kwargs) as connection:
        yield connection
