"""Cross-organization prompt drift visibility for the platform supervisor console.

The drift analytics routes here are read only and require a platform session
(``PLATFORM_ORG_ID`` + ``PLATFORM_SUPERVISORS``) and ``PlatformAction.OBSERVABILITY_READ``.
Customer admins and members are refused with 403. Drift case reports read the organization's
MLflow ``evaluation.json`` artifact from its evaluation dataset — never live user chat
transcripts. CI quality gate ingest/read endpoints live in ``platform_ci_gate_routes.py``
(mounted under this router for URL compatibility).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any, Literal

import anyio.to_thread
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from ai_engineer_lab.api.dependencies import org_names_dependency, settings_dependency
from ai_engineer_lab.api.platform_ci_gate_routes import (
    CiGateIngestRequest,
    CiGateListResponse,
    CiGateRunView,
    CiGateSuiteReadView,
    CiGateSuiteResult,
    _ci_run_view,
    _verify_ci_token,
    ingest_ci_gate_run,
    list_ci_gate_runs,
)
from ai_engineer_lab.api.platform_ci_gate_routes import (
    router as ci_gate_router,
)
from ai_engineer_lab.api.platform_common import resolve_org_names
from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation.drift_history import (
    MAX_RUNS_LIMIT,
    PLATFORM_ORG_SENTINEL,
    RUN_ID_PATTERN,
    DriftHistoryError,
    OrgEvalKind,
    get_drift_run_report,
    list_drift_runs,
    list_org_eval_runs,
)
from ai_engineer_lab.persistence.ci_gate_store import postgres_ci_gate_store  # noqa: F401
from ai_engineer_lab.persistence.eval_policy_store import (
    TenantEvalPolicy,
    postgres_eval_policy_store,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform/drift", tags=["platform-drift"])

DriftReader = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.OBSERVABILITY_READ))]
OrgId = Annotated[str, Path(pattern=r"^(platform|org_[A-Za-z0-9]{1,64})$")]
RunId = Annotated[str, Path(pattern=RUN_ID_PATTERN)]
Cfg = Annotated[Settings, Depends(settings_dependency)]
PLATFORM_DEFAULTS_NAME = "Platform defaults"


class DriftPolicyView(BaseModel):
    tenant_id: str
    prompt_name: str
    dataset_id: str
    dataset_name: str
    gate_enabled: bool
    evaluation_schedule: str
    model: str | None = None
    last_eval_job_id: str | None = None
    last_eval_run_id: str | None = None
    last_eval_outcome: str | None = None
    last_eval_mean_score: float | None = None
    last_eval_delta: float | None = None
    last_eval_at: datetime | None = None
    next_run_at: datetime | None = None


class DriftOrgSummary(BaseModel):
    org_id: str
    name: str | None = None
    is_platform: bool = False
    policies: int = 0
    gated_policies: int = 0
    scheduled_policies: int = 0
    passing: int = 0
    regressions: int = 0
    inconclusive: int = 0
    baseline: int = 0
    never_run: int = 0
    lowest_mean_score: float | None = None
    worst_delta: float | None = None
    last_eval_at: datetime | None = None


class DriftOverviewResponse(BaseModel):
    organizations: list[DriftOrgSummary]
    policies: list[DriftPolicyView]
    names_complete: bool
    judge_configured: bool
    truncated: bool = False


class DriftRunSummaryView(BaseModel):
    run_id: str
    run_name: str | None = None
    status: str
    start_time: str | None = None
    end_time: str | None = None
    mode: str | None = None
    outcome: str | None = None
    prompt_name: str | None = None
    prompt_version: int | None = None
    baseline_version: int | None = None
    model: str | None = None
    baseline_model: str | None = None
    judge_model: str | None = None
    dataset_name: str | None = None
    dataset_id: str | None = None
    dataset_digest: str | None = None
    git_sha: str | None = None
    drift_series: str | None = None
    mean_score: float | None = None
    pass_rate: float | None = None
    mean_delta: float | None = None
    pass_rate_delta: float | None = None
    cases: int | None = None
    paired_cases: int | None = None
    added_cases: int | None = None
    removed_cases: int | None = None
    current_tokens: int | None = None
    baseline_tokens: int | None = None


class DriftRunListResponse(BaseModel):
    org_id: str
    org_name: str | None = None
    workspace: str
    experiment_state: str
    runs: list[DriftRunSummaryView]
    prompts: list[str]
    datasets: list[str]
    mixed_datasets: bool
    mixed_models: bool
    truncated: bool


class DriftCaseComparisonView(BaseModel):
    """Numeric-only diff; raw questions, answers, and judge rationales are withheld by platform privacy policy."""

    case_id: str
    match: str
    current_score: float | None = None
    baseline_score: float | None = None
    delta: float | None = None


class OrgEvalRunSummaryView(BaseModel):
    run_id: str
    run_name: str | None = None
    kind: str
    status: str
    start_time: str | None = None
    end_time: str | None = None
    subject: str | None = None
    version: int | None = None
    baseline_version: int | None = None
    primary_metric_name: str | None = None
    primary_metric_value: float | None = None
    delta: float | None = None
    incomplete: bool = False
    metrics: dict[str, float] = Field(default_factory=dict)
    params: dict[str, str] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    metrics_truncated: bool = False


class OrgEvalRunListResponse(BaseModel):
    org_id: str
    org_name: str | None = None
    workspace: str
    kind: str
    experiment_name: str
    experiment_state: str
    runs: list[OrgEvalRunSummaryView]
    subjects: list[str]
    mixed_subjects: bool
    truncated: bool


class DriftRunReportResponse(BaseModel):
    org_id: str
    org_name: str | None = None
    workspace: str
    run: DriftRunSummaryView
    previous_run_id: str | None = None
    pending_review: int | None = None
    reasons: list[str] = Field(default_factory=list)
    resolved_models: list[str] = Field(default_factory=list)
    resolved_judge_models: list[str] = Field(default_factory=list)
    cases: list[DriftCaseComparisonView] = Field(default_factory=list)


async def _org_names(org_names_client: Any) -> tuple[dict[str, str], bool]:
    if org_names_client is None:
        return {}, False
    try:
        return await org_names_client.listing(), True
    except Exception as exc:
        logger.warning("platform drift: org names unavailable (%s)", type(exc).__name__)
        return {}, False


_resolve_org_names = resolve_org_names  # kept available for shared helpers


def _policy_view(policy: TenantEvalPolicy) -> DriftPolicyView:
    return DriftPolicyView(**{k: getattr(policy, k) for k in DriftPolicyView.model_fields})


def _latest_eval_at(current: datetime | None, candidate: datetime | None) -> datetime | None:
    if candidate is None:
        return current
    if current is None or candidate > current:
        return candidate
    return current


def _summarize_org(org_id: str, name: str | None, items: list[TenantEvalPolicy]) -> DriftOrgSummary:
    outcomes = {"pass": 0, "regression": 0, "inconclusive": 0, "baseline": 0}
    never_run = 0
    gated_policies = 0
    scheduled_policies = 0
    scores: list[float] = []
    deltas: list[float] = []
    last_at: datetime | None = None
    for p in items:
        gated_policies += int(bool(p.gate_enabled))
        scheduled_policies += int(p.evaluation_schedule != "off")
        if p.last_eval_outcome in outcomes:
            outcomes[p.last_eval_outcome] += 1
        else:
            never_run += 1
        if p.last_eval_mean_score is not None:
            scores.append(p.last_eval_mean_score)
        if p.last_eval_delta is not None:
            deltas.append(p.last_eval_delta)
        last_at = _latest_eval_at(last_at, p.last_eval_at)
    return DriftOrgSummary(
        org_id=org_id,
        name=name,
        is_platform=(org_id == PLATFORM_ORG_SENTINEL),
        policies=len(items),
        gated_policies=gated_policies,
        scheduled_policies=scheduled_policies,
        passing=outcomes["pass"],
        regressions=outcomes["regression"],
        inconclusive=outcomes["inconclusive"],
        baseline=outcomes["baseline"],
        never_run=never_run,
        lowest_mean_score=min(scores) if scores else None,
        worst_delta=min(deltas) if deltas else None,
        last_eval_at=last_at,
    )


@router.get("/overview", response_model=DriftOverviewResponse)
async def drift_overview(
    _: DriftReader,
    settings: Cfg,
    org_names: Any = Depends(org_names_dependency),  # noqa: B008
) -> DriftOverviewResponse:
    """Summary of prompt evaluation policies and latest outcomes across all organizations."""
    try:
        def _load() -> list[TenantEvalPolicy]:
            with postgres_eval_policy_store(None, settings) as store:
                return store.list_all_policies(limit=1000)

        policies = await anyio.to_thread.run_sync(_load)
    except Exception as exc:
        logger.exception("platform drift: policy store unavailable (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="Evaluation policies could not be loaded right now."
        ) from None

    names, names_complete = await _org_names(org_names)
    customer_policies = [p for p in policies if p.tenant_id != settings.platform_org_id]
    by_org: dict[str, list[TenantEvalPolicy]] = defaultdict(list)
    for policy in customer_policies:
        by_org[policy.tenant_id].append(policy)

    # Always include the platform default workspace so supervisors can inspect shared template drift too.
    # Also include WorkOS orgs with no policies yet (so operators can open orgs that ran ad-hoc evals).
    all_org_ids = set(by_org) | {
        oid for oid in names if oid.startswith("org_") and oid != settings.platform_org_id
    }
    summaries = [_summarize_org(PLATFORM_ORG_SENTINEL, PLATFORM_DEFAULTS_NAME, [])]
    for oid in sorted(all_org_ids):
        summaries.append(_summarize_org(oid, names.get(oid), by_org.get(oid, [])))
    # Surface orgs with regressions first (keeping platform pinned at the bottom or sorted cleanly).
    summaries.sort(
        key=lambda item: (
            1 if item.is_platform else 0,
            -item.regressions,
            -item.policies,
            (item.name or item.org_id).lower(),
        )
    )
    return DriftOverviewResponse(
        organizations=summaries,
        policies=[_policy_view(p) for p in customer_policies],
        names_complete=names_complete,
        judge_configured=bool(settings.prompt_drift_judge_model.strip()),
        truncated=len(policies) >= 1000,
    )


@router.get("/organizations/{org_id}/runs", response_model=DriftRunListResponse)
async def drift_org_runs(
    org_id: OrgId,
    _: DriftReader,
    settings: Cfg,
    org_names: Any = Depends(org_names_dependency),  # noqa: B008
    prompt: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_-]{1,62}$")] = None,
    mode: Annotated[Literal["candidate", "production"] | None, Query()] = None,
    outcome: Annotated[Literal["pass", "baseline", "regression", "inconclusive"] | None, Query()] = None,
    dataset: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_RUNS_LIMIT)] = 50,
) -> DriftRunListResponse:
    """List MLflow ``experiment-prompt-drift`` runs for one organization (or ``platform``)."""
    try:
        result = await anyio.to_thread.run_sync(
            lambda: list_drift_runs(
                settings,
                org_id,
                prompt_name=prompt,
                mode=mode,
                outcome=outcome,
                dataset_name=dataset,
                limit=limit,
            )
        )
    except DriftHistoryError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    except Exception as exc:
        logger.exception("platform drift: MLflow run listing failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="MLflow drift metrics are temporarily unavailable."
        ) from None

    org_name: str | None = PLATFORM_DEFAULTS_NAME if org_id == PLATFORM_ORG_SENTINEL else None
    if org_name is None and org_names is not None:
        names, _names_ok = await _org_names(org_names)
        org_name = names.get(org_id)

    return DriftRunListResponse(
        org_id=result.org_id,
        org_name=org_name,
        workspace=result.workspace,
        experiment_state=result.experiment_state,
        runs=[DriftRunSummaryView(**asdict(r)) for r in result.runs],
        prompts=result.prompts,
        datasets=result.datasets,
        mixed_datasets=result.mixed_datasets,
        mixed_models=result.mixed_models,
        truncated=result.truncated,
    )


@router.get("/organizations/{org_id}/runs/{run_id}", response_model=DriftRunReportResponse)
async def drift_run_report(
    org_id: OrgId,
    run_id: RunId,
    _: DriftReader,
    settings: Cfg,
    org_names: Any = Depends(org_names_dependency),  # noqa: B008
) -> DriftRunReportResponse:
    """Inspect one drift run's version comparison and per-case score diffs from ``evaluation.json``."""
    try:
        report = await anyio.to_thread.run_sync(get_drift_run_report, settings, org_id, run_id)
    except DriftHistoryError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    except Exception as exc:
        logger.exception("platform drift: MLflow report fetch failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="MLflow evaluation report is temporarily unavailable."
        ) from None

    org_name: str | None = PLATFORM_DEFAULTS_NAME if org_id == PLATFORM_ORG_SENTINEL else None
    if org_name is None and org_names is not None:
        names, _names_ok = await _org_names(org_names)
        org_name = names.get(org_id)

    return DriftRunReportResponse(
        org_id=report.org_id,
        org_name=org_name,
        workspace=report.workspace,
        run=DriftRunSummaryView(**asdict(report.run)),
        previous_run_id=report.previous_run_id,
        pending_review=report.pending_review,
        reasons=report.reasons,
        resolved_models=report.resolved_models,
        resolved_judge_models=report.resolved_judge_models,
        cases=[DriftCaseComparisonView(**asdict(c)) for c in report.cases],
    )


@router.get("/organizations/{org_id}/evals", response_model=OrgEvalRunListResponse)
async def drift_org_evals(
    org_id: OrgId,
    _: DriftReader,
    settings: Cfg,
    kind: Annotated[OrgEvalKind, Query()] = "agents",
    subject: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_-]{1,62}$")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_RUNS_LIMIT)] = 50,
    org_names: Any = Depends(org_names_dependency),  # noqa: B008
) -> OrgEvalRunListResponse:
    """List content-free, allow-listed metrics from an organization's agent, judge, scorer, or retrieval MLflow experiment."""
    try:
        result = await anyio.to_thread.run_sync(
            lambda: list_org_eval_runs(settings, org_id, kind=kind, subject=subject, limit=limit)
        )
    except DriftHistoryError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    except Exception as exc:
        logger.exception("platform drift: MLflow org eval listing failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="MLflow evaluation metrics are temporarily unavailable."
        ) from None

    org_name: str | None = PLATFORM_DEFAULTS_NAME if org_id == PLATFORM_ORG_SENTINEL else None
    if org_name is None and org_names is not None:
        names, _names_ok = await _org_names(org_names)
        org_name = names.get(org_id)

    return OrgEvalRunListResponse(
        org_id=result.org_id,
        org_name=org_name,
        workspace=result.workspace,
        kind=result.kind,
        experiment_name=result.experiment_name,
        experiment_state=result.experiment_state,
        runs=[OrgEvalRunSummaryView(**asdict(r)) for r in result.runs],
        subjects=result.subjects,
        mixed_subjects=result.mixed_subjects,
        truncated=result.truncated,
    )


# CI quality gate routes live in platform_ci_gate_routes.py (mounted here and re-exported above).
router.include_router(ci_gate_router)

__all__ = [
    "CiGateIngestRequest",
    "CiGateListResponse",
    "CiGateRunView",
    "CiGateSuiteReadView",
    "CiGateSuiteResult",
    "_ci_run_view",
    "_verify_ci_token",
    "ingest_ci_gate_run",
    "list_ci_gate_runs",
    "router",
]
