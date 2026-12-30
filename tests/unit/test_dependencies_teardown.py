"""Fail-open dependencies must yield exactly once.

``budget_tracker_dependency`` and ``cache_dependency`` hand the route ``None`` when Redis or
Postgres is down, so a cache outage never fails a chat. FastAPI runs them like
``contextlib.contextmanager`` generators and, when the route or the response fails, throws that
failure into them at teardown. A generator that catches the exception and yields again makes
contextlib raise ``RuntimeError("generator didn't stop after throw()")``, which hides the real
error and ends a streaming response with a 200 and no events.
"""

from __future__ import annotations

from contextlib import contextmanager

import ai_engineer_lab.api.dependencies as deps
import pytest

pytestmark = pytest.mark.unit


class Resource:
    """A context manager that records whether it was closed."""

    def __init__(self, name: str, *, fail_on_enter: bool = False) -> None:
        self.name, self.fail_on_enter, self.closed = name, fail_on_enter, False

    def __enter__(self):
        if self.fail_on_enter:
            raise ConnectionError(f"{self.name} unreachable")
        return self

    def __exit__(self, *exc) -> None:
        self.closed = True


def as_fastapi_runs_it(dependency):
    return contextmanager(dependency)()


# ── budget_tracker_dependency ────────────────────────────────────────────────


def test_budget_tracker_is_provided_and_closed(monkeypatch) -> None:
    redis = Resource("redis")
    monkeypatch.setattr(deps, "redis_token_budget_tracker", lambda: redis)

    with as_fastapi_runs_it(deps.budget_tracker_dependency) as tracker:
        assert tracker is redis
        assert not redis.closed

    assert redis.closed


def test_budget_tracker_is_none_when_redis_is_down(monkeypatch) -> None:
    monkeypatch.setattr(
        deps, "redis_token_budget_tracker", lambda: Resource("redis", fail_on_enter=True)
    )

    with as_fastapi_runs_it(deps.budget_tracker_dependency) as tracker:
        assert tracker is None


def test_a_route_failure_reaches_the_caller_unmasked_and_the_tracker_is_closed(
    monkeypatch,
) -> None:
    redis = Resource("redis")
    monkeypatch.setattr(deps, "redis_token_budget_tracker", lambda: redis)

    with (
        pytest.raises(ValueError, match="the real error"),
        as_fastapi_runs_it(deps.budget_tracker_dependency),
    ):
        raise ValueError("the real error")

    assert redis.closed


def test_a_failure_with_redis_down_is_not_masked_either(monkeypatch) -> None:
    monkeypatch.setattr(
        deps, "redis_token_budget_tracker", lambda: Resource("redis", fail_on_enter=True)
    )

    with (
        pytest.raises(ValueError, match="the real error"),
        as_fastapi_runs_it(deps.budget_tracker_dependency),
    ):
        raise ValueError("the real error")


# ── cache_dependency ─────────────────────────────────────────────────────────


@pytest.fixture
def stores(monkeypatch) -> dict[str, Resource]:
    made = {"exact": Resource("redis"), "semantic": Resource("pgvector")}
    monkeypatch.setattr(deps, "redis_exact_cache", lambda: made["exact"])
    monkeypatch.setattr(deps, "postgres_semantic_cache", lambda embedder: made["semantic"])
    monkeypatch.setattr(deps, "MultiTierCache", lambda exact, semantic: ("cache", exact, semantic))
    return made


def test_cache_is_provided_and_both_stores_are_closed(stores) -> None:
    with as_fastapi_runs_it(deps.cache_dependency) as cache:
        assert cache == ("cache", stores["exact"], stores["semantic"])
        assert not stores["exact"].closed

    assert stores["exact"].closed and stores["semantic"].closed


def test_cache_is_none_and_nothing_is_left_open_when_the_second_store_is_down(
    stores,
) -> None:
    stores["semantic"].fail_on_enter = True

    with as_fastapi_runs_it(deps.cache_dependency) as cache:
        assert cache is None
        # The first store was opened before the second failed; it must not leak.
        assert stores["exact"].closed


def test_a_route_failure_reaches_the_caller_unmasked_and_the_stores_are_closed(stores) -> None:
    with (
        pytest.raises(ValueError, match="the real error"),
        as_fastapi_runs_it(deps.cache_dependency),
    ):
        raise ValueError("the real error")

    assert stores["exact"].closed and stores["semantic"].closed


def test_a_failure_with_the_cache_down_is_not_masked_either(stores) -> None:
    stores["exact"].fail_on_enter = True

    with (
        pytest.raises(ValueError, match="the real error"),
        as_fastapi_runs_it(deps.cache_dependency),
    ):
        raise ValueError("the real error")
