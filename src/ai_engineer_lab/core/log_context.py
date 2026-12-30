"""Fields that every log line of the current task carries, such as the job id and the correlation id.

A worker binds them when it starts a job, and every record logged while the job runs (in the handler's thread
too, because ``asyncio.to_thread`` copies the context) shows which job and which request it belongs to,
without each call site passing them along.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from types import MappingProxyType
from typing import Any

_fields: ContextVar[Mapping[str, Any]] = ContextVar("log_fields", default=MappingProxyType({}))


def bind_log_fields(**fields: Any) -> Token[Mapping[str, Any]]:
    """Add fields for the current context. Fields whose value is None are left out."""
    merged = {**_fields.get(), **{k: v for k, v in fields.items() if v is not None}}
    return _fields.set(MappingProxyType(merged))


def unbind_log_fields(token: Token[Mapping[str, Any]]) -> None:
    _fields.reset(token)


@contextmanager
def log_fields(**fields: Any) -> Iterator[None]:
    """Bind ``fields`` for the duration of a ``with`` block, matching sibling context helpers."""
    token = bind_log_fields(**fields)
    try:
        yield
    finally:
        unbind_log_fields(token)


def current_log_fields() -> dict[str, Any]:
    return dict(_fields.get())
