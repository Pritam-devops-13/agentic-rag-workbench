"""How limits are shown, to the platform supervisor and to an organization's administrator (docs/limits.md): one set of
shapes and one calculation, so the two screens can never disagree about where an organization stands."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from ai_engineer_lab.core.budgets import budget_percent, budget_state
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import OrganizationLimits, TenantLimits
from ai_engineer_lab.persistence.usage_ledger import NO_WORKSPACE


def offered_models(settings: Settings) -> list[str]:
    """Every model endpoint the platform offers (falling back to ``llm_model`` when unset)."""
    return list(settings.llm_endpoints) or [settings.llm_model]


def effective_models(
    own: list[str] | None, default: list[str] | None, offered: list[str]
) -> tuple[list[str], str]:
    """Return ``(models, source)`` where ``source`` is ``'organization'``, ``'default'``, or ``'all'``."""
    if own is not None:
        return list(own), "organization"
    if default is not None:
        return list(default), "default"
    return list(offered), "all"


def is_over_allocated(allocated: float, budget: float | None) -> bool:
    """True when workspace shares exceed the organization's monthly budget (at display precision)."""
    return budget is not None and round(allocated, 4) > round(budget, 4)


class OrganizationLimitsView(BaseModel):
    monthly_budget_usd: float | None
    budget_mode: str
    tokens_per_minute: int | None
    # None: every model the platform offers.
    allowed_models: list[str] | None


class BudgetStatus(BaseModel):
    spent_usd: float
    percent: float | None
    # none (no budget), ok, warning (80% or more), over (100% or more)
    state: str


class ShareLine(BaseModel):
    # None: spend that is in no workspace ("everything else").
    project_id: str | None
    name: str | None
    share_usd: float | None
    spent_usd: float
    percent: float | None
    state: str


class AuditLine(BaseModel):
    id: int
    at: datetime
    actor_id: str
    # The person's name, where the screen is the supervisor's and WorkOS knows them; None otherwise (the id is never a name).
    actor_name: str | None = None
    actor_role: str
    # "organization" or "workspace" (see ``workspace_id``, None for "everything else").
    about: str
    workspace_id: str | None
    field: str
    before: Any
    after: Any


def organization_view(limits: OrganizationLimits) -> OrganizationLimitsView:
    return OrganizationLimitsView(
        monthly_budget_usd=limits.monthly_budget_usd,
        budget_mode=limits.budget_mode,
        tokens_per_minute=limits.tokens_per_minute,
        allowed_models=list(limits.allowed_models) if limits.allowed_models is not None else None,
    )


def budget_status(limits: OrganizationLimits, spend: Mapping[str, float]) -> BudgetStatus:
    spent = round(sum(spend.values()), 4)
    budget = limits.monthly_budget_usd
    return BudgetStatus(
        spent_usd=spent, percent=budget_percent(spent, budget), state=budget_state(spent, budget)
    )


def share_lines(
    limits: TenantLimits, spend: Mapping[str, float], workspaces: Mapping[str, str]
) -> list[ShareLine]:
    """One line per workspace the organization has (or has spent in, or holds a share for), then "everything else"."""
    known = {*workspaces, *spend, *limits.shares} - {NO_WORKSPACE}
    lines = []
    for project_id in sorted(known, key=lambda i: (workspaces.get(i, i).lower(), i)):
        lines.append(
            _line(
                project_id,
                workspaces.get(project_id),
                limits.shares.get(project_id),
                spend.get(project_id, 0.0),
            )
        )
    lines.append(_line(None, None, limits.shares.get(NO_WORKSPACE), spend.get(NO_WORKSPACE, 0.0)))
    return lines


def _line(project_id: str | None, name: str | None, share: float | None, spent: float) -> ShareLine:
    return ShareLine(
        project_id=project_id,
        name=name,
        share_usd=share,
        spent_usd=round(spent, 4),
        percent=budget_percent(spent, share),
        state=budget_state(spent, share),
    )


def audit_lines(rows: Iterable[Mapping[str, Any]]) -> list[AuditLine]:
    lines = []
    for row in rows:
        subject: str = row["subject"]
        workspace = subject.removeprefix("workspace:") if subject.startswith("workspace:") else None
        lines.append(
            AuditLine(
                id=row["id"],
                at=row["at"],
                actor_id=row["actor_id"],
                actor_role=row["actor_role"],
                about="organization" if workspace is None else "workspace",
                workspace_id=workspace or None,
                field=row["field"],
                before=row["before"],
                after=row["after"],
            )
        )
    return lines
