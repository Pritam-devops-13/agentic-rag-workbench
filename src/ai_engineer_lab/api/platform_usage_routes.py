"""What every organization spent, and where this month will end, for the platform supervisor (docs/platform_operator.md).

Read only. Numbers, never content: tokens, calls and dollars per organization, then per model, workspace and person inside
one organization, from the usage ledger. Dollars are the supervisor's alone (an organization's own screen has none).

The organization in the path must be known to the ledger or to WorkOS (``known_organization`` in
``platform_common.py``): the supervisor cannot use this route to inspect an arbitrary id, and the names
it shows (organization, workspace, person) are display aids read for that organization only.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    org_names_dependency,
    settings_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.platform_common import (
    BudgetSummary,
    TenantId,
    known_organization,
    resolve_org_names,
)
from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.api.usage_routes import Period, Totals, period_days
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.clients.llm import model_ids
from ai_engineer_lab.core.budgets import budget_percent, budget_state
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.projection import Projection, history_start, project_month
from ai_engineer_lab.persistence.limits_store import OrganizationLimits
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])

UsageReader = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.USAGE_READ))]


class MoneyTotals(Totals):
    # The cost of the calls that have a price. ``unpriced_calls`` is how many had none: above 0 the cost is incomplete.
    cost_usd: float = 0.0
    unpriced_calls: int = 0


class Range(BaseModel):
    low: float
    expected: float
    high: float


class MonthProjection(BaseModel):
    month: str
    remaining_days: int
    # The full days the rate is averaged over; 0 means there is no history yet and the figures are month to date.
    basis_days: int
    month_to_date_tokens: int
    tokens: Range
    month_to_date_cost_usd: float
    cost_usd: Range
    # Some call this month had no price, so the cost (and its projection) leaves it out.
    cost_incomplete: bool
    # Dollars spent on each day of the month so far, the 1st first and today last (a quiet day is 0): what the cost chart is
    # drawn from. Empty on a list of organizations, where only the totals are needed.
    daily_cost_usd: list[float] = []


class OrganizationUsage(BaseModel):
    tenant_id: str
    name: str | None
    totals: MoneyTotals
    projection: MonthProjection
    # None: no monthly budget is set for this organization.
    budget: BudgetSummary | None = None


class PlatformUsage(BaseModel):
    period: Period
    first: date
    last: date
    totals: MoneyTotals
    projection: MonthProjection
    # Every model's use across all organizations (the platform's own left out), largest first.
    by_model: list[ModelMoney] = []
    organizations: list[OrganizationUsage]
    # False when some organization's name could not be read: its id is shown instead.
    names_complete: bool


class DayMoney(MoneyTotals):
    day: date


class ModelMoney(MoneyTotals):
    model: str
    # What its provider calls it (claude-haiku-5-5); null for a model made by hand, or one no longer configured.
    model_id: str | None = None


class WorkspaceMoney(MoneyTotals):
    project_id: str | None
    name: str | None


class UserMoney(MoneyTotals):
    user_id: str
    name: str | None


class WorkspaceUserMoney(MoneyTotals):
    project_id: str | None
    user_id: str
    name: str | None


class OrganizationDetail(BaseModel):
    tenant_id: str
    name: str | None
    period: Period
    first: date
    last: date
    totals: MoneyTotals
    projection: MonthProjection
    # The monthly budget the supervisor set for it (None: none), for the cost chart's budget line.
    budget: BudgetSummary | None = None
    by_day: list[DayMoney]
    by_model: list[ModelMoney]
    by_workspace: list[WorkspaceMoney]
    by_user: list[UserMoney]
    by_workspace_user: list[WorkspaceUserMoney]
    names_complete: bool


def _today() -> date:
    return datetime.now(UTC).date()


def _money(row: dict[str, Any]) -> dict[str, Any]:
    fields = list(MoneyTotals.model_fields)
    return {
        name: (float(row.get(name) or 0) if name == "cost_usd" else int(row.get(name) or 0))
        for name in fields
    }


def _range(p: Projection) -> Range:
    return Range(low=round(p.low, 6), expected=round(p.expected, 6), high=round(p.high, 6))


def _projection(
    daily: list[dict[str, Any]], today: date, *, series: bool = False
) -> MonthProjection:
    """The month projection from daily rows (``day``, ``total_tokens``, ``cost_usd``, ``unpriced_calls``). ``series`` also
    returns the cost of each day so far this month, for a chart."""
    tokens: dict[date, float] = defaultdict(float)
    cost: dict[date, float] = defaultdict(float)
    incomplete = False
    for row in daily:
        day: date = row["day"]
        tokens[day] += float(row.get("total_tokens") or 0)
        cost[day] += float(row.get("cost_usd") or 0)
        if (day.year, day.month) == (today.year, today.month) and (
            row.get("unpriced_calls") or 0
        ) > 0:
            incomplete = True
    by_tokens = project_month(tokens, today)
    by_cost = project_month(cost, today)
    return MonthProjection(
        month=f"{today.year:04d}-{today.month:02d}",
        remaining_days=by_tokens.remaining_days,
        basis_days=max(by_tokens.basis_days, by_cost.basis_days),
        month_to_date_tokens=round(by_tokens.month_to_date),
        tokens=_range(by_tokens),
        month_to_date_cost_usd=round(by_cost.month_to_date, 6),
        cost_usd=_range(by_cost),
        cost_incomplete=incomplete,
        daily_cost_usd=[
            round(cost.get(date(today.year, today.month, n), 0.0), 6)
            for n in range(1, today.day + 1)
        ]
        if series
        else [],
    )


def _models(
    ledger: Any, first: date, last: date, platform_org: str, ids: dict[str, str]
) -> list[ModelMoney]:
    """Use by model across all organizations. Losing it costs the chart beside the table, never the usage."""
    try:
        return [
            ModelMoney(model=row["model"], model_id=ids.get(row["model"]), **_money(row))
            for row in ledger.models(first, last, exclude_tenant=platform_org)
        ]
    except Exception as exc:
        logger.warning("platform usage: models unavailable: %s", type(exc).__name__)
        return []


def _budget(limits: OrganizationLimits | None, projection: MonthProjection) -> BudgetSummary | None:
    if limits is None or limits.monthly_budget_usd is None:
        return None
    spent = projection.month_to_date_cost_usd
    return BudgetSummary(
        monthly_budget_usd=limits.monthly_budget_usd,
        mode=limits.budget_mode,
        spent_usd=spent,
        percent=budget_percent(spent, limits.monthly_budget_usd),
        state=budget_state(spent, limits.monthly_budget_usd),
    )


def _all_limits(store: Any) -> dict[str, OrganizationLimits]:
    """Every organization's limits; unreadable limits cost the budget column, never the usage."""
    try:
        return store.all_organizations()
    except Exception as exc:
        logger.warning("platform usage: limits unavailable: %s", type(exc).__name__)
        return {}


def _organization_names(names: Any, ids: list[str]) -> tuple[dict[str, str], bool]:
    return resolve_org_names(names, ids)


@router.get("/usage", response_model=PlatformUsage)
def platform_usage(
    user: UsageReader,
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    store: Annotated[Any, Depends(limits_store_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
    period: Annotated[Period, Query()] = "month",
) -> PlatformUsage:
    """Every organization's use and cost over ``period`` (UTC days, ending today), with this month's projection."""
    today = _today()
    first, last = period_days(period, today)
    found = ledger.organizations(first, last)
    daily = ledger.daily_by_tenant(history_start(today), today)

    by_tenant: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in daily:
        by_tenant[row["tenant_id"]].append(row)

    ids = [row["tenant_id"] for row in found if row["tenant_id"] != user.tenant_id]
    # The month's projection covers every organization with use this month, whichever period the tables show.
    everyone = [t for t in by_tenant if t != user.tenant_id]
    organization_names, complete = _organization_names(names, ids)
    limits = _all_limits(store)

    totals: dict[str, Any] = dict.fromkeys(MoneyTotals.model_fields, 0)
    totals["cost_usd"] = 0.0
    organizations = []
    for row in found:
        if row["tenant_id"] == user.tenant_id:
            continue  # the platform organization holds no customer data
        money = _money(row)
        for key, value in money.items():
            totals[key] += value
        projection = _projection(by_tenant.get(row["tenant_id"], []), today)
        organizations.append(
            OrganizationUsage(
                tenant_id=row["tenant_id"],
                name=organization_names.get(row["tenant_id"]),
                totals=MoneyTotals(**money),
                projection=projection,
                budget=_budget(limits.get(row["tenant_id"]), projection),
            )
        )

    return PlatformUsage(
        period=period,
        first=first,
        last=last,
        totals=MoneyTotals(**totals),
        projection=_projection([r for i in everyone for r in by_tenant[i]], today, series=True),
        by_model=_models(ledger, first, last, user.tenant_id, model_ids(settings)),
        organizations=organizations,
        names_complete=complete,
    )


@router.get("/organizations/{tenant_id}/usage", response_model=OrganizationDetail)
def organization_detail(
    tenant_id: TenantId,
    request: Request,
    user: UsageReader,
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    store: Annotated[Any, Depends(limits_store_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
    period: Annotated[Period, Query()] = "month",
) -> OrganizationDetail:
    """One organization's use and cost over ``period``: per day, model, workspace and person, with this month's projection."""
    known_organization(
        tenant_id, user, ledger, names
    )  # a 404 for one that does not exist; a new customer is fine
    today = _today()
    first, last = period_days(period, today)
    found = ledger.summary(tenant_id, first, last, with_cost=True)
    ids = model_ids(settings)
    series = ledger.summary(tenant_id, history_start(today), today, with_cost=True)["by_day"]

    organization_names, complete = _organization_names(names, [tenant_id])
    projection = _projection(series, today, series=True)
    workspaces = ledger.workspace_names(tenant_id)
    people: dict[str, str] = {}
    directory = getattr(request.app.state, "org_directory", None)
    if directory is not None:
        try:
            people = {m.user_id: m.name for m in run_sync(directory.members, tenant_id)}
        except Exception as exc:
            logger.warning("platform usage: people names unavailable: %s", type(exc).__name__)
            complete = False
    else:
        complete = False

    days = {row["day"]: _money(row) for row in found["by_day"]}
    every_day = [first + timedelta(days=n) for n in range((last - first).days + 1)]

    def workspace(project_id: str | None) -> tuple[str | None, str | None]:
        project_id = project_id or None  # the ledger's "no workspace" is an empty string
        return project_id, workspaces.get(project_id) if project_id else None

    return OrganizationDetail(
        tenant_id=tenant_id,
        name=organization_names.get(tenant_id),
        period=period,
        first=first,
        last=last,
        totals=MoneyTotals(**_money(found["totals"])),
        projection=projection,
        budget=_budget(_all_limits(store).get(tenant_id), projection),
        by_day=[DayMoney(day=d, **days.get(d, {})) for d in every_day],
        by_model=[
            ModelMoney(model=r["model"], model_id=ids.get(r["model"]), **_money(r))
            for r in found["by_model"]
        ],
        by_workspace=[
            WorkspaceMoney(
                project_id=workspace(r["project_id"])[0],
                name=workspace(r["project_id"])[1],
                **_money(r),
            )
            for r in found["by_workspace"]
        ],
        by_user=[
            UserMoney(user_id=r["user_id"], name=people.get(r["user_id"]), **_money(r))
            for r in found["by_user"]
        ],
        by_workspace_user=[
            WorkspaceUserMoney(
                project_id=workspace(r["project_id"])[0],
                user_id=r["user_id"],
                name=people.get(r["user_id"]),
                **_money(r),
            )
            for r in found["by_workspace_user"]
        ],
        names_complete=complete,
    )
