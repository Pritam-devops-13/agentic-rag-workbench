"""Enforcing the limits on each organization's use of models (docs/limits.md): refuse a request before any model is asked.

Four limits, all read from ``persistence/limits_store.py``:

* **Models the organization may use.** The model routes get a copy of the settings narrowed to those models
  (``model_settings_dependency``), so the picker, the defaults and the validation all follow, and the model guard in
  ``clients/llm.py`` refuses any other model at the one place a model is actually called.
* **Tokens per minute** for the organization (Redis, a fixed window).
* **The organization's monthly budget** in dollars (hard only: a soft budget never refuses).
* **A workspace's share** of it (same mode as the budget). The lower limit blocks.

Refusals are 429s whose message names the limit and never an amount: a member is told what stopped them, not the
organization's money.

How exact it is, in words: rules are cached for ``LIMITS_SECONDS`` and spend for ``SPEND_SECONDS`` per API process, so a
change reaches every replica within seconds and a budget is enforced to within that much spend (plus the requests
already running). A rule or spend that cannot be read is served from the last known value, or not enforced at all when
there is none: a database hiccup does not take chat down, and it is logged.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any

import anyio
from fastapi import Depends, HTTPException, Request

from ai_engineer_lab.api.dependencies import settings_dependency
from ai_engineer_lab.api.guardrail_metrics import LIMITER_FAIL_OPEN, QUOTA_DENIED
from ai_engineer_lab.clients.llm import restrict_models
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import TenantLimits, pooled_limits_store
from ai_engineer_lab.persistence.usage_ledger import NO_WORKSPACE, pooled_usage_ledger

logger = logging.getLogger(__name__)

LIMITS_SECONDS = 15.0
SPEND_SECONDS = 10.0
FAILURE_SECONDS = 30.0  # after a failed read, wait this long before trying again

TPM_MESSAGE = (
    "Your organization is using models faster than its limit allows. Try again in a few seconds."
)
BUDGET_MESSAGE = "Your organization has used its monthly budget for models. Ask an administrator."
WORKSPACE_MESSAGE = "This workspace has used its share of the monthly budget. Ask an administrator."
EVERYTHING_ELSE_MESSAGE = "Chat and questions outside a workspace have used their share of the monthly budget. Ask an administrator."
NO_MODEL_MESSAGE = "Your organization has no model available. Ask the platform supervisor."


def _load_limits(tenant_id: str) -> TenantLimits:
    with pooled_limits_store() as store:
        return store.get(tenant_id)


def _load_platform() -> tuple[str, ...] | None:
    with pooled_limits_store() as store:
        return store.get_platform_models()


def _load_spend(tenant_id: str) -> dict[str, float]:
    today = datetime.now(UTC).date()
    with pooled_usage_ledger() as ledger:
        return ledger.month_spend(tenant_id, today.replace(day=1), today)


class Enforcer:
    def __init__(
        self,
        load_limits: Callable[[str], TenantLimits] = _load_limits,
        load_spend: Callable[[str], dict[str, float]] = _load_spend,
        clock: Callable[[], float] = time.monotonic,
        load_platform: Callable[[], tuple[str, ...] | None] = _load_platform,
    ) -> None:
        self._load_limits, self._load_spend, self._clock = load_limits, load_spend, clock
        self._load_platform = load_platform
        self._platform: dict[str, tuple[float, tuple[str, ...] | None]] = {}
        self._limits: dict[str, tuple[float, TenantLimits]] = {}
        self._spend: dict[str, tuple[float, dict[str, float]]] = {}
        self._lock = threading.Lock()

    def _cached(
        self, cache: dict, key: str, ttl: float, load: Callable[[], Any], empty: Any, what: str
    ) -> Any:
        now = self._clock()
        hit = cache.get(key)
        if hit is not None and now - hit[0] < ttl:
            return hit[1]
        try:
            value = load()
        except Exception as exc:
            logger.warning(
                "limits: %s unavailable (%s); %s",
                what,
                type(exc).__name__,
                "serving the last known" if hit else "enforcing nothing from it",
            )
            value = hit[1] if hit else empty
            with self._lock:
                cache[key] = (now - ttl + FAILURE_SECONDS, value)  # try again after FAILURE_SECONDS
            return value
        with self._lock:
            cache[key] = (now, value)
        return value

    def limits_for(self, tenant_id: str) -> TenantLimits:
        return self._cached(
            self._limits,
            tenant_id,
            LIMITS_SECONDS,
            lambda: self._load_limits(tenant_id),
            TenantLimits(),
            "the limits",
        )

    def spend_for(self, tenant_id: str) -> dict[str, float]:
        return self._cached(
            self._spend,
            tenant_id,
            SPEND_SECONDS,
            lambda: self._load_spend(tenant_id),
            {},
            "the month's spend",
        )

    def invalidate(self, tenant_id: str) -> None:
        """Forget what is known about an organization, after a change made through this process."""
        with self._lock:
            self._limits.pop(tenant_id, None)
            self._spend.pop(tenant_id, None)

    def platform_models(self) -> tuple[str, ...] | None:
        """The models organizations get when the supervisor gave them no list of their own (None: every model)."""
        return self._cached(
            self._platform,
            "platform",
            LIMITS_SECONDS,
            self._load_platform,
            None,
            "the default models",
        )

    def invalidate_platform(self) -> None:
        with self._lock:
            self._platform.clear()

    def allowed_models(self, tenant_id: str) -> tuple[str, ...] | None:
        """The organization's own list; else the platform's default; else None (every model the platform offers)."""
        own = self.limits_for(tenant_id).organization.allowed_models
        return own if own is not None else self.platform_models()

    def _check_tpm(self, tenant_id: str, limit: int | None, tracker: Any | None) -> None:
        if not limit or tracker is None:
            return
        try:
            used, retry = tracker.tenant_minute_tokens(tenant_id)
        except Exception as exc:  # Redis hiccup: this limit is not enforced for this request
            LIMITER_FAIL_OPEN.labels("tpm").inc()
            logger.warning("limits: tokens per minute unreadable (%s)", type(exc).__name__)
            return
        if used >= limit:
            raise _denied("organization_tpm", TPM_MESSAGE, retry)

    def check(self, tenant_id: str, project_id: str | None, tracker: Any | None) -> None:
        """Raise a 429 when a limit is used up for a request in ``project_id`` (None: in no workspace)."""
        limits = self.limits_for(tenant_id)
        org = limits.organization

        self._check_tpm(tenant_id, org.tokens_per_minute, tracker)
        if org.monthly_budget_usd is None or org.budget_mode != "hard":
            return
        spend = self.spend_for(tenant_id)
        if sum(spend.values()) >= org.monthly_budget_usd:
            raise _denied("organization_budget", BUDGET_MESSAGE)
        key = project_id or NO_WORKSPACE
        share = limits.shares.get(key)
        if share is not None and spend.get(key, 0.0) >= share:
            raise _denied(
                "workspace_budget",
                EVERYTHING_ELSE_MESSAGE if key == NO_WORKSPACE else WORKSPACE_MESSAGE,
            )


def _denied(scope: str, message: str, retry_after: int | None = None) -> HTTPException:
    QUOTA_DENIED.labels(scope).inc()
    return HTTPException(
        429, message, headers={"Retry-After": str(retry_after)} if retry_after else None
    )


_enforcer = Enforcer()


def get_enforcer() -> Enforcer:
    return _enforcer


def enforce_limits(request: Request, project_id: str | None, tracker: Any | None) -> None:
    """The check every model-calling route makes before it asks a model. An organization-less request (local
    development without sign-in) has nothing to limit."""
    tenant_id = getattr(request.state, "tenant_id", None)
    if isinstance(tenant_id, str) and tenant_id:
        get_enforcer().check(tenant_id, project_id, tracker)


def restrict_settings(settings: Settings, allowed: Sequence[str]) -> Settings | None:
    """The settings as an organization limited to ``allowed`` models sees them, or None when no model is left.

    The endpoints are cut to the allowed ones; the default model becomes the platform's if allowed, else the first allowed;
    a role model (router, tool, code, general, titles) that is not allowed falls back to that default.
    """
    endpoints = [m for m in (settings.llm_endpoints or allowed) if m in allowed]
    if not endpoints:
        return None
    default = settings.llm_model if settings.llm_model in endpoints else endpoints[0]

    def role(model: str | None) -> str | None:
        return model if model in endpoints else None

    return settings.model_copy(
        update={
            "llm_endpoints": endpoints,
            "llm_model": default,
            "llm_router_model": role(settings.llm_router_model),
            "llm_tool_model": role(settings.llm_tool_model),
            "llm_code_model": role(settings.llm_code_model),
            "llm_general_model": role(settings.llm_general_model),
            "chat_title_model": role(settings.chat_title_model),
        }
    )


async def model_settings_dependency(
    request: Request, settings: Annotated[Settings, Depends(settings_dependency)]
) -> Settings:
    """The settings a model route uses: the platform's, narrowed to the models this organization may use.

    ``async`` on purpose: the allowed set is put in this request's own context for the model guard, and a sync dependency
    runs in a copy that would lose it.
    """
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id:
        return settings
    allowed = await anyio.to_thread.run_sync(get_enforcer().allowed_models, tenant_id)
    if allowed is None:
        return settings
    narrowed = restrict_settings(settings, allowed)
    if narrowed is None:
        raise HTTPException(403, NO_MODEL_MESSAGE)
    restrict_models(frozenset(narrowed.llm_endpoints))
    return narrowed


__all__ = [
    "Enforcer",
    "enforce_limits",
    "get_enforcer",
    "model_settings_dependency",
    "restrict_settings",
]
