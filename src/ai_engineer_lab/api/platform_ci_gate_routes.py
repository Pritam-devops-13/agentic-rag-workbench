"""CI quality gate ingest and platform-supervisor read endpoints.

Split from ``platform_drift_routes.py`` so read-only drift analytics and the
token-authenticated CI write endpoint keep separate trust boundaries, DTOs,
and caching rules.
"""

from __future__ import annotations

import hmac
import logging
import math
from datetime import datetime
from typing import Annotated, Any, Literal

import anyio.to_thread
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai_engineer_lab.api.audit import record_audit_event
from ai_engineer_lab.api.dependencies import settings_dependency
from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.ci_gate_store import CiGateRun, postgres_ci_gate_store

logger = logging.getLogger(__name__)

router = APIRouter()

DriftReader = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.OBSERVABILITY_READ))]
Cfg = Annotated[Settings, Depends(settings_dependency)]


class CiGateSuiteResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,62}$")
    status: Literal["pass", "fail", "skipped"]
    metrics: dict[str, float] = Field(default_factory=dict)
    failures: list[str] = Field(default_factory=list, max_length=100)
    notes: list[str] = Field(default_factory=list, max_length=100)
    seconds: float = Field(default=0.0, ge=0.0, le=36000.0)

    @field_validator("metrics", mode="before")
    @classmethod
    def _finite_metrics(cls, value: Any) -> dict[str, float]:
        if not isinstance(value, dict):
            raise ValueError("metrics must be an object mapping metric names to numbers")
        if len(value) > 100:
            raise ValueError("at most 100 metrics per suite")
        cleaned: dict[str, float] = {}
        for key, num in value.items():
            if not isinstance(key, str) or not key or len(key) > 128:
                raise ValueError("invalid metric name")
            if isinstance(num, bool) or not isinstance(num, (int, float)) or not math.isfinite(num):
                raise ValueError(f"metric {key!r} must be a finite number")
            cleaned[key] = float(num)
        return cleaned

    @field_validator("failures", "notes")
    @classmethod
    def _bounded_messages(cls, items: list[str]) -> list[str]:
        return [str(item)[:500] for item in items]

    @field_validator("seconds")
    @classmethod
    def _finite_seconds(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("seconds must be finite")
        return value


class CiGateSuiteReadView(BaseModel):
    """Permissive read DTO for historical JSONB rows so new suite fields never break reads."""

    model_config = ConfigDict(extra="ignore")

    name: str
    status: str
    metrics: dict[str, float] = Field(default_factory=dict)
    failures: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    seconds: float = 0.0


class CiGateIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    git_sha: str = Field(pattern=r"^[0-9a-fA-F]{7,64}$")
    branch: str = Field(pattern=r"^[A-Za-z0-9._/\-]{1,128}$")
    github_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,32}$")
    # Optional caller status; ignored in favor of server-derived verdict from suite outcomes.
    status: Literal["pass", "fail"] | None = None
    suites: list[CiGateSuiteResult] = Field(min_length=1, max_length=20)


class CiGateRunView(BaseModel):
    id: int
    git_sha: str
    branch: str
    status: str
    suites: list[CiGateSuiteReadView]
    github_run_id: str | None = None
    created_at: datetime


class CiGateListResponse(BaseModel):
    latest: CiGateRunView | None = None
    runs: list[CiGateRunView] = Field(default_factory=list)
    suite_names: list[str] = Field(default_factory=list)
    truncated: bool = False


def _ci_run_view(run: CiGateRun) -> CiGateRunView:
    return CiGateRunView(
        id=run.id,
        git_sha=run.git_sha,
        branch=run.branch,
        status=run.status,
        suites=[CiGateSuiteReadView.model_validate(s) for s in run.suites],
        github_run_id=run.github_run_id,
        created_at=run.created_at,
    )


def _verify_ci_token(authorization: str | None, settings: Settings) -> None:
    secret = settings.ci_gate_ingest_token
    expected = secret.get_secret_value().strip() if secret is not None else ""
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="CI gate ingestion is disabled (CI_GATE_INGEST_TOKEN is not configured).",
        )
    if not authorization:
        raise HTTPException(
            status_code=401,
            detail="A Bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scheme, _, presented = authorization.partition(" ")
    if scheme.lower() != "bearer" or not presented or " " in presented:
        raise HTTPException(
            status_code=401,
            detail="A Bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=401,
            detail="Invalid CI gate ingest token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@router.post("/ci-gate", response_model=CiGateRunView, status_code=201)
async def ingest_ci_gate_run(
    body: CiGateIngestRequest,
    response: Response,
    settings: Cfg,
    authorization: Annotated[str | None, Header()] = None,
) -> CiGateRunView:
    """Ingest a CI quality gate report authenticated solely by ``CI_GATE_INGEST_TOKEN``."""
    response.headers["Cache-Control"] = "no-store"
    _verify_ci_token(authorization, settings)
    # Never trust a client-supplied "pass" if any suite failed.
    derived_status = "fail" if any(suite.status == "fail" for suite in body.suites) else "pass"
    suite_dicts = [suite.model_dump() for suite in body.suites]

    def _save() -> tuple[CiGateRun, bool]:
        with postgres_ci_gate_store(settings) as store:
            return store.record_run(
                git_sha=body.git_sha.lower(),
                branch=body.branch,
                status=derived_status,
                suites=suite_dicts,
                github_run_id=body.github_run_id,
            )

    try:
        saved, created = await anyio.to_thread.run_sync(_save)
    except Exception as exc:
        logger.exception("platform drift: failed to save CI gate run (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="CI gate run could not be saved right now."
        ) from None
    if not created:
        response.status_code = 200
    record_audit_event(
        logger,
        "ci_gate_run_ingested",
        git_sha=saved.git_sha,
        branch=saved.branch,
        status=saved.status,
        created=created,
        suites=len(saved.suites),
    )
    return _ci_run_view(saved)


@router.get("/ci-gate", response_model=CiGateListResponse)
async def list_ci_gate_runs(
    _: DriftReader,
    settings: Cfg,
    branch: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9._/\-]{1,128}$")] = None,
    status: Annotated[Literal["pass", "fail"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> CiGateListResponse:
    """List persisted CI quality gate runs for the platform supervisor console only."""
    fetch_limit = min(limit + 1, 200)

    def _load() -> tuple[list[CiGateRunView], bool]:
        with postgres_ci_gate_store(settings) as store:
            loaded = store.list_runs(branch=branch, status=status, limit=fetch_limit)
            truncated = len(loaded) > limit
            visible = loaded[:limit]
            return [_ci_run_view(run) for run in visible], truncated

    try:
        views, truncated = await anyio.to_thread.run_sync(_load)
    except Exception as exc:
        logger.exception("platform drift: failed to load CI gate runs (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="CI gate history could not be loaded right now."
        ) from None

    suite_names = sorted({suite.name for view in views for suite in view.suites})
    return CiGateListResponse(
        latest=views[0] if views else None,
        runs=views,
        suite_names=suite_names,
        truncated=truncated,
    )
