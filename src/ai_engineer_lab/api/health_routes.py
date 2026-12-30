"""Liveness and dependency health endpoints."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

import mlflow
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import settings_dependency
from ai_engineer_lab.authz import Action
from ai_engineer_lab.core.config import Settings

logger = logging.getLogger(__name__)

router = APIRouter()


class HealthResponse(BaseModel):
    """Public liveness/readiness probe: no internal URLs or error text."""

    status: Literal["ok", "degraded"]
    mlflow_reachable: bool
    gateway_reachable: bool


class HealthDetailsResponse(HealthResponse):
    """The same, plus the addresses and error text an operator needs (admins only)."""

    mlflow_tracking_uri: str
    gateway_endpoint: str
    detail: str | None = None


class LivezResponse(BaseModel):
    status: Literal["ok"]


def check_dependencies(settings: Settings) -> tuple[bool, bool, list[str]]:
    detail_parts: list[str] = []

    mlflow_reachable = True
    try:
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
        mlflow.search_experiments(max_results=1)
    except Exception as exc:
        mlflow_reachable = False
        detail_parts.append(f"mlflow: {exc}")

    gateway_reachable = True
    try:
        # MLflow 3.11 does not expose GET /models on the unified OpenAI route.
        # The tracking check above verifies the shared server. Validate the
        # unified gateway URL without making an expensive inference call from
        # every health probe.
        if not settings.llm_base_url.rstrip("/").endswith("/gateway/mlflow/v1"):
            raise ValueError("LLM_BASE_URL must end with /gateway/mlflow/v1")
    except Exception as exc:
        gateway_reachable = False
        detail_parts.append(f"gateway: {exc}")

    return mlflow_reachable, gateway_reachable, detail_parts


@router.get("/health", response_model=HealthResponse)
def health(
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> HealthResponse:
    mlflow_reachable, gateway_reachable, detail_parts = check_dependencies(settings)
    if detail_parts:
        # The reason belongs in the server log, not in a public response.
        logger.warning("health check degraded: %s", "; ".join(detail_parts))
    return HealthResponse(
        status="ok" if mlflow_reachable and gateway_reachable else "degraded",
        mlflow_reachable=mlflow_reachable,
        gateway_reachable=gateway_reachable,
    )


@router.get(
    "/health/details",
    response_model=HealthDetailsResponse,
    dependencies=[Depends(require(Action.SLO_READ))],
)
def health_details(
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> HealthDetailsResponse:
    mlflow_reachable, gateway_reachable, detail_parts = check_dependencies(settings)
    return HealthDetailsResponse(
        status="ok" if mlflow_reachable and gateway_reachable else "degraded",
        mlflow_reachable=mlflow_reachable,
        gateway_reachable=gateway_reachable,
        mlflow_tracking_uri=settings.mlflow_tracking_uri,
        gateway_endpoint=settings.llm_model,
        detail="; ".join(detail_parts) or None,
    )


@router.get("/livez", response_model=LivezResponse)
async def livez() -> LivezResponse:
    """Liveness probe for the gateway and container health checks.

    Deliberately touches no dependency: ``/health`` calls MLflow, whose client
    retries for minutes when it is down, which would make a probe hang and let
    a gateway eject every replica at once. This only proves the process is up
    and its event loop is responsive. It is ``async`` so it never queues
    behind the threadpool that blocking LLM routes occupy.
    """
    return LivezResponse(status="ok")
