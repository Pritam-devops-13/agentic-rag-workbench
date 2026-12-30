from __future__ import annotations

import importlib
from contextlib import contextmanager

import pytest

pytest.importorskip("langgraph.checkpoint.postgres")

from ai_engineer_lab.persistence import postgres_checkpointer as postgres_context


class FakeSaver:
    setup_calls = 0

    @classmethod
    @contextmanager
    def from_conn_string(cls, conn_string: str):
        cls.conn_string = conn_string
        yield cls()

    def setup(self) -> None:
        type(self).setup_calls += 1


def test_postgres_checkpointer_sets_up_and_closes_context(monkeypatch) -> None:
    # Import the module rather than the package export so the dependency can
    # be replaced without requiring a live PostgreSQL server.
    # The package re-exports a function with the same name as this module, so `import a.b.c as m`
    # would resolve to the function; fetch the module itself.
    module = importlib.import_module("ai_engineer_lab.persistence.postgres_checkpointer")

    monkeypatch.setattr(module, "PostgresSaver", FakeSaver)

    with postgres_context("postgresql://example/checkpoints") as saver:
        assert isinstance(saver, FakeSaver)

    assert FakeSaver.conn_string == "postgresql://example/checkpoints"
    assert FakeSaver.setup_calls == 1
