"""The limits on each organization's use of models, and the audit log of every change to them (docs/limits.md).

Two people set limits, and neither can set the other's:

* **The platform supervisor** sets an organization's monthly budget in dollars (``hard``: refuse at 100%, or ``soft``:
  never refuse, flag on the supervisor's screen), its tokens per minute, and the models it may use.
* **The organization's administrator** splits that budget into shares for its workspaces, and one more share for
  everything that is not in a workspace (the ``''`` share). The shares can never add up to more than the budget.

A share is a cap, not a reservation: a workspace with no share has no cap of its own and is held only by the
organization's budget. The organization's budget always applies, so the lower limit blocks.

Every change is written to ``limits_audit`` in the same transaction as the change: who, in which role, what, and the
value before and after. The table refuses UPDATE and DELETE (a trigger), so the log can only grow.

A row here is a rule, never spend: spend is the usage ledger's (docs/usage_ledger.md).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ai_engineer_lab.core._types import is_real_int, is_real_number
from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock
from ai_engineer_lab.persistence.usage_ledger import NO_WORKSPACE, pool_for

SETUP_LOCK_ID = AdvisoryLock.LIMITS_STORE_SETUP
MODES = ("hard", "soft")
# The audit log's organization for changes that are not about one organization (the platform's default models).
PLATFORM_SCOPE = "platform"
ROLES = ("supervisor", "admin")
MAX_BUDGET_USD = 1_000_000_000.0
MAX_TOKENS_PER_MINUTE = 1_000_000_000


class LimitError(ValueError):
    """A limit that cannot be set. The message says why and is safe to show to the person who tried."""


@dataclass(frozen=True)
class OrganizationLimits:
    """What the supervisor sets. ``None`` is no limit (every model, for ``allowed_models``)."""

    monthly_budget_usd: float | None = None
    budget_mode: str = "hard"
    tokens_per_minute: int | None = None
    allowed_models: tuple[str, ...] | None = None


@dataclass(frozen=True)
class TenantLimits:
    organization: OrganizationLimits = field(default_factory=OrganizationLimits)
    # project_id ('' is everything not in a workspace) -> that share of the monthly budget, in dollars.
    shares: Mapping[str, float] = field(default_factory=dict)
    updated_at: datetime | None = None
    updated_by: str = ""

    @property
    def allocated(self) -> float:
        return round(sum(self.shares.values()), 4)


def _validate(limits: OrganizationLimits) -> None:
    budget = limits.monthly_budget_usd
    if budget is not None and (
        not is_real_number(budget) or not math.isfinite(budget) or not 0 <= budget <= MAX_BUDGET_USD
    ):
        raise LimitError("The monthly budget must be between 0 and 1,000,000,000 dollars.")
    if limits.budget_mode not in MODES:
        raise LimitError("The budget mode must be 'hard' or 'soft'.")
    rate = limits.tokens_per_minute
    if rate is not None and (not is_real_int(rate) or not 1 <= rate <= MAX_TOKENS_PER_MINUTE):
        raise LimitError("Tokens per minute must be a whole number of at least 1.")
    models = limits.allowed_models
    if models is not None and (len(models) == 0 or any(not m or len(m) > 128 for m in models)):
        raise LimitError("Choose at least one model, or allow them all.")


def _row_limits(row: Mapping[str, Any]) -> OrganizationLimits:
    budget = row["monthly_budget_usd"]
    models = row["allowed_models"]
    return OrganizationLimits(
        monthly_budget_usd=float(budget) if budget is not None else None,
        budget_mode=row["budget_mode"],
        tokens_per_minute=row["tokens_per_minute"],
        allowed_models=tuple(models) if models is not None else None,
    )


def _json(value: Any) -> Jsonb:
    return Jsonb(json.loads(json.dumps(value)))


class LimitsStore:
    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tenant_limits (
                    tenant_id TEXT PRIMARY KEY,
                    monthly_budget_usd NUMERIC(16, 4) CHECK (monthly_budget_usd >= 0),
                    budget_mode TEXT NOT NULL DEFAULT 'hard' CHECK (budget_mode IN ('hard', 'soft')),
                    tokens_per_minute INTEGER CHECK (tokens_per_minute >= 1),
                    allowed_models TEXT[],
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS workspace_budgets (
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL DEFAULT '',
                    monthly_budget_usd NUMERIC(16, 4) NOT NULL CHECK (monthly_budget_usd >= 0),
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, project_id)
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS platform_defaults (
                    id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
                    default_models TEXT[],
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS limits_audit (
                    id BIGSERIAL PRIMARY KEY,
                    at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    tenant_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    actor_role TEXT NOT NULL CHECK (actor_role IN ('supervisor', 'admin')),
                    subject TEXT NOT NULL,
                    field TEXT NOT NULL,
                    before JSONB,
                    after JSONB,
                    request_id TEXT
                )
                """
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS limits_audit_tenant_idx ON limits_audit (tenant_id, id DESC)"
            )
            # Append only: the audit log refuses to be edited or emptied, by this application or anyone else.
            self.connection.execute(
                """
                CREATE OR REPLACE FUNCTION limits_audit_append_only() RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'limits_audit is append only';
                END;
                $$ LANGUAGE plpgsql
                """
            )
            self.connection.execute("DROP TRIGGER IF EXISTS limits_audit_no_change ON limits_audit")
            self.connection.execute(
                "CREATE TRIGGER limits_audit_no_change BEFORE UPDATE OR DELETE ON limits_audit "
                "FOR EACH ROW EXECUTE FUNCTION limits_audit_append_only()"
            )
            # TRUNCATE skips row triggers, so it has its own.
            self.connection.execute(
                "DROP TRIGGER IF EXISTS limits_audit_no_truncate ON limits_audit"
            )
            self.connection.execute(
                "CREATE TRIGGER limits_audit_no_truncate BEFORE TRUNCATE ON limits_audit "
                "FOR EACH STATEMENT EXECUTE FUNCTION limits_audit_append_only()"
            )

    # ── reading ─────────────────────────────────────────────────────────────

    def get(self, tenant_id: str) -> TenantLimits:
        row = self.connection.execute(
            "SELECT monthly_budget_usd, budget_mode, tokens_per_minute, allowed_models, updated_by, updated_at "
            "FROM tenant_limits WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()
        shares = {
            r["project_id"]: float(r["monthly_budget_usd"])
            for r in self.connection.execute(
                "SELECT project_id, monthly_budget_usd FROM workspace_budgets WHERE tenant_id = %s",
                (tenant_id,),
            ).fetchall()
        }
        if row is None:
            return TenantLimits(shares=shares)
        return TenantLimits(
            organization=_row_limits(row),
            shares=shares,
            updated_at=row["updated_at"],
            updated_by=row["updated_by"],
        )

    def get_platform_models(self) -> tuple[str, ...] | None:
        """The models an organization may use when the supervisor has given it no list of its own; None is every model."""
        row = self.connection.execute(
            "SELECT default_models FROM platform_defaults WHERE id"
        ).fetchone()
        models = row["default_models"] if row else None
        return tuple(models) if models is not None else None

    def set_platform_models(
        self, models: Sequence[str] | None, *, actor_id: str, request_id: str | None = None
    ) -> tuple[str, ...] | None:
        """Replace the platform's default models (the supervisor's). One audit row when it changed."""
        if models is not None and (len(models) == 0 or any(not m or len(m) > 128 for m in models)):
            raise LimitError("Choose at least one model, or allow them all.")
        wanted = tuple(dict.fromkeys(models)) if models is not None else None
        with self.connection.transaction():
            self.connection.execute(
                "INSERT INTO platform_defaults (id) VALUES (TRUE) ON CONFLICT DO NOTHING"
            )
            current_row = self.connection.execute(
                "SELECT default_models FROM platform_defaults WHERE id FOR UPDATE"
            ).fetchone()
            assert current_row is not None
            current = current_row["default_models"]
            before = tuple(current) if current is not None else None
            if before != wanted:
                self._record(
                    PLATFORM_SCOPE,
                    actor_id,
                    "supervisor",
                    "platform",
                    "default_models",
                    list(before) if before is not None else None,
                    list(wanted) if wanted is not None else None,
                    request_id,
                )
            self.connection.execute(
                "UPDATE platform_defaults SET default_models = %s, updated_by = %s, updated_at = now() WHERE id",
                (list(wanted) if wanted is not None else None, actor_id),
            )
        return wanted

    def all_organizations(self) -> dict[str, OrganizationLimits]:
        """Every organization's own limits (the supervisor's list shows each one's budget state)."""
        return {
            row["tenant_id"]: _row_limits(row)
            for row in self.connection.execute(
                "SELECT tenant_id, monthly_budget_usd, budget_mode, tokens_per_minute, allowed_models FROM tenant_limits"
            ).fetchall()
        }

    def audit(
        self, tenant_id: str, *, limit: int = 50, before: int | None = None
    ) -> list[dict[str, Any]]:
        """The newest changes first, ``limit`` at a time; pass the last ``id`` as ``before`` for the next page."""
        return self.connection.execute(
            "SELECT id, at, actor_id, actor_role, subject, field, before, after, request_id FROM limits_audit "
            "WHERE tenant_id = %s AND (%s::bigint IS NULL OR id < %s) ORDER BY id DESC LIMIT %s",
            (tenant_id, before, before, max(1, min(limit, 200))),
        ).fetchall()

    # ── writing ─────────────────────────────────────────────────────────────

    def _record(
        self,
        tenant_id: str,
        actor_id: str,
        role: str,
        subject: str,
        name: str,
        before: Any,
        after: Any,
        request_id: str | None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO limits_audit (tenant_id, actor_id, actor_role, subject, field, before, after, request_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (tenant_id, actor_id, role, subject, name, _json(before), _json(after), request_id),
        )

    def set_organization(
        self,
        tenant_id: str,
        limits: OrganizationLimits,
        *,
        actor_id: str,
        request_id: str | None = None,
    ) -> TenantLimits:
        """Replace the organization's limits (the supervisor's). Each field that changed is one audit row."""
        _validate(limits)
        with self.connection.transaction():
            self.connection.execute(
                "INSERT INTO tenant_limits (tenant_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (tenant_id,),
            )
            current_row = self.connection.execute(
                "SELECT monthly_budget_usd, budget_mode, tokens_per_minute, allowed_models FROM tenant_limits "
                "WHERE tenant_id = %s FOR UPDATE",
                (tenant_id,),
            ).fetchone()
            assert current_row is not None
            current = _row_limits(current_row)
            for name in (
                "monthly_budget_usd",
                "budget_mode",
                "tokens_per_minute",
                "allowed_models",
            ):
                before, after = getattr(current, name), getattr(limits, name)
                if before != after:
                    shown_before = list(before) if isinstance(before, tuple) else before
                    shown_after = list(after) if isinstance(after, tuple) else after
                    self._record(
                        tenant_id,
                        actor_id,
                        "supervisor",
                        "organization",
                        name,
                        shown_before,
                        shown_after,
                        request_id,
                    )
            self.connection.execute(
                "UPDATE tenant_limits SET monthly_budget_usd = %s, budget_mode = %s, tokens_per_minute = %s, "
                "allowed_models = %s, updated_by = %s, updated_at = now() WHERE tenant_id = %s",
                (
                    limits.monthly_budget_usd,
                    limits.budget_mode,
                    limits.tokens_per_minute,
                    list(limits.allowed_models) if limits.allowed_models is not None else None,
                    actor_id,
                    tenant_id,
                ),
            )
        return self.get(tenant_id)

    @staticmethod
    def _validate_shares(shares: Mapping[str, float], valid_projects: Sequence[str]) -> None:
        known = {NO_WORKSPACE, *valid_projects}
        for project_id, amount in shares.items():
            if project_id not in known:
                raise LimitError("A share was given to a workspace that does not exist.")
            if not is_real_number(amount) or not math.isfinite(amount) or not 0 <= amount <= MAX_BUDGET_USD:
                raise LimitError("A share must be between 0 and 1,000,000,000 dollars.")

    def _record_share_changes(
        self,
        tenant_id: str,
        current: Mapping[str, float],
        shares: Mapping[str, float],
        *,
        actor_id: str,
        request_id: str | None,
    ) -> None:
        for project_id in sorted({*current, *shares}):
            before, after = current.get(project_id), shares.get(project_id)
            if before is not None and after is not None:
                before, after = round(before, 4), round(after, 4)
            if before == after:
                continue
            self._record(
                tenant_id,
                actor_id,
                "admin",
                f"workspace:{project_id}",
                "monthly_budget_usd",
                before,
                after,
                request_id,
            )

    def replace_shares(
        self,
        tenant_id: str,
        shares: Mapping[str, float],
        *,
        actor_id: str,
        valid_projects: Sequence[str],
        request_id: str | None = None,
    ) -> TenantLimits:
        """Replace the whole split (the administrator's): a workspace left out has no share. The split can never add up
        to more than the organization's monthly budget, and needs one to exist."""
        self._validate_shares(shares, valid_projects)
        with self.connection.transaction():
            row = self.connection.execute(
                "SELECT monthly_budget_usd FROM tenant_limits WHERE tenant_id = %s FOR UPDATE",
                (tenant_id,),
            ).fetchone()
            budget = (
                float(row["monthly_budget_usd"])
                if row and row["monthly_budget_usd"] is not None
                else None
            )
            if shares and budget is None:
                raise LimitError(
                    "The platform has set no monthly budget for your organization, so there is nothing to split."
                )
            if budget is not None and round(sum(shares.values()), 4) > round(budget, 4):
                raise LimitError(
                    f"The shares add up to ${sum(shares.values()):,.2f}, more than the organization's "
                    f"monthly budget of ${budget:,.2f}."
                )
            current = {
                r["project_id"]: float(r["monthly_budget_usd"])
                for r in self.connection.execute(
                    "SELECT project_id, monthly_budget_usd FROM workspace_budgets WHERE tenant_id = %s FOR UPDATE",
                    (tenant_id,),
                ).fetchall()
            }
            self._record_share_changes(
                tenant_id, current, shares, actor_id=actor_id, request_id=request_id
            )
            self.connection.execute(
                "DELETE FROM workspace_budgets WHERE tenant_id = %s", (tenant_id,)
            )
            for project_id, amount in shares.items():
                self.connection.execute(
                    "INSERT INTO workspace_budgets (tenant_id, project_id, monthly_budget_usd, updated_by) "
                    "VALUES (%s, %s, %s, %s)",
                    (tenant_id, project_id, amount, actor_id),
                )
        return self.get(tenant_id)


@contextmanager
def pooled_limits_store(
    settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[LimitsStore]:
    """The store on a connection of the usage ledger's pool (one small pool for both), handed back when the block ends."""
    uri = conn_string or (settings or get_settings()).postgres_tracking_uri
    with pool_for(uri).connection() as connection:
        store = LimitsStore(connection)
        ensure_ready("limits_store", connection, store.setup)
        yield store


@contextmanager
def postgres_limits_store(
    settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[LimitsStore]:
    """The store on a connection of its own, closed when the block ends: for scripts and tests."""
    with open_store_connection(settings, conn_string, connect_timeout=3) as connection:
        store = LimitsStore(connection)
        store.setup()
        yield store
