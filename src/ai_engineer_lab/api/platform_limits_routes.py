"""Setting an organization's limits, for the platform supervisor (docs/limits.md).

The supervisor sets, per organization: a monthly budget in dollars (hard: refuse at 100%; soft: never refuse, flagged on
their screen), tokens per minute, and the models it may use. The organization's administrator then splits the budget into
shares for its workspaces (``/org/budget``); the supervisor reads those shares here but cannot change them.

Every change is audited (``limits_audit``), and takes effect immediately on this process and within the cache TTL
on other replicas. A limit is only ever shown as set once it is saved: a database that cannot be written is a 503,
never a silent success.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    org_names_dependency,
    settings_dependency,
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
    offered_models,
    organization_view,
    share_lines,
)
from ai_engineer_lab.api.platform_common import TenantId, known_organization
from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import (
    MAX_BUDGET_USD,
    MAX_TOKENS_PER_MINUTE,
    PLATFORM_SCOPE,
    LimitError,
    LimitsStore,
    OrganizationLimits,
)
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])

LimitsReader = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.LIMITS_READ))]
LimitsWriter = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.LIMITS_WRITE))]
AUDIT_SHOWN = 25


class LimitsBody(BaseModel):
    """What the supervisor sets. A field left out or null is no limit (every model, for ``allowed_models``)."""

    monthly_budget_usd: float | None = Field(default=None, ge=0, le=MAX_BUDGET_USD)
    budget_mode: Literal["hard", "soft"] = "hard"
    tokens_per_minute: int | None = Field(default=None, ge=1, le=MAX_TOKENS_PER_MINUTE)
    allowed_models: list[str] | None = Field(default=None, min_length=1, max_length=64)


class ModelInfo(BaseModel):
    """What the supervisor weighs when choosing models for an organization: who serves it and what it costs."""

    name: str
    # The provider's own id for it (for example ``claude-haiku-5-5``), as written in the gateway list; None for a model made by hand.
    model_id: str | None = None
    # None: the model was made by hand in MLflow and is not in the gateway list, so the app does not know its provider.
    provider: str | None = None
    # Dollars per million tokens; None when the model has no price (its cost is then not counted, never counted as free).
    input_per_million_usd: float | None = None
    output_per_million_usd: float | None = None


def model_infos(settings: Settings, names: list[str]) -> list[ModelInfo]:
    endpoints = {e.name: e for e in settings.llm_gateway_endpoints}
    found = []
    for name in names:
        price = settings.llm_pricing.get(name)
        found.append(
            ModelInfo(
                name=name,
                model_id=endpoints[name].model if name in endpoints else None,
                provider=endpoints[name].provider if name in endpoints else None,
                input_per_million_usd=round(price.input_per_1k * 1000, 6) if price else None,
                output_per_million_usd=round(price.output_per_1k * 1000, 6) if price else None,
            )
        )
    return found


class LimitsResponse(BaseModel):
    tenant_id: str
    name: str | None
    limits: OrganizationLimitsView
    status: BudgetStatus
    # The administrator's split of the budget; the supervisor reads it and cannot change it.
    shares: list[ShareLine]
    allocated_usd: float
    # Shares add up to more than the budget (the supervisor lowered the budget after the administrator split it).
    over_allocated: bool
    available_models: list[str]
    # The same models with their provider and price, in the same order.
    models: list[ModelInfo] = Field(default_factory=list)
    # The models organizations get when they have no list of their own (None: every model), and what this one actually gets:
    # its own list, else that default, else every model.
    platform_default_models: list[str] | None
    effective_models: list[str] | None
    updated_at: datetime | None
    updated_by: str
    audit: list[AuditLine]


def _named(
    request: Request, user: AuthenticatedUser, lines: list[AuditLine], tenant_id: str | None = None
) -> list[AuditLine]:
    """The same lines with the actors' names, for the supervisor's screens. A supervisor is a member of the platform
    organization and an administrator of the organization being looked at, so both directories are asked (each cached for
    a minute). A person WorkOS no longer has stays unnamed; a directory that cannot be read costs the names, never the lines."""
    directory = getattr(request.app.state, "org_directory", None)
    if directory is None or not lines:
        return lines
    found: dict[str, str] = {}
    for organization_id in {user.tenant_id, *([tenant_id] if tenant_id else [])}:
        try:
            found.update({m.user_id: m.name for m in run_sync(directory.members, organization_id)})
        except Exception as exc:
            logger.warning("limits audit: names unavailable: %s", type(exc).__name__)
    return [line.model_copy(update={"actor_name": found.get(line.actor_id)}) for line in lines]


def _month_spend(ledger: UsageLedger, tenant_id: str) -> dict[str, float]:
    today = datetime.now(UTC).date()
    return ledger.month_spend(tenant_id, today.replace(day=1), today)


def _response(
    tenant_id: str,
    name: str | None,
    store: LimitsStore,
    ledger: UsageLedger,
    settings: Settings,
) -> LimitsResponse:
    limits = store.get(tenant_id)
    spend = _month_spend(ledger, tenant_id)
    offered = offered_models(settings)
    default = store.get_platform_models()
    own = limits.organization.allowed_models
    effective = own if own is not None else default
    return LimitsResponse(
        tenant_id=tenant_id,
        name=name,
        limits=organization_view(limits.organization),
        status=budget_status(limits.organization, spend),
        shares=share_lines(limits, spend, ledger.workspace_names(tenant_id)),
        allocated_usd=limits.allocated,
        over_allocated=is_over_allocated(limits.allocated, limits.organization.monthly_budget_usd),
        available_models=offered,
        models=model_infos(settings, offered),
        platform_default_models=list(default) if default is not None else None,
        effective_models=list(effective) if effective is not None else None,
        updated_at=limits.updated_at,
        updated_by=limits.updated_by,
        audit=audit_lines(store.audit(tenant_id, limit=AUDIT_SHOWN)),
    )


@router.get("/organizations/{tenant_id}/limits", response_model=LimitsResponse)
def read_limits(
    tenant_id: TenantId,
    request: Request,
    user: LimitsReader,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> LimitsResponse:
    """An organization's limits, where it stands against its budget this month, its workspace shares and recent changes."""
    response = _response(
        tenant_id, known_organization(tenant_id, user, ledger, names), store, ledger, settings
    )
    response.audit = _named(request, user, response.audit, tenant_id)
    return response


@router.put("/organizations/{tenant_id}/limits", response_model=LimitsResponse)
def write_limits(
    tenant_id: TenantId,
    body: LimitsBody,
    request: Request,
    user: LimitsWriter,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> LimitsResponse:
    """Replace the organization's limits. The whole set is sent every time: a field left out is no limit."""
    name = known_organization(tenant_id, user, ledger, names)
    offered = offered_models(settings)
    if body.allowed_models is not None:
        unknown = sorted(set(body.allowed_models) - set(offered))
        if unknown:
            raise HTTPException(422, f"Not a model the platform offers: {', '.join(unknown)}.")
    try:
        store.set_organization(
            tenant_id,
            OrganizationLimits(
                monthly_budget_usd=body.monthly_budget_usd,
                budget_mode=body.budget_mode,
                tokens_per_minute=body.tokens_per_minute,
                allowed_models=tuple(dict.fromkeys(body.allowed_models))
                if body.allowed_models
                else None,
            ),
            actor_id=user.user_id,
            request_id=getattr(request.state, "request_id", None),
        )
    except LimitError as exc:
        raise HTTPException(422, str(exc)) from exc
    get_enforcer().invalidate(tenant_id)  # this process sees it now; the others within seconds
    response = _response(tenant_id, name, store, ledger, settings)
    response.audit = _named(request, user, response.audit, tenant_id)
    return response


class DefaultsBody(BaseModel):
    """The models an organization may use unless the supervisor gave it a list of its own. Null: every model the platform offers."""

    default_models: list[str] | None = Field(default=None, min_length=1, max_length=64)


class DefaultsResponse(BaseModel):
    default_models: list[str] | None
    available_models: list[str]
    # The same models with their provider id, provider and price, in the same order.
    models: list[ModelInfo] = Field(default_factory=list)
    # How many organizations have a list of their own (every other organization follows the default).
    organizations_with_own_list: int
    audit: list[AuditLine]


def _defaults(store: LimitsStore, settings: Settings) -> DefaultsResponse:
    default = store.get_platform_models()
    offered = offered_models(settings)
    return DefaultsResponse(
        default_models=list(default) if default is not None else None,
        available_models=offered,
        models=model_infos(settings, offered),
        organizations_with_own_list=sum(
            1 for limits in store.all_organizations().values() if limits.allowed_models is not None
        ),
        audit=audit_lines(store.audit(PLATFORM_SCOPE, limit=AUDIT_SHOWN)),
    )


@router.get("/limits/defaults", response_model=DefaultsResponse)
def read_defaults(
    request: Request,
    user: LimitsReader,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> DefaultsResponse:
    """The models organizations get unless they have a list of their own."""
    response = _defaults(store, settings)
    response.audit = _named(request, user, response.audit)
    return response


@router.put("/limits/defaults", response_model=DefaultsResponse)
def write_defaults(
    body: DefaultsBody,
    request: Request,
    user: LimitsWriter,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> DefaultsResponse:
    """Replace the default models. Organizations with no list of their own follow it at once on this process, within seconds on the rest."""
    offered = offered_models(settings)
    if body.default_models is not None:
        unknown = sorted(set(body.default_models) - set(offered))
        if unknown:
            raise HTTPException(422, f"Not a model the platform offers: {', '.join(unknown)}.")
    try:
        store.set_platform_models(
            body.default_models,
            actor_id=user.user_id,
            request_id=getattr(request.state, "request_id", None),
        )
    except LimitError as exc:
        raise HTTPException(422, str(exc)) from exc
    get_enforcer().invalidate_platform()
    response = _defaults(store, settings)
    response.audit = _named(request, user, response.audit)
    return response


@router.get("/organizations/{tenant_id}/limits/audit", response_model=list[AuditLine])
def read_audit(
    tenant_id: TenantId,
    request: Request,
    user: LimitsReader,
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    ledger: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[AuditLine]:
    """Older changes: the newest first, ``limit`` at a time; pass the last ``id`` seen as ``before``."""
    known_organization(tenant_id, user, ledger, names)
    return _named(
        request, user, audit_lines(store.audit(tenant_id, limit=limit, before=before)), tenant_id
    )
