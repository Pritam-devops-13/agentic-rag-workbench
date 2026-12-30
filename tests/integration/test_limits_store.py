"""The limits store on a real PostgreSQL: the rules, the audit log that cannot be edited, and enforcement from real spend."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime

import pytest

from ai_engineer_lab.api.limits_enforcement import Enforcer
from ai_engineer_lab.persistence.limits_store import (
    LimitError,
    OrganizationLimits,
    pooled_limits_store,
    postgres_limits_store,
)
from ai_engineer_lab.persistence.usage_ledger import (
    UsageEvent,
    close_usage_pools,
    pooled_usage_ledger,
    postgres_usage_ledger,
)

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")

ORG = "org_a"


@pytest.fixture
def dsn(it_postgres):
    from psycopg.conninfo import make_conninfo

    name = f"limits_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(it_postgres, dbname=name)
        finally:
            close_usage_pools()
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def fields(audit):
    return sorted(
        ((a["subject"], a["field"], a["before"], a["after"], a["actor_role"]) for a in audit),
        key=repr,
    )


# ── the supervisor's limits ──────────────────────────────────────────────────


def test_an_organization_with_nothing_set_has_no_limits(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        limits = store.get(ORG)

    assert (
        limits.organization == OrganizationLimits()
        and limits.shares == {}
        and limits.allocated == 0
    )


def test_limits_are_saved_and_each_changed_field_is_one_audit_row_with_before_and_after(
    dsn,
) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        saved = store.set_organization(
            ORG,
            OrganizationLimits(
                monthly_budget_usd=100.0,
                budget_mode="soft",
                tokens_per_minute=5000,
                allowed_models=("haiku",),
            ),
            actor_id="user_s",
            request_id="req-1",
        )
        audit = store.audit(ORG)

    assert saved.organization == OrganizationLimits(100.0, "soft", 5000, ("haiku",))
    assert saved.updated_by == "user_s"
    assert fields(audit) == [
        ("organization", "allowed_models", None, ["haiku"], "supervisor"),
        ("organization", "budget_mode", "hard", "soft", "supervisor"),
        ("organization", "monthly_budget_usd", None, 100.0, "supervisor"),
        ("organization", "tokens_per_minute", None, 5000, "supervisor"),
    ]
    assert {a["request_id"] for a in audit} == {"req-1"} and {a["actor_id"] for a in audit} == {
        "user_s"
    }


def test_saving_the_same_limits_again_adds_nothing_to_the_audit_and_a_change_adds_only_what_changed(
    dsn,
) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        first = OrganizationLimits(monthly_budget_usd=100.0)
        store.set_organization(ORG, first, actor_id="u")
        store.set_organization(ORG, first, actor_id="u")
        assert len(store.audit(ORG)) == 1

        store.set_organization(ORG, OrganizationLimits(monthly_budget_usd=150.0), actor_id="u2")
        newest = store.audit(ORG)[0]

    assert (newest["field"], newest["before"], newest["after"], newest["actor_id"]) == (
        "monthly_budget_usd",
        100.0,
        150.0,
        "u2",
    )


@pytest.mark.parametrize(
    "limits",
    [
        OrganizationLimits(monthly_budget_usd=-1.0),
        OrganizationLimits(budget_mode="never"),
        OrganizationLimits(tokens_per_minute=0),
        OrganizationLimits(allowed_models=()),
    ],
)
def test_limits_that_make_no_sense_are_refused_and_leave_no_trace(dsn, limits) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with pytest.raises(LimitError):
            store.set_organization(ORG, limits, actor_id="u")

        assert store.audit(ORG) == [] and store.get(ORG).organization == OrganizationLimits()


def test_one_organizations_limits_are_never_anothers(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        store.set_organization(ORG, OrganizationLimits(monthly_budget_usd=1.0), actor_id="u")
        store.set_organization("org_b", OrganizationLimits(tokens_per_minute=7), actor_id="u")

        assert store.get(ORG).organization.tokens_per_minute is None
        assert store.get("org_b").organization.monthly_budget_usd is None
        assert [a["subject"] for a in store.audit("org_b")] == ["organization"]
        assert set(store.all_organizations()) == {ORG, "org_b"}


# ── the administrator's split ────────────────────────────────────────────────


def with_budget(store, budget=100.0) -> None:
    store.set_organization(
        ORG, OrganizationLimits(monthly_budget_usd=budget), actor_id="supervisor"
    )


def test_shares_are_saved_audited_as_the_administrator_and_replace_the_whole_split(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store)
        store.replace_shares(
            ORG,
            {"p1": 40.0, "": 10.0},
            actor_id="admin",
            valid_projects=["p1", "p2"],
            request_id="r2",
        )
        assert store.get(ORG).shares == {"p1": 40.0, "": 10.0} and store.get(ORG).allocated == 50.0

        store.replace_shares(ORG, {"p2": 20.0}, actor_id="admin2", valid_projects=["p1", "p2"])
        shares = store.get(ORG).shares
        audit = [a for a in store.audit(ORG) if a["actor_role"] == "admin"]

    assert shares == {"p2": 20.0}  # p1 and the "everything else" share were left out: removed
    assert fields(audit) == sorted(
        [
            ("workspace:p1", "monthly_budget_usd", None, 40.0, "admin"),
            ("workspace:", "monthly_budget_usd", None, 10.0, "admin"),
            ("workspace:p1", "monthly_budget_usd", 40.0, None, "admin"),
            ("workspace:", "monthly_budget_usd", 10.0, None, "admin"),
            ("workspace:p2", "monthly_budget_usd", None, 20.0, "admin"),
        ],
        key=repr,
    )


def test_shares_can_never_add_up_to_more_than_the_budget_and_a_refusal_changes_nothing(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store, 100.0)
        store.replace_shares(ORG, {"p1": 60.0}, actor_id="admin", valid_projects=["p1", "p2"])

        with pytest.raises(LimitError, match="more than the organization's monthly budget"):
            store.replace_shares(
                ORG, {"p1": 60.0, "p2": 40.01}, actor_id="admin", valid_projects=["p1", "p2"]
            )
        store.replace_shares(
            ORG, {"p1": 60.0, "p2": 40.0}, actor_id="admin", valid_projects=["p1", "p2"]
        )  # exactly the budget is fine

        assert store.get(ORG).shares == {"p1": 60.0, "p2": 40.0}
        assert (
            len([a for a in store.audit(ORG) if a["actor_role"] == "admin"]) == 2
        )  # p1 once, p2 once: the refusal left no row


def test_there_is_nothing_to_split_without_a_budget(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with pytest.raises(LimitError, match="no monthly budget"):
            store.replace_shares(ORG, {"p1": 1.0}, actor_id="admin", valid_projects=["p1"])

        store.replace_shares(
            ORG, {}, actor_id="admin", valid_projects=["p1"]
        )  # clearing an empty split is fine


def test_a_share_for_a_workspace_that_does_not_exist_is_refused(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store)

        with pytest.raises(LimitError, match="does not exist"):
            store.replace_shares(ORG, {"p_nope": 1.0}, actor_id="admin", valid_projects=["p1"])


def test_the_budget_may_be_lowered_below_the_shares_and_the_store_says_so_rather_than_changing_them(
    dsn,
) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store, 100.0)
        store.replace_shares(ORG, {"p1": 80.0}, actor_id="admin", valid_projects=["p1"])

        lowered = store.set_organization(
            ORG, OrganizationLimits(monthly_budget_usd=50.0), actor_id="supervisor"
        )

    assert (
        lowered.shares == {"p1": 80.0}
        and lowered.allocated > lowered.organization.monthly_budget_usd
    )


def test_two_administrators_saving_at_once_never_leave_shares_above_the_budget(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store, 100.0)
    outcomes: list[str] = []

    def save(share: float) -> None:
        with postgres_limits_store(conn_string=dsn) as own:
            try:
                own.replace_shares(ORG, {"p1": share}, actor_id="admin", valid_projects=["p1"])
                outcomes.append("saved")
            except LimitError:
                outcomes.append("refused")

    threads = [
        threading.Thread(target=save, args=(share,)) for share in (60.0, 70.0, 99.0, 100.0, 101.0)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with postgres_limits_store(conn_string=dsn) as store:
        assert store.get(ORG).allocated <= 100.0
    assert outcomes.count("refused") == 1  # only the share above the budget


# ── the audit log ────────────────────────────────────────────────────────────


def test_the_audit_log_cannot_be_edited_or_emptied(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store)

        with pytest.raises(psycopg.errors.RaiseException, match="append only"):
            store.connection.execute("UPDATE limits_audit SET actor_id = 'someone else'")
        with pytest.raises(psycopg.errors.RaiseException, match="append only"):
            store.connection.execute("DELETE FROM limits_audit")
        with pytest.raises(psycopg.errors.RaiseException, match="append only"):
            store.connection.execute("TRUNCATE limits_audit")

        assert len(store.audit(ORG)) == 1


def test_the_audit_log_is_read_newest_first_a_page_at_a_time(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        for budget in (10.0, 20.0, 30.0, 40.0, 50.0):
            with_budget(store, budget)
        page = store.audit(ORG, limit=2)
        older = store.audit(ORG, limit=2, before=page[-1]["id"])

    assert [a["after"] for a in page] == [50.0, 40.0]
    assert [a["after"] for a in older] == [30.0, 20.0]


# ── enforcement from real rows ───────────────────────────────────────────────


def real_enforcer(dsn) -> Enforcer:
    def limits(tenant):
        with pooled_limits_store(conn_string=dsn) as store:
            return store.get(tenant)

    def spend(tenant):
        today = datetime.now(UTC).date()
        with pooled_usage_ledger(conn_string=dsn) as ledger:
            return ledger.month_spend(tenant, today.replace(day=1), today)

    return Enforcer(limits, spend, clock=lambda: 0.0)


def spent(dsn, project: str | None, dollars: float, *, priced: bool = True) -> None:
    with postgres_usage_ledger(conn_string=dsn) as ledger:
        ledger.add(
            [
                UsageEvent(
                    ORG,
                    "u1",
                    "luna",
                    "chat",
                    project_id=project,
                    total_tokens=100,
                    cost_usd=dollars if priced else None,
                )
            ],
            date.today(),
        )


def test_a_hard_budget_refuses_once_the_real_spend_reaches_it_and_unpriced_calls_do_not_count(
    dsn,
) -> None:
    from fastapi import HTTPException

    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store, 10.0)
    spent(dsn, None, 4.0)
    spent(dsn, "p1", 5.0)
    spent(
        dsn, None, 0.0, priced=False
    )  # a call on a model with no price adds nothing: a budget cannot count what was never priced
    real_enforcer(dsn).check(ORG, None, None)  # 9 of 10: allowed

    spent(dsn, "p1", 1.0)

    with pytest.raises(HTTPException) as refused:
        real_enforcer(dsn).check(ORG, None, None)
    assert refused.value.status_code == 429


def test_a_workspace_share_is_enforced_from_the_real_rows(dsn) -> None:
    from fastapi import HTTPException

    with postgres_limits_store(conn_string=dsn) as store:
        with_budget(store, 100.0)
        store.replace_shares(ORG, {"p1": 5.0}, actor_id="admin", valid_projects=["p1", "p2"])
    spent(dsn, "p1", 5.0)
    spent(dsn, "p2", 20.0)

    with pytest.raises(HTTPException):
        real_enforcer(dsn).check(ORG, "p1", None)
    real_enforcer(dsn).check(
        ORG, "p2", None
    )  # no share of its own: only the organization's budget holds it


def test_the_pool_serves_the_limits_store_and_the_ledger_together(dsn) -> None:
    with pooled_limits_store(conn_string=dsn) as store:
        store.set_organization(ORG, OrganizationLimits(tokens_per_minute=9), actor_id="u")
    with pooled_usage_ledger(conn_string=dsn) as ledger:
        ledger.add([UsageEvent(ORG, "u", "luna", "chat", total_tokens=1)], date.today())
    with pooled_limits_store(conn_string=dsn) as store:
        assert store.get(ORG).organization.tokens_per_minute == 9


# ── the platform's default models ────────────────────────────────────────────


def test_the_platform_default_models_start_as_every_model_and_are_saved_and_audited(dsn) -> None:
    from ai_engineer_lab.persistence.limits_store import PLATFORM_SCOPE

    with postgres_limits_store(conn_string=dsn) as store:
        assert store.get_platform_models() is None

        store.set_platform_models(["haiku", "haiku", "luna"], actor_id="user_s", request_id="r1")
        assert store.get_platform_models() == ("haiku", "luna")  # duplicates dropped, order kept

        store.set_platform_models(
            ["haiku", "luna"], actor_id="user_s"
        )  # the same again: nothing to record
        store.set_platform_models(None, actor_id="user_s2")
        audit = store.audit(PLATFORM_SCOPE)

    assert [(a["subject"], a["field"], a["before"], a["after"], a["actor_id"]) for a in audit] == [
        ("platform", "default_models", ["haiku", "luna"], None, "user_s2"),
        ("platform", "default_models", None, ["haiku", "luna"], "user_s"),
    ]
    assert {a["actor_role"] for a in audit} == {"supervisor"}


@pytest.mark.parametrize("models", [[], [""], ["x" * 129]])
def test_a_default_that_makes_no_sense_is_refused_and_leaves_no_trace(dsn, models) -> None:
    from ai_engineer_lab.persistence.limits_store import PLATFORM_SCOPE

    with postgres_limits_store(conn_string=dsn) as store:
        with pytest.raises(LimitError):
            store.set_platform_models(models, actor_id="u")

        assert store.get_platform_models() is None and store.audit(PLATFORM_SCOPE) == []


def test_the_platform_default_is_not_mixed_up_with_an_organizations_own_list(dsn) -> None:
    with postgres_limits_store(conn_string=dsn) as store:
        store.set_platform_models(["haiku"], actor_id="u")
        store.set_organization(ORG, OrganizationLimits(allowed_models=("luna",)), actor_id="u")

        assert store.get(ORG).organization.allowed_models == ("luna",)
        assert store.get_platform_models() == ("haiku",)
        assert [a["subject"] for a in store.audit(ORG)] == [
            "organization"
        ]  # the platform change is not in an organization's log
