"""process_wide_workspace: the workspace for calls that fetch on threads they create themselves."""

from __future__ import annotations

import threading

import ai_engineer_lab.evaluation.workspace_scope as scope
import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def events(monkeypatch) -> list[tuple]:
    log: list[tuple] = []

    class FakeWorkspace:
        def __init__(self, name) -> None:
            self.name = name

        def __enter__(self):
            log.append(("set", self.name))

        def __exit__(self, *exc):
            log.append(("restored", self.name))
            return False

    monkeypatch.setattr(scope, "WorkspaceContext", FakeWorkspace)
    return log


def test_the_workspace_is_set_for_the_block_and_restored(events) -> None:
    with scope.process_wide_workspace("org-a"):
        events.append(("inside",))

    assert events == [("set", "org-a"), ("inside",), ("restored", "org-a")]


def test_it_is_restored_when_the_block_fails(events) -> None:
    with pytest.raises(RuntimeError), scope.process_wide_workspace("org-a"):
        raise RuntimeError("boom")

    assert events[-1] == ("restored", "org-a")


def test_no_workspace_means_the_default_one_and_nothing_is_set(events) -> None:
    with scope.process_wide_workspace(None):
        pass

    assert events == []


def test_two_organizations_never_overlap(events) -> None:
    inside = []
    started = threading.Event()
    release = threading.Event()

    def first() -> None:
        with scope.process_wide_workspace("org-a"):
            started.set()
            release.wait(timeout=2)
            inside.append("a-done")

    def second() -> None:
        started.wait(timeout=2)
        with scope.process_wide_workspace("org-b"):
            inside.append("b-ran")

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    started.wait(timeout=2)
    release.set()
    for thread in threads:
        thread.join(timeout=5)

    assert inside == ["a-done", "b-ran"]
    assert events == [
        ("set", "org-a"),
        ("restored", "org-a"),
        ("set", "org-b"),
        ("restored", "org-b"),
    ]
