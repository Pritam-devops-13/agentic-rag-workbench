"""Cross-thread long-term memory backed by LangGraph's BaseStore.

Checkpoints save the evolving state of *one* conversation identified
by ``thread_id``. Long-term memory is different: it saves durable, explicitly
chosen facts about a user, such as a preferred programming language. The
memory namespace is scoped by ``user_id`` rather than ``thread_id``, so a new
conversation can retrieve information saved by an earlier one.

This module deliberately does not decide which memories should enter an LLM
prompt; it only provides reliable storage and retrieval.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.store.base import BaseStore, SearchItem
from langgraph.store.postgres import PostgresStore

from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.core.config import get_settings

MemoryNamespace = tuple[str, str, str]


def memory_namespace(user_id: str) -> MemoryNamespace:
    """Return the stable namespace used for one user's long-term memories.

    A namespace is the BaseStore equivalent of a folder path. Keeping the
    user ID in it prevents one user's memories from appearing in another
    user's search results.
    """
    normalized_user_id = user_id.strip()
    if not normalized_user_id:
        raise ValueError("user_id must not be empty")
    return ("users", normalized_user_id, "memories")


@contextmanager
def postgres_long_term_store(
    conn_string: str | None = None,
) -> Iterator[PostgresStore]:
    """Yield a prepared PostgreSQL-backed LangGraph store.

    ``setup()`` creates or migrates LangGraph's store tables on first use.
    Keep this context open while reading or writing memories because it owns
    the PostgreSQL connection.
    """
    database_uri = conn_string or get_settings().postgres_tracking_uri

    with PostgresStore.from_conn_string(database_uri) as store:
        store.setup()
        yield store


def remember(
    store: BaseStore,
    user_id: str,
    memory_id: str,
    content: str,
    *,
    category: str = "fact",
    importance: int = 1,
) -> None:
    """Save or replace one explicit long-term memory for a user.

    ``memory_id`` is a stable application-defined key, for example
    ``"preferred-language"``. Calling this function again with the same key
    updates that memory instead of adding a duplicate.
    """
    normalized_memory_id = memory_id.strip()
    normalized_content = content.strip()
    if not normalized_memory_id:
        raise ValueError("memory_id must not be empty")
    if not normalized_content:
        raise ValueError("content must not be empty")
    if not is_real_int(importance) or importance < 1:
        raise ValueError("importance must be at least 1")

    store.put(
        memory_namespace(user_id),
        normalized_memory_id,
        {
            "content": normalized_content,
            "category": category,
            "importance": importance,
        },
    )


def recall(store: BaseStore, user_id: str, *, limit: int = 10) -> list[SearchItem]:
    """Return up to ``limit`` memories belonging to ``user_id``.

    The caller can use the returned items' keys, values, and timestamps to
    choose relevant context.
    """
    if not is_real_int(limit) or limit < 1:
        raise ValueError("limit must be at least 1")
    return store.search(memory_namespace(user_id), limit=limit)


def forget(store: BaseStore, user_id: str, memory_id: str) -> None:
    """Delete one user memory by its application-defined ID."""
    normalized_memory_id = memory_id.strip()
    if not normalized_memory_id:
        raise ValueError("memory_id must not be empty")
    store.delete(memory_namespace(user_id), normalized_memory_id)
