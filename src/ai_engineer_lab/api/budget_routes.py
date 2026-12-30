"""An organization's administrator splits the monthly budget the platform set into shares for its workspaces
(docs/limits.md).

They see the organization's own limits (budget, mode, tokens per minute, models) but cannot change them: those are the
platform supervisor's. What they decide is the split: a share for each workspace they want to cap, and one more for
everything that is not in a workspace (personal chat and questions put to the whole organization's documents).

* The shares can never add up to more than the monthly budget, and there must be a budget to split.
* A share is a cap, not a reservation. A workspace with no share is held only by the organization's budget.
* The organization's budget always applies, so the lower limit blocks.
* Every change is audited with the administrator's id, and takes effect at once on this process and within seconds on the
  others. The organization is always the verified session's.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    tenant_document_store_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.limits_enforcement import get_enforcer
from ai_engineer_lab.api.limits_views import (
    AuditLine,
    BudgetStatus,
    OrganizationLimitsView,
    ShareLine,
    audit_lines,
    budget_status,
    is_over_allocated,
    organization_view,
    share_lines,
)
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.persistence.limits_store import (
    MAX_BUDGET_USD,
    LimitError,
    LimitsStore,
)
from ai_engineer_lab.persistence.usage_ledger import NO_WORKSPACE, UsageLedger
from ai_engineer_lab.rag.tenant_store import TenantPgVectorStore

router = APIRouter(prefix="/org", tags=["organization"])

Admin = Annotated[AuthenticatedUser, Depends(require(Action.ORG_BUDGET_MANAGE))]
Store = Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)]
AUDIT_SHOWN = 25


class ShareInput(BaseModel):
    # None: everything that is not in a workspace.
    project_id: str | None = Field(default=None, max_length=128)
    amount_usd: float = Field(ge=0, le=MAX_BUDGET_USD)


class SharesBody(BaseModel):
    """The whole split. A workspace left out has no share."""

    shares: list[ShareInput] = Field(max_length=500)


class BudgetResponse(BaseModel):
    limits: OrganizationLimitsView
    status: BudgetStatus
    shares: list[ShareLine]
    allocated_usd: float
    # The models the organization may use: its own list, else the platform's default; None is every model the platform offers.
    effective_models: list[str] | None
    # What the budget has left to give out (negative when the shares add up to more than it, which happens when the
    # platform lowers the budget after the split was made).
    unallocated_usd: float | None
    over_allocated: bool
    audit: list[AuditLine]


def _view(
    user: AuthenticatedUser, store: LimitsStore, ledger: UsageLedger, docs: TenantPgVectorStore
) -> BudgetResponse:
    limits = store.get(user.tenant_id)
    today = datetime.now(UTC).date()
    spend = ledger.month_spend(user.tenant_id, today.replace(day=1), today)
    workspaces = {p.project_id: p.name for p in docs.list_projects()}
    budget = limits.organization.monthly_budget_usd
    own = limits.organization.allowed_models
    effective = own if own is not None else store.get_platform_models()
    return BudgetResponse(
        limits=organization_view(limits.organization),
        status=budget_status(limits.organization, spend),
        shares=share_lines(limits, spend, workspaces),
        allocated_usd=limits.allocated,
        effective_models=list(effective) if effective is not None else None,
        unallocated_usd=None if budget is None else round(budget - limits.allocated, 4),
        over_allocated=is_over_allocated(limits.allocated, budget),
        audit=audit_lines(store.audit(user.tenant_id, limit=AUDIT_SHOWN)),
    )


@router.get("/budget", response_model=BudgetResponse)
def read_budget(
    user: Admin,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    docs: Store,
) -> BudgetResponse:
    """The organization's limits, where it stands this month, and the split among its workspaces. Administrators only."""
    return _view(user, store, ledger, docs)


@router.put("/budget/shares", response_model=BudgetResponse)
def write_shares(
    body: SharesBody,
    request: Request,
    user: Admin,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    docs: Store,
) -> BudgetResponse:
    """Replace the split. The shares must add up to no more than the monthly budget; a workspace left out has no share."""
    shares: dict[str, float] = {}
    for item in body.shares:
        key = item.project_id or NO_WORKSPACE
        if key in shares:
            raise HTTPException(422, "A workspace was given two shares.")
        shares[key] = item.amount_usd
    try:
        store.replace_shares(
            user.tenant_id,
            shares,
            actor_id=user.user_id,
            valid_projects=[p.project_id for p in docs.list_projects()],
            request_id=getattr(request.state, "request_id", None),
        )
    except LimitError as exc:
        raise HTTPException(422, str(exc)) from exc
    get_enforcer().invalidate(user.tenant_id)
    return _view(user, store, ledger, docs)
