from __future__ import annotations

from contextlib import contextmanager

import pytest
from langgraph.store.memory import InMemoryStore

from ai_engineer_lab.persistence.long_term_store import (
    forget,
    memory_namespace,
    postgres_long_term_store,
    recall,
    remember,
)


def test_memory_namespace_is_scoped_to_user() -> None:
    assert memory_namespace("  user-42 ") == ("users", "user-42", "memories")


def test_memory_namespace_rejects_an_empty_user_id() -> None:
    with pytest.raises(ValueError, match="user_id"):
        memory_namespace("   ")


def test_memory_is_available_across_threads_for_the_same_user() -> None:
    store = InMemoryStore()

    # Imagine this write comes from conversation thread A.
    remember(
        store,
        user_id="user-42",
        memory_id="preferred-language",
        content="Prefers Python examples.",
        category="preference",
        importance=3,
    )

    # Thread B uses the same user ID and therefore finds the same memory.
    memories = recall(store, "user-42")

    assert len(memories) == 1
    assert memories[0].key == "preferred-language"
    assert memories[0].value == {
        "content": "Prefers Python examples.",
        "category": "preference",
        "importance": 3,
    }


def test_memories_do_not_cross_user_boundaries() -> None:
    store = InMemoryStore()
    remember(store, "user-a", "timezone", "Uses UTC.")

    assert recall(store, "user-b") == []


def test_remember_updates_a_memory_with_the_same_key() -> None:
    store = InMemoryStore()
    remember(store, "user-42", "timezone", "Uses UTC.")
    remember(store, "user-42", "timezone", "Uses Asia/Kolkata.")

    memories = recall(store, "user-42")

    assert len(memories) == 1
    assert memories[0].value["content"] == "Uses Asia/Kolkata."


def test_forget_removes_one_memory() -> None:
    store = InMemoryStore()
    remember(store, "user-42", "timezone", "Uses UTC.")

    forget(store, "user-42", "timezone")

    assert recall(store, "user-42") == []


class FakeStore:
    setup_calls = 0

    @classmethod
    @contextmanager
    def from_conn_string(cls, conn_string: str):
        cls.conn_string = conn_string
        yield cls()

    def setup(self) -> None:
        type(self).setup_calls += 1


def test_postgres_long_term_store_sets_up_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    import ai_engineer_lab.persistence.long_term_store as module

    monkeypatch.setattr(module, "PostgresStore", FakeStore)

    with postgres_long_term_store("postgresql://example/memories") as store:
        assert isinstance(store, FakeStore)

    assert FakeStore.conn_string == "postgresql://example/memories"
    assert FakeStore.setup_calls == 1
