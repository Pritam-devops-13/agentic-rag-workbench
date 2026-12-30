"""What the caller's own organization spent, for its administrators (docs/usage_ledger.md).

Tokens and calls, per workspace, per person and per model, over a period. Never a dollar figure (money is the platform
supervisor's and the budgets' to show) and never anything that was asked or answered: the ledger holds counts only.

The organization is always the verified session's, never a parameter, so no route here can read another organization's
numbers.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import settings_dependency, usage_ledger_dependency
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.clients.llm import model_ids
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

router = APIRouter(prefix="/org", tags=["organization"])

Period = Literal["today", "7d", "30d", "month"]


class Totals(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    # Of the total, the tokens the provider did not break down (a rough estimate, or a total with no split).
    estimated_tokens: int = 0


class DayUsage(Totals):
    day: date


class ModelUsage(Totals):
    model: str
    # What its provider calls it (claude-haiku-5-5); null for a model made by hand, or one no longer configured.
    model_id: str | None = None


class WorkspaceUsage(Totals):
    # None: spend made in no workspace (personal chat, a question to the whole organization's documents).
    project_id: str | None


class UserUsage(Totals):
    user_id: str


class WorkspaceUserUsage(Totals):
    project_id: str | None
    user_id: str


class OrgUsage(BaseModel):
    period: Period
    first: date
    last: date
    totals: Totals
    by_day: list[DayUsage]
    by_model: list[ModelUsage]
    by_workspace: list[WorkspaceUsage]
    by_user: list[UserUsage]
    by_workspace_user: list[WorkspaceUserUsage]


def _today() -> date:
    return datetime.now(UTC).date()


def period_days(period: Period, today: date) -> tuple[date, date]:
    """The first and last UTC day of ``period``, ending today."""
    if period == "today":
        return today, today
    if period == "7d":
        return today - timedelta(days=6), today
    if period == "30d":
        return today - timedelta(days=29), today
    return today.replace(day=1), today


def _measures(row: dict) -> dict[str, int]:
    return {name: int(row.get(name) or 0) for name in Totals.model_fields}


def _workspace(project_id: str | None) -> str | None:
    """The ledger's "no workspace" is an empty string; the API says null."""
    return project_id or None


@router.get("/usage", response_model=OrgUsage)
def organization_usage(
    user: Annotated[AuthenticatedUser, Depends(require(Action.ORG_USAGE_READ))],
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
    period: Annotated[Period, Query()] = "month",
) -> OrgUsage:
    """The organization's token use over ``period`` (UTC days, ending today). Administrators only."""
    first, last = period_days(period, _today())
    found = ledger.summary(user.tenant_id, first, last)
    ids = model_ids(settings)

    by_day = {row["day"]: _measures(row) for row in found["by_day"]}
    days = [
        first + timedelta(days=n) for n in range((last - first).days + 1)
    ]  # a quiet day is a zero, not a gap

    return OrgUsage(
        period=period,
        first=first,
        last=last,
        totals=Totals(**_measures(found["totals"])),
        by_day=[DayUsage(day=day, **by_day.get(day, {})) for day in days],
        by_model=[
            ModelUsage(model=r["model"], model_id=ids.get(r["model"]), **_measures(r))
            for r in found["by_model"]
        ],
        by_workspace=[
            WorkspaceUsage(project_id=_workspace(r["project_id"]), **_measures(r))
            for r in found["by_workspace"]
        ],
        by_user=[UserUsage(user_id=r["user_id"], **_measures(r)) for r in found["by_user"]],
        by_workspace_user=[
            WorkspaceUserUsage(
                project_id=_workspace(r["project_id"]), user_id=r["user_id"], **_measures(r)
            )
            for r in found["by_workspace_user"]
        ],
    )
