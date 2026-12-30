"""Shared types and lookup helpers for the ``/platform/*`` control-plane routes."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import HTTPException, Path
from pydantic import BaseModel

from ai_engineer_lab.api.validators import ID_PATTERN
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

logger = logging.getLogger(__name__)

TenantId = Annotated[str, Path(pattern=ID_PATTERN)]


class BudgetSummary(BaseModel):
    """Where an organization stands against the budget the supervisor set, at a glance."""

    monthly_budget_usd: float
    mode: str
    spent_usd: float
    percent: float | None
    # none (no budget), ok, warning (80% or more), over (100% or more)
    state: str


def resolve_org_names(names: Any, ids: list[str]) -> tuple[dict[str, str], bool]:
    """Return ``(id_to_name, complete)``. A lookup failure costs only the names, never the metrics."""
    if not ids:
        return {}, True
    if names is None:
        return {}, False
    try:
        found = run_sync(names.names, ids)
    except Exception as exc:
        logger.warning("platform: organization names unavailable: %s", type(exc).__name__)
        return {}, False
    return found, all(i in found for i in ids)


def known_organization(
    tenant_id: str, user: AuthenticatedUser, ledger: UsageLedger, names: Any
) -> str | None:
    """Return the organization's name if WorkOS knows it or the ledger has recorded usage for it; else 404.

    The platform organization itself is never treated as a customer organization.
    """
    if tenant_id == user.tenant_id:
        raise HTTPException(404, "No such organization.")
    found, _ = resolve_org_names(names, [tenant_id])
    if tenant_id not in found and not ledger.has_usage(tenant_id):
        raise HTTPException(404, "No such organization.")
    return found.get(tenant_id)
