"""Latency SLOs (p50/p95/p99) and a cost-aware degradation signal for /chat.

Reads latency back from MLflow rather than needing any change to
src/ai_engineer_lab/api/routes.py — /chat already logs ``latency_s`` as a metric on every
successful call (see ``_record_chat`` in src/ai_engineer_lab/api/routes.py). Each organization's chats are
recorded in its own MLflow workspace, so the report covers the caller's organization only.
See docs/slos.md for the target values and the degradation policy this
implements.
"""

from __future__ import annotations

import statistics
from contextlib import nullcontext
from typing import Annotated

import mlflow
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.tracking.experiments import EXPERIMENT_CHAT
from ai_engineer_lab.tracking.workspaces import find_experiment_id, tenant_mlflow_workspace

router = APIRouter()

DEFAULT_P95_THRESHOLD_S = 2.0


def get_recent_latencies(
    experiment_name: str = EXPERIMENT_CHAT,
    max_results: int = 200,
    *,
    tenant_id: str | None = None,
) -> list[float]:
    """Return recent /chat latencies (seconds), most recent first, for one organization.

    ``tenant_id`` is ``None`` only when authentication is off (local development): the default
    workspace is read then. A missing or deleted experiment means no data, and looking never
    creates one.
    """
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)

    workspace = tenant_mlflow_workspace(settings, tenant_id) if tenant_id else nullcontext()
    with workspace:
        experiment_id = find_experiment_id(experiment_name)
        if experiment_id is None:
            return []
        runs = mlflow.search_runs(
            experiment_ids=[experiment_id],
            max_results=max_results,
            order_by=["start_time DESC"],
            output_format="list",
        )
    return [run.data.metrics["latency_s"] for run in runs if "latency_s" in run.data.metrics]


def compute_percentiles(latencies: list[float]) -> dict[str, float]:
    """p50/p95/p99 of ``latencies``, using linear interpolation (stdlib)."""
    if not latencies:
        return {"p50": 0.0, "p95": 0.0, "p99": 0.0}
    if len(latencies) == 1:
        value = latencies[0]
        return {"p50": value, "p95": value, "p99": value}

    # 99 cut points dividing the data into 100 groups: index 0 = 1st
    # percentile, ..., index 49 = 50th (median), 94 = 95th, 98 = 99th.
    cut_points = statistics.quantiles(latencies, n=100, method="inclusive")
    return {"p50": cut_points[49], "p95": cut_points[94], "p99": cut_points[98]}


def should_degrade(
    latencies: list[float], *, p95_threshold_s: float = DEFAULT_P95_THRESHOLD_S
) -> bool:
    """True when p95 latency has breached the SLO threshold (docs/slos.md)."""
    if not latencies:
        return False
    return compute_percentiles(latencies)["p95"] > p95_threshold_s


class SloResponse(BaseModel):
    experiment_name: str
    sample_count: int
    p50_s: float
    p95_s: float
    p99_s: float
    p95_threshold_s: float
    degraded: bool


@router.get("/slo", response_model=SloResponse)
def get_slo(
    user: Annotated[AuthenticatedUser, Depends(require(Action.SLO_READ))],
    max_results: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> SloResponse:
    """SLO dashboard: recent /chat latency percentiles + degradation state, for the caller's
    organization. The experiment is fixed by the server, not chosen by the caller."""
    latencies = get_recent_latencies(
        EXPERIMENT_CHAT, max_results=max_results, tenant_id=user.tenant_id
    )
    percentiles = compute_percentiles(latencies)

    return SloResponse(
        experiment_name=EXPERIMENT_CHAT,
        sample_count=len(latencies),
        p50_s=round(percentiles["p50"], 3),
        p95_s=round(percentiles["p95"], 3),
        p99_s=round(percentiles["p99"], 3),
        p95_threshold_s=DEFAULT_P95_THRESHOLD_S,
        degraded=should_degrade(latencies),
    )
