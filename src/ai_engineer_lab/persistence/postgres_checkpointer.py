"""Durable LangGraph checkpoints in PostgreSQL.

MLflow's PostgreSQL tables store experiment metadata. These tables are a
separate concern from LangGraph's checkpoint tables, which store graph state
for each ``thread_id`` so a conversation can resume after a process restart.

The checkpointer is exposed as a context manager because ``PostgresSaver``
owns a PostgreSQL connection. Keep the context open for the lifetime of the
compiled graph and call ``setup()`` once before using it.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver

from ai_engineer_lab.core.config import get_settings


@contextmanager
def postgres_checkpointer(
    conn_string: str | None = None,
) -> Iterator[PostgresSaver]:
    """Yield a configured PostgreSQL checkpointer.

    Args:
        conn_string: Optional PostgreSQL URI. When omitted, the URI is built
            from the project's ``POSTGRES_*`` settings.

    The first use creates LangGraph's checkpoint tables and applies any
    pending migrations. The caller must keep the context open while invoking
    a graph; closing it closes the underlying database connection.
    """
    database_uri = conn_string or get_settings().postgres_tracking_uri

    with PostgresSaver.from_conn_string(database_uri) as checkpointer:
        checkpointer.setup()
        yield checkpointer
