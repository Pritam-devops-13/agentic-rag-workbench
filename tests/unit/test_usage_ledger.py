"""What a request adds to the usage ledger: the events built from it, and that writing them can never fail a request.

The SQL (sums, isolation between organizations, days) is tested on a real PostgreSQL in
tests/integration/test_usage_ledger.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar

import pytest

import ai_engineer_lab.api.routes as routes
from ai_engineer_lab.api.rate_limit import record_tokens
from ai_engineer_lab.clients.usage import MAX_CALLS, measure, record
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence import usage_ledger
from ai_engineer_lab.persistence.usage_ledger import (
    UsageEvent,
    event_for_call,
    events_from_meter,
    record_usage,
)

pytestmark = pytest.mark.unit

ORG = "org_a"
PRICES = {
    "big": {"input_per_1k": 0.002, "output_per_1k": 0.004},
    "small": {"input_per_1k": 0.0, "output_per_1k": 0.0},
}
SETTINGS = Settings(_env_file=None, llm_pricing=PRICES)


def usage(prompt: int, completion: int) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
    )


# ── the meter keeps exact totals per model ───────────────────────────────────


def test_the_meter_totals_each_model_exactly_even_past_the_bounded_per_call_detail(
    monkeypatch,
) -> None:
    import ai_engineer_lab.core.config as config

    monkeypatch.setattr(config, "get_settings", lambda: SETTINGS)
    with measure() as meter:
        for _ in range(MAX_CALLS + 10):
            record(usage(1000, 100), model="big")
        record(usage(50, 5), model="small")

    assert len(meter.detail) == MAX_CALLS  # the breakdown is bounded...
    big = meter.by_model["big"]
    assert (big.calls, big.input_tokens, big.output_tokens) == (MAX_CALLS + 10, 1000 * 40, 100 * 40)
    assert big.cost_usd == pytest.approx(40 * (0.002 + 0.0004))  # ...the per-model totals are not
    assert meter.by_model["small"].calls == 1


def test_a_model_with_no_price_makes_its_cost_unknown_and_only_its_own(monkeypatch) -> None:
    import ai_engineer_lab.core.config as config

    monkeypatch.setattr(
        config, "get_settings", lambda: Settings(_env_file=None, llm_pricing={"big": PRICES["big"]})
    )
    with measure() as meter:
        record(usage(1000, 0), model="big")
        record(usage(10, 10), model="mystery")

    events = {
        e.model: e for e in events_from_meter(meter, tenant_id=ORG, user_id="u1", source="agent")
    }
    assert events["big"].cost_usd == pytest.approx(0.002)
    assert events["mystery"].cost_usd is None  # unknown, not zero


# ── one event for a one-call request ─────────────────────────────────────────


def test_a_priced_call_carries_its_split_and_its_cost() -> None:
    [event] = event_for_call(
        SETTINGS, tenant_id=ORG, user_id="u1", model="big", source="chat",
        input_tokens=1000, output_tokens=500, total_tokens=1500,
    )  # fmt: skip

    assert (event.input_tokens, event.output_tokens, event.total_tokens) == (1000, 500, 1500)
    assert event.estimated_tokens == 0
    assert event.cost_usd == pytest.approx(0.002 + 0.002)
    assert (event.tenant_id, event.user_id, event.project_id, event.source) == (
        ORG,
        "u1",
        None,
        "chat",
    )


def test_a_call_with_no_split_is_counted_as_estimated_and_its_cost_is_unknown() -> None:
    [event] = event_for_call(
        SETTINGS, tenant_id=ORG, user_id="u1", model="big", source="chat",
        input_tokens=None, output_tokens=None, total_tokens=300,
    )  # fmt: skip

    assert (event.total_tokens, event.estimated_tokens, event.cost_usd) == (300, 300, None)


def test_an_unpriced_model_has_unknown_cost_and_a_free_model_has_zero() -> None:
    def cost(model: str):
        [event] = event_for_call(
            SETTINGS, tenant_id=ORG, user_id="u1", model=model, source="rag",
            input_tokens=10, output_tokens=10, total_tokens=20,
        )  # fmt: skip
        return event.cost_usd

    assert cost("not-listed") is None
    assert cost("small") == 0


@pytest.mark.parametrize("tenant,tokens", [(None, 100), ("", 100), (ORG, 0)])
def test_nothing_is_recorded_without_an_organization_or_without_tokens(tenant, tokens) -> None:
    assert event_for_call(
        SETTINGS, tenant_id=tenant, user_id="u1", model="big", source="chat",
        input_tokens=1, output_tokens=1, total_tokens=tokens,
    ) == []  # fmt: skip


def test_an_event_needs_a_known_source_and_an_organization() -> None:
    with pytest.raises(ValueError):
        UsageEvent(tenant_id=ORG, user_id="u1", model="big", source="telepathy")
    with pytest.raises(ValueError):
        UsageEvent(tenant_id="", user_id="u1", model="big", source="chat")


# ── writing never fails a request ────────────────────────────────────────────


def test_a_ledger_that_cannot_be_written_is_logged_and_never_raised(monkeypatch, caplog) -> None:
    def unreachable(*args, **kwargs):
        raise ConnectionError("password=hunter2 host=db")

    monkeypatch.setattr(usage_ledger, "pooled_usage_ledger", unreachable)
    event = UsageEvent(tenant_id=ORG, user_id="u1", model="big", source="chat", total_tokens=5)

    record_usage([event], request_id="req-9")  # must not raise

    assert "req-9" in caplog.text
    assert "hunter2" not in caplog.text  # the reason is the exception's type, never its message


def test_nothing_opens_a_connection_for_no_events(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("opened a connection")

    monkeypatch.setattr(usage_ledger, "pooled_usage_ledger", boom)
    record_usage([])


# ── record_tokens carries it ─────────────────────────────────────────────────


def test_record_tokens_hands_the_events_to_the_ledger(usage_events) -> None:
    events = event_for_call(
        SETTINGS, tenant_id=ORG, user_id="u1", model="big", source="chat",
        input_tokens=10, output_tokens=5, total_tokens=15,
    )  # fmt: skip

    record_tokens(None, "u1", 15, "req-1", ORG, usage=events)

    assert usage_events == events


def test_a_request_that_spent_nothing_adds_nothing(usage_events) -> None:
    events = [UsageEvent(tenant_id=ORG, user_id="u1", model="big", source="chat", total_tokens=5)]

    record_tokens(None, "u1", 0, "req-1", ORG, usage=events)
    record_tokens(
        None, "u1", 5, "req-2", ORG
    )  # a caller that passes none is simply not in the report

    assert usage_events == []


# ── the agent route's events ─────────────────────────────────────────────────


class Catalog:
    def __init__(self, project_id: str | None = "p1", fail: bool = False) -> None:
        self.project_id, self.fail = project_id, fail

    def get(self, name, tenant_id=None):
        if self.fail:
            raise RuntimeError("registry down")
        return SimpleNamespace(spec=SimpleNamespace(project_id=self.project_id))


def run_meter(monkeypatch):
    import ai_engineer_lab.core.config as config

    monkeypatch.setattr(config, "get_settings", lambda: SETTINGS)
    with measure() as meter:
        record(usage(40, 10), model="small")  # the classifier
        record(usage(1000, 200), model="big")  # the answer
    return meter


def agent_usage(meter, agent, *, tenant=ORG, total=1250):
    response = SimpleNamespace(model="big", total_tokens=total)
    return routes._agent_usage(SETTINGS, meter, response, tenant, "u1", agent)


def test_an_agent_run_is_recorded_per_model_in_the_workspace_of_the_agent_that_ran(
    monkeypatch,
) -> None:
    meter = run_meter(monkeypatch)
    monkeypatch.setattr(routes, "get_catalog", lambda: Catalog("p1"))

    events = agent_usage(meter, "billing")

    assert {e.model: (e.input_tokens, e.output_tokens) for e in events} == {
        "small": (40, 10),
        "big": (1000, 200),
    }
    assert {e.project_id for e in events} == {"p1"}
    assert {e.source for e in events} == {"agent"}
    assert sum(e.cost_usd or 0 for e in events) == pytest.approx(0.002 + 0.0008)


@pytest.mark.parametrize("agent", ["agent", "auto"])
def test_the_built_in_agent_and_the_supervisor_are_in_no_workspace(monkeypatch, agent) -> None:
    meter = run_meter(monkeypatch)
    monkeypatch.setattr(routes, "get_catalog", lambda: Catalog("p1"))  # must not even be asked

    assert {e.project_id for e in agent_usage(meter, agent)} == {None}


def test_an_unreadable_registry_loses_the_workspace_not_the_usage(monkeypatch) -> None:
    meter = run_meter(monkeypatch)
    monkeypatch.setattr(routes, "get_catalog", lambda: Catalog(fail=True))

    events = agent_usage(meter, "billing")

    assert len(events) == 2 and {e.project_id for e in events} == {None}


def test_a_run_whose_models_reported_no_usage_is_counted_at_the_answers_estimate() -> None:
    with measure() as meter:
        pass

    [event] = agent_usage(meter, "agent", total=900)

    assert (event.model, event.total_tokens, event.estimated_tokens, event.cost_usd) == (
        "big",
        900,
        900,
        None,
    )


def test_without_an_organization_nothing_is_recorded() -> None:
    with measure() as meter:
        pass

    assert agent_usage(meter, "agent", tenant=None) == []


# ── the ledger's own pool ────────────────────────────────────────────────────

DB = "postgresql://ledger-test/db"


class FakePool:
    """Stands in for ``psycopg_pool.ConnectionPool``: counts what the ledger asks of it."""

    made: ClassVar[list[FakePool]] = []
    open_error: Exception | None = None

    def __init__(self, uri, **kwargs) -> None:
        self.uri, self.kwargs = uri, kwargs
        self.opened = self.closed = False
        self.borrowed = self.returned = 0
        FakePool.made.append(self)

    check_connection = staticmethod(lambda connection: None)

    def open(self, wait=False, timeout=30.0) -> None:
        if FakePool.open_error is not None:
            raise FakePool.open_error
        self.opened = True

    def close(self) -> None:
        self.closed = True

    def connection(self, timeout=None):
        pool = self

        class Borrowed:
            def __enter__(self):
                pool.borrowed += 1
                return SimpleNamespace(name="connection")

            def __exit__(self, *exc):
                pool.returned += 1

        return Borrowed()


@pytest.fixture
def pool(monkeypatch):
    """A fake pool, the ledger's SQL replaced by a list of what was added, and a clock the test moves."""
    import psycopg

    added: list = []
    clock = SimpleNamespace(now=1000.0)
    FakePool.made, FakePool.open_error = [], None
    usage_ledger.close_usage_pools()
    monkeypatch.setattr(usage_ledger, "ConnectionPool", FakePool)
    monkeypatch.setattr(usage_ledger.UsageLedger, "setup", lambda self: added.append("setup"))
    monkeypatch.setattr(
        usage_ledger.UsageLedger, "add", lambda self, events, day=None: added.append(list(events))
    )
    monkeypatch.setattr(usage_ledger.time, "monotonic", lambda: clock.now)
    state = SimpleNamespace(
        added=added, clock=clock, down=psycopg.OperationalError("no route to host")
    )
    yield state
    usage_ledger.close_usage_pools()
    FakePool.open_error = None


def one_event() -> UsageEvent:
    return UsageEvent(tenant_id=ORG, user_id="u1", model="big", source="chat", total_tokens=5)


def test_requests_share_one_small_pool_and_hand_every_connection_back(pool) -> None:
    for _ in range(5):
        record_usage([one_event()], conn_string=DB)

    [made] = FakePool.made  # one pool, however many requests
    assert (made.kwargs["min_size"], made.kwargs["max_size"]) == (
        usage_ledger.POOL_MIN,
        usage_ledger.POOL_MAX,
    )
    assert made.kwargs["kwargs"]["autocommit"] is True
    assert (
        made.kwargs["timeout"] == usage_ledger.POOL_WAIT_SECONDS
    )  # a request never waits long for a connection
    assert made.opened
    assert pool.added.count("setup") == 1  # the table is made once, on the pool's first connection
    assert made.borrowed == made.returned == 6  # setup + five requests: every one handed back
    assert len([a for a in pool.added if a != "setup"]) == 5


def test_each_database_gets_its_own_pool(pool) -> None:
    record_usage([one_event()], conn_string=DB)
    record_usage([one_event()], conn_string=DB + "2")

    assert sorted(p.uri for p in FakePool.made) == [DB, DB + "2"]


def test_a_database_that_cannot_be_reached_never_fails_the_request_and_is_not_asked_again_at_once(
    pool,
) -> None:
    FakePool.open_error = pool.down

    record_usage([one_event()], conn_string=DB, request_id="r1")  # must not raise
    assert len(FakePool.made) == 1 and FakePool.made[0].closed  # the failed pool is not kept

    pool.clock.now += usage_ledger.COOL_OFF_SECONDS - 1
    record_usage([one_event()], conn_string=DB, request_id="r2")
    assert (
        len(FakePool.made) == 1
    )  # inside the cool-off nothing tries to connect: a down database costs no time

    FakePool.open_error = None
    pool.clock.now += 2  # the cool-off is over
    record_usage([one_event()], conn_string=DB, request_id="r3")
    assert FakePool.made[-1].opened and pool.added[-1] == [one_event()]  # and the ledger is back


def test_a_skipped_request_is_named_in_the_log(pool, caplog) -> None:
    FakePool.open_error = pool.down
    record_usage([one_event()], conn_string=DB, request_id="r1")

    record_usage([one_event()], conn_string=DB, request_id="r2")

    assert "r2" in caplog.text and "was not recorded" in caplog.text


def test_a_row_the_table_refuses_is_logged_but_does_not_stop_the_ledger(pool, monkeypatch) -> None:
    import psycopg

    def refuses(self, events, day=None):
        raise psycopg.errors.CheckViolation("source")

    monkeypatch.setattr(usage_ledger.UsageLedger, "add", refuses)

    record_usage([one_event()], conn_string=DB, request_id="r1")
    monkeypatch.setattr(
        usage_ledger.UsageLedger, "add", lambda self, events, day=None: pool.added.append("ok")
    )
    record_usage([one_event()], conn_string=DB, request_id="r2")

    assert pool.added[-1] == "ok"  # one bad row is not an outage: no cool-off


def test_closing_the_pools_closes_them_and_the_next_request_makes_a_new_one(pool) -> None:
    record_usage([one_event()], conn_string=DB)
    [first] = FakePool.made

    usage_ledger.close_usage_pools()
    record_usage([one_event()], conn_string=DB)

    assert first.closed and len(FakePool.made) == 2 and not FakePool.made[1].closed
