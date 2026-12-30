"""Background jobs: create, watch, cancel and (for operators) replay.

The API never talks to the message broker. Creating a job writes it, its file and its dispatch message to
PostgreSQL in one transaction; a separate relay process delivers the message. So these routes work, and
accept jobs, while RabbitMQ is down, and what they report is always the database's truth.

Visibility follows ``JOB_READ``: a member sees the jobs they created, an administrator every job of their
organization, nobody another organization's. A job that is not visible is reported as not found.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ai_engineer_lab.api.authz_deps import current_user, require
from ai_engineer_lab.api.authz_resources import job_resource
from ai_engineer_lab.api.dependencies import (
    job_repository_dependency,
    jobs_enabled_dependency,
    settings_dependency,
)
from ai_engineer_lab.api.job_support import db_call
from ai_engineer_lab.authz import (
    Action,
    AuthenticatedUser,
    AuthzContext,
    Resource,
    ResourceType,
    authorize,
    filter_authorized,
)
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.admission import AdmissionRefused, admit
from ai_engineer_lab.jobs.errors import BlobExpired
from ai_engineer_lab.jobs.repository import Job, JobRepository
from ai_engineer_lab.jobs.specs import InvalidParams, creatable_specs
from ai_engineer_lab.jobs.states import JobState

router = APIRouter(prefix="/jobs", tags=["jobs"])

_ENABLED = Depends(jobs_enabled_dependency)
_NO_CACHE = "private, no-cache"
_KEY = re.compile(r"[\x21-\x7e]{1,200}")  # printable ASCII, no spaces

Repository = Annotated[JobRepository, Depends(job_repository_dependency)]
Caller = Annotated[AuthenticatedUser, Depends(current_user)]


class JobCreateRequest(BaseModel):
    type: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="The kind of job, e.g. ai_engineer_lab.evaluation.judge.",
    )
    params: dict[str, Any] = Field(default_factory=dict)


class JobResponse(BaseModel):
    job_id: str
    type: str
    title: str | None = Field(
        default=None, description="What the job is about, e.g. the file name."
    )
    state: str
    attempt: int
    max_attempts: int
    progress: dict[str, Any]
    result: dict[str, Any] | None
    error: dict[str, Any] | None
    cancel_requested: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    next_run_at: datetime | None
    version: int


class JobEventResponse(BaseModel):
    seq: int
    ts: datetime
    event: str
    from_state: str | None
    to_state: str | None
    attempt: int | None


def _view(job: Job) -> JobResponse:
    return JobResponse.model_validate(job.public())


def _context(request: Request) -> AuthzContext:
    return AuthzContext(request_id=getattr(request.state, "request_id", None))


def _job_resource(job: Job) -> Resource:
    return Resource(ResourceType.JOB, job.job_id, job.tenant_id, job.created_by)


# ── create ───────────────────────────────────────────────────────────────────


@router.post(
    "",
    response_model=JobResponse,
    status_code=202,
    dependencies=[Depends(require(Action.JOB_CREATE)), _ENABLED],
    responses={200: {"description": "An identical job is already in flight; it is returned."}},
)
async def create_job(
    body: JobCreateRequest,
    request: Request,
    response: Response,
    user: Caller,
    repository: Repository,
    settings: Annotated[Settings, Depends(settings_dependency)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JobResponse:
    """Queue a job. Send an ``Idempotency-Key`` to make retries of this request safe: while the first job is
    unfinished, the same key returns that job instead of starting another."""
    spec = creatable_specs(settings).get(body.type)
    if spec is None:
        raise HTTPException(422, f"Unknown job type {body.type!r}.")
    # Being allowed to create jobs is not enough: the type has its own permission (an evaluation needs EVAL_RUN).
    await authorize(user, spec.action, None, _context(request))
    if idempotency_key is not None and not _KEY.fullmatch(idempotency_key):
        raise HTTPException(
            422, "Idempotency-Key must be 1-200 printable characters without spaces."
        )
    try:
        params = spec.validate(body.params)
    except InvalidParams as exc:
        raise HTTPException(422, str(exc)) from exc
    if spec.conflict is not None:
        clash = await db_call(spec.conflict, repository, user.tenant_id, params)
        if clash:
            raise HTTPException(409, clash)
    try:
        await db_call(admit, repository, settings, tenant_id=user.tenant_id)
    except AdmissionRefused as exc:
        raise HTTPException(
            429, exc.message, headers={"Retry-After": str(exc.retry_after)}
        ) from exc

    created = await db_call(
        repository.create_job,
        tenant_id=user.tenant_id,
        job_type=spec.job_type,
        lane=spec.lane.value,
        created_by=user.user_id,
        payload=params,
        idempotency_key=idempotency_key,
        max_attempts=settings.jobs_max_attempts,
        correlation_id=getattr(request.state, "request_id", None),
        deadline_seconds=spec.deadline_seconds,
    )
    response.headers["Location"] = f"/jobs/{created.job.job_id}"
    if not created.created:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return _view(created.job)


# ── list ─────────────────────────────────────────────────────────────────────


@router.get(
    "",
    response_model=list[JobResponse],
    dependencies=[Depends(require(Action.JOB_LIST)), _ENABLED],
    responses={304: {"description": "Nothing changed since the ETag the client sent."}},
)
async def list_jobs(
    request: Request,
    response: Response,
    user: Caller,
    repository: Repository,
    active: Annotated[bool, Query(description="Only jobs that have not finished.")] = False,
    state: Annotated[list[str] | None, Query(description="Only jobs in these states.")] = None,
    type: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Any:
    """The caller's jobs, newest first. ``active=true`` is cheap to poll: send the ``ETag`` back as
    ``If-None-Match`` and an unchanged list costs one small query and a 304."""
    states = _parse_states(state)
    etag = None
    if active and not states and type is None:
        version = await db_call(
            repository.collection_version, tenant_id=user.tenant_id, created_by=None
        )
        # The visible set depends on who asks, so the tag does too.
        etag = (
            'W/"'
            + hashlib.sha256(f"{user.user_id}:{user.role}:{version}".encode()).hexdigest()[:24]
            + '"'
        )
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": _NO_CACHE})
    jobs = await db_call(
        repository.list_jobs,
        tenant_id=user.tenant_id,
        active_only=active,
        states=states,
        job_type=type,
        limit=200,  # read wide, then keep what the caller may see: a member's own jobs are a subset
    )
    visible = await filter_authorized(
        user, Action.JOB_READ, [_job_resource(job) for job in jobs], _context(request)
    )
    allowed = {resource.id for resource in visible}
    shown = [job for job in jobs if job.job_id in allowed][:limit]
    response.headers["Cache-Control"] = _NO_CACHE
    if etag:
        response.headers["ETag"] = etag
    return [_view(job) for job in shown]


def _parse_states(raw: list[str] | None) -> list[str] | None:
    if not raw:
        return None
    parsed: list[str] = []
    for value in raw:
        try:
            parsed.append(JobState(value.upper()).value)
        except ValueError:
            raise HTTPException(
                422, f"Unknown state {value!r}. Use one of: {', '.join(s.value for s in JobState)}."
            ) from None
    return parsed


# ── one job ──────────────────────────────────────────────────────────────────


@router.get(
    "/{job_id}",
    response_model=JobResponse,
    dependencies=[_ENABLED, Depends(require(Action.JOB_READ, resource=job_resource))],
)
async def get_job(job_id: str, user: Caller, repository: Repository) -> JobResponse:
    job = await db_call(repository.get_job, job_id, tenant_id=user.tenant_id)
    if job is None:  # deleted between the permission check and here
        raise HTTPException(404, "Not found.")
    return _view(job)


@router.get(
    "/{job_id}/events",
    response_model=list[JobEventResponse],
    dependencies=[_ENABLED, Depends(require(Action.JOB_READ, resource=job_resource))],
)
async def job_events(
    job_id: str,
    repository: Repository,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[JobEventResponse]:
    """What happened to the job, in order. Internal detail (worker names, error text) is not included."""
    events = await db_call(repository.events, job_id, after_seq=after, limit=limit)
    return [
        JobEventResponse(
            seq=e["seq"],
            ts=e["ts"],
            event=e["event_type"],
            from_state=e["from_state"],
            to_state=e["to_state"],
            attempt=e["attempt"],
        )
        for e in events
    ]


@router.post(
    "/{job_id}/cancel",
    response_model=JobResponse,
    dependencies=[_ENABLED, Depends(require(Action.JOB_CANCEL, resource=job_resource))],
)
async def cancel_job(job_id: str, user: Caller, repository: Repository) -> JobResponse:
    """Stop a job. One that has not started is cancelled at once; a running one stops at its next checkpoint
    (``cancel_requested`` is true until then). A job that already finished is returned unchanged."""
    job = await db_call(
        repository.request_cancel, job_id, tenant_id=user.tenant_id, actor=user.user_id
    )
    if job is None:
        raise HTTPException(404, "Not found.")
    return _view(job)


@router.post(
    "/{job_id}/replay",
    response_model=JobResponse,
    status_code=202,
    dependencies=[_ENABLED, Depends(require(Action.JOB_REPLAY, resource=job_resource))],
    responses={
        409: {"description": "The job is not failed, or its uploaded file is no longer kept."}
    },
)
async def replay_job(job_id: str, user: Caller, repository: Repository) -> JobResponse:
    """Run a failed job again with a fresh retry budget (administrators only)."""
    try:
        job = await db_call(repository.replay, job_id, tenant_id=user.tenant_id, actor=user.user_id)
    except BlobExpired as exc:
        raise HTTPException(
            409,
            "The uploaded file is no longer kept, so this job cannot be run again. Upload it again.",
        ) from exc
    if job is None:
        raise HTTPException(409, "Only a failed job can be run again.")
    return _view(job)
