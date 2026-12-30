"""The usage ledger on a real PostgreSQL: sums, days, organizations kept apart, and replicas adding at once."""

from __future__ import annotations

import threading
import uuid
from datetime import date

import pytest

from ai_engineer_lab.persistence.usage_ledger import (
    UsageEvent,
    close_usage_pools,
    postgres_usage_ledger,
    record_usage,
)

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")

DAY = date(2026, 11, 4)
NEXT_DAY = date(2026, 11, 5)


@pytest.fixture
def dsn(it_postgres):
    from psycopg.conninfo import make_conninfo

    name = f"usage_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(it_postgres, dbname=name)
        finally:
            close_usage_pools()  # before the database goes: a pool would only keep reconnecting to it
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def event(tenant="org_a", user="alice", model="big", project=None, **fields) -> UsageEvent:
    values = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200, "cost_usd": 0.0028}
    return UsageEvent(
        tenant_id=tenant,
        user_id=user,
        model=model,
        source="chat",
        project_id=project,
        **{**values, **fields},
    )


def test_events_for_the_same_key_add_up_and_different_keys_stay_separate(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event(), event(), event(model="small", cost_usd=0.0), event(user="bob")], DAY)
        rows = {(r.user_id, r.model): r for r in ledger.rows("org_a", DAY, DAY)}

    assert set(rows) == {("alice", "big"), ("alice", "small"), ("bob", "big")}
    twice = rows[("alice", "big")]
    assert (twice.calls, twice.input_tokens, twice.output_tokens, twice.total_tokens) == (
        2,
        2000,
        400,
        2400,
    )
    assert twice.cost_usd == pytest.approx(0.0056)
    assert twice.unpriced_calls == 0


def test_an_organization_never_sees_another_organizations_rows(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event(tenant="org_a"), event(tenant="org_b", user="mallory")], DAY)

        assert {r.user_id for r in ledger.rows("org_a", DAY, DAY)} == {"alice"}
        assert {r.user_id for r in ledger.rows("org_b", DAY, DAY)} == {"mallory"}
        assert ledger.rows("org_c", DAY, DAY) == []


def test_workspaces_are_kept_apart_and_no_workspace_is_its_own_bucket(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event(project="p1"), event(project="p2"), event(project=None)], DAY)

        assert sorted(r.project_id for r in ledger.rows("org_a", DAY, DAY)) == ["", "p1", "p2"]


def test_days_are_separate_rows_and_the_range_is_inclusive(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event()], DAY)
        ledger.add([event()], NEXT_DAY)

        assert [r.day for r in ledger.rows("org_a", DAY, NEXT_DAY)] == [DAY, NEXT_DAY]
        assert [r.day for r in ledger.rows("org_a", NEXT_DAY, NEXT_DAY)] == [NEXT_DAY]


def test_a_call_with_no_price_is_counted_and_adds_no_cost(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event(), event(cost_usd=None, calls=3)], DAY)
        [row] = ledger.rows("org_a", DAY, DAY)

    assert row.calls == 4
    assert row.unpriced_calls == 3  # unknown is not zero: the report can say "cost incomplete"
    assert row.cost_usd == pytest.approx(0.0028)


def test_estimated_tokens_are_kept_apart_from_reported_ones(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                event(),
                event(
                    input_tokens=0,
                    output_tokens=0,
                    total_tokens=300,
                    estimated_tokens=300,
                    cost_usd=None,
                ),
            ],
            DAY,
        )
        [row] = ledger.rows("org_a", DAY, DAY)

    assert (row.total_tokens, row.estimated_tokens) == (1500, 300)


def test_replicas_adding_at_the_same_moment_lose_nothing(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn):
        pass  # the table exists before the threads race to use it

    def add_many() -> None:
        with postgres_usage_ledger(conn_string=dsn) as ledger:
            for _ in range(25):
                ledger.add([event()], DAY)

    threads = [threading.Thread(target=add_many) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with postgres_usage_ledger(conn_string=dsn) as ledger:
        [row] = ledger.rows("org_a", DAY, DAY)
    assert (row.calls, row.total_tokens) == (100, 120_000)


def test_the_first_use_on_an_empty_database_creates_the_table(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event()])  # today's date: the default

        [row] = ledger.rows("org_a", date(2000, 1, 1), date(2100, 1, 1))
    assert row.calls == 1


def test_many_requests_through_the_pool_lose_nothing_and_stay_within_its_connections(dsn) -> None:
    from psycopg.conninfo import conninfo_to_dict

    from ai_engineer_lab.persistence.usage_ledger import POOL_MAX

    database = conninfo_to_dict(dsn)["dbname"]
    peak = 0

    def requests() -> None:
        for _ in range(25):
            record_usage([event()], conn_string=dsn)

    threads = [threading.Thread(target=requests) for _ in range(8)]
    for thread in threads:
        thread.start()
    with psycopg.connect(dsn, autocommit=True) as watcher:
        while any(thread.is_alive() for thread in threads):
            peak = max(
                peak,
                watcher.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                    (database,),
                ).fetchone()[0],
            )
    for thread in threads:
        thread.join()

    with postgres_usage_ledger(conn_string=dsn) as ledger:
        [row] = ledger.rows("org_a", date.today(), date.today())
    assert (row.calls, row.total_tokens) == (200, 240_000)  # eight threads, 200 requests, none lost
    assert 0 < peak <= POOL_MAX  # however many requests, the ledger never held more than its share


def test_the_pool_survives_the_server_dropping_its_connections(dsn) -> None:
    from psycopg.conninfo import conninfo_to_dict

    record_usage([event()], conn_string=dsn)
    database = conninfo_to_dict(dsn)["dbname"]
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            (database,),
        )

    record_usage(
        [event()], conn_string=dsn
    )  # the dead connection is replaced, not handed to this request

    with postgres_usage_ledger(conn_string=dsn) as ledger:
        [row] = ledger.rows("org_a", date.today(), date.today())
    assert row.calls == 2


def test_the_summary_groups_five_ways_and_every_group_adds_up_to_the_totals(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                event(user="alice", model="big", project="p1", total_tokens=1000),
                event(user="alice", model="small", project=None, total_tokens=300),
                event(user="bob", model="big", project=None, total_tokens=500),
                event(user="bob", model="big", project="p1", total_tokens=200),
                event(tenant="org_b", user="mallory", total_tokens=99999),  # another organization
            ],
            DAY,
        )
        ledger.add([event(user="alice", total_tokens=700)], NEXT_DAY)
        ledger.add(
            [event(user="alice", total_tokens=5000)], date(2026, 12, 1)
        )  # outside the period
        found = ledger.summary("org_a", DAY, NEXT_DAY)

    assert found["totals"]["total_tokens"] == 2700 and found["totals"]["calls"] == 5
    for key in ("by_day", "by_model", "by_workspace", "by_user", "by_workspace_user"):
        assert sum(row["total_tokens"] for row in found[key]) == 2700, key
    assert [(r["user_id"], r["total_tokens"]) for r in found["by_user"]] == [
        ("alice", 2000),
        ("bob", 700),
    ]
    assert [(r["model"], r["total_tokens"]) for r in found["by_model"]] == [
        ("big", 2400),
        ("small", 300),
    ]
    assert [(r["project_id"], r["total_tokens"]) for r in found["by_workspace"]] == [
        ("", 1500),
        ("p1", 1200),
    ]
    assert [r["day"] for r in found["by_day"]] == [DAY, NEXT_DAY]  # by day, oldest first
    assert len(found["by_workspace_user"]) == 4


def test_the_summary_of_an_organization_with_no_use_is_empty_not_an_error(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        found = ledger.summary("org_nobody", DAY, NEXT_DAY)

    assert found["totals"] == {
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "estimated_tokens": 0,
    }
    assert found["by_user"] == found["by_model"] == found["by_workspace"] == found["by_day"] == []


def test_the_platform_reads_every_organization_with_its_cost_and_its_unpriced_calls(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                event(tenant="org_a", total_tokens=1000, cost_usd=0.5),
                event(tenant="org_a", user="bob", total_tokens=300, cost_usd=None, calls=2),
                event(tenant="org_b", total_tokens=5000, cost_usd=2.0),
            ],
            DAY,
        )
        ledger.add(
            [event(tenant="org_a", total_tokens=700, cost_usd=0.1)], date(2026, 12, 1)
        )  # outside the period
        found = {row["tenant_id"]: row for row in ledger.organizations(DAY, NEXT_DAY)}
        in_order = [row["tenant_id"] for row in ledger.organizations(DAY, NEXT_DAY)]

    assert in_order == ["org_b", "org_a"]  # largest first
    assert (found["org_a"]["total_tokens"], found["org_a"]["calls"]) == (1300, 3)
    assert found["org_a"]["cost_usd"] == pytest.approx(0.5)  # the unpriced calls add no cost...
    assert (
        found["org_a"]["unpriced_calls"] == 2
    )  # ...and are counted, so the cost can be called incomplete
    assert found["org_b"]["unpriced_calls"] == 0


def test_the_platform_reads_every_model_across_organizations_without_its_own(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                event(tenant="org_a", model="luna", total_tokens=1000, cost_usd=0.5),
                event(tenant="org_b", model="luna", total_tokens=500, cost_usd=0.25),
                event(tenant="org_b", model="haiku", total_tokens=200, cost_usd=None, calls=3),
                event(tenant="org_platform", model="luna", total_tokens=99999, cost_usd=9.0),
            ],
            DAY,
        )
        ledger.add([event(tenant="org_a", model="luna", total_tokens=7)], date(2026, 12, 1))
        found = ledger.models(DAY, NEXT_DAY, exclude_tenant="org_platform")
        everything = ledger.models(DAY, NEXT_DAY)

    assert [row["model"] for row in found] == ["luna", "haiku"]  # largest first
    assert (found[0]["total_tokens"], found[0]["cost_usd"]) == (1500, pytest.approx(0.75))
    assert (found[1]["calls"], found[1]["unpriced_calls"]) == (3, 3)
    assert (
        everything[0]["total_tokens"] == 101499
    )  # without the exclusion, the platform's own is in


def test_the_daily_series_per_organization_is_what_a_projection_is_built_from(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                event(tenant="org_a", total_tokens=100, cost_usd=1.0),
                event(tenant="org_a", user="bob", total_tokens=50, cost_usd=0.5),
            ],
            DAY,
        )
        ledger.add(
            [
                event(tenant="org_a", total_tokens=70, cost_usd=0.7),
                event(tenant="org_b", total_tokens=9, cost_usd=0.1),
            ],
            NEXT_DAY,
        )
        rows = ledger.daily_by_tenant(DAY, NEXT_DAY)

    assert [(r["tenant_id"], r["day"], r["total_tokens"]) for r in rows] == [
        ("org_a", DAY, 150),  # two people on one day are one row
        ("org_a", NEXT_DAY, 70),
        ("org_b", NEXT_DAY, 9),
    ]
    assert rows[0]["cost_usd"] == pytest.approx(1.5)


def test_an_organizations_own_summary_reads_no_money_unless_asked(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                event(total_tokens=100, cost_usd=1.0, calls=2),
                event(user="bob", total_tokens=50, cost_usd=None),
            ],
            DAY,
        )
        plain = ledger.summary("org_a", DAY, DAY)
        money = ledger.summary("org_a", DAY, DAY, with_cost=True)

    assert "cost_usd" not in plain["totals"] and "cost_usd" not in plain["by_user"][0]
    assert (
        money["totals"]["cost_usd"] == pytest.approx(1.0) and money["totals"]["unpriced_calls"] == 1
    )
    assert isinstance(money["totals"]["cost_usd"], float)
    assert {r["user_id"]: r["unpriced_calls"] for r in money["by_user"]} == {"alice": 0, "bob": 1}


def test_the_ledger_knows_which_organizations_it_has_recorded(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([event(tenant="org_a")], DAY)

        assert ledger.has_usage("org_a") is True
        assert ledger.has_usage("org_zzz") is False


def test_workspace_names_are_read_for_one_organization_and_are_empty_without_the_table(dsn) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        assert ledger.workspace_names("org_a") == {}  # no workspace table in this database yet
        ledger.connection.execute(
            "CREATE TABLE tenant_projects (tenant_id TEXT, id TEXT, name TEXT)"
        )
        ledger.connection.execute(
            "INSERT INTO tenant_projects VALUES ('org_a', 'p1', 'Finance'), ('org_b', 'p2', 'Secret project')"
        )

        assert ledger.workspace_names("org_a") == {"p1": "Finance"}  # never another organization's
