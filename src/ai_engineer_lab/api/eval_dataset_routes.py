"""Self-service tenant evaluation dataset and policy routes (``/eval/datasets/*``).

MLflow remains an internal service with no application-level auth. Every route here
derives the MLflow workspace exclusively from the verified organization ID and
requires ``Action.EVAL_DATASET_SYNC`` (organization administrators).
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import (
    eval_policy_store_dependency,
    settings_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.limits_enforcement import model_settings_dependency
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.clients.llm import resolve_llm_model
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.datasets.tenant_datasets import (
    DATASET_NAME_PATTERN,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ROWS,
    MAX_TEXT_CHARS,
    DatasetError,
    add_or_update_record,
    create_tenant_dataset,
    delete_record,
    ensure_eval_onboarding,
    get_tenant_dataset,
    import_cases,
    import_starter_draft_questions,
    list_tenant_datasets,
)
from ai_engineer_lab.persistence.eval_policy_store import (
    SCHEDULES,
    EvalPolicyStore,
    TenantEvalPolicy,
)
from ai_engineer_lab.prompts.admin import NAME_PATTERN

router = APIRouter(prefix="/eval/datasets", tags=["eval-datasets"])

DatasetName = Annotated[str, Path(pattern=DATASET_NAME_PATTERN)]
PromptName = Annotated[str, Path(pattern=NAME_PATTERN)]
AdminUser = Annotated[AuthenticatedUser, Depends(require(Action.EVAL_DATASET_SYNC))]
PolicyStore = Annotated[EvalPolicyStore, Depends(eval_policy_store_dependency)]
TenantId = Annotated[str, Depends(tenant_id_dependency)]
Cfg = Annotated[Settings, Depends(settings_dependency)]
ModelCfg = Annotated[Settings, Depends(model_settings_dependency)]


def _refuse(exc: DatasetError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


# ── response/request models ──────────────────────────────────────────────────


class DatasetSummaryResponse(BaseModel):
    dataset_id: str
    name: str
    prompt_name: str | None = None
    purpose: str | None = None
    total_records: int
    reviewed_records: int
    pending_review: int
    tags: dict[str, str] = Field(default_factory=dict)


class DatasetRecordResponse(BaseModel):
    record_id: str
    question: str
    expected_answer: str
    needs_review: bool
    variables: dict[str, str] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict)
    production_response: str | None = None
    judge_score: float | None = None
    judge_rationale: str | None = None
    source_id: str | None = None
    trace_id: str | None = None


class DatasetDetailResponse(BaseModel):
    dataset: DatasetSummaryResponse
    records: list[DatasetRecordResponse]


class CreateDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=DATASET_NAME_PATTERN)
    prompt_name: str | None = Field(default=None, pattern=NAME_PATTERN)
    purpose: str = Field(default="prompt_evaluation", max_length=64)


class RecordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    expected_answer: str = Field(default="", max_length=MAX_TEXT_CHARS)
    needs_review: bool = False
    variables: dict[str, str] = Field(default_factory=dict)
    source_id: str | None = Field(default=None, max_length=128)

    @field_validator("variables")
    @classmethod
    def _bounded_variables(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 50:
            raise ValueError("at most 50 variables per record")
        for key, item in value.items():
            if not key or len(key) > 64:
                raise ValueError("variable names must be between 1 and 64 characters")
            if len(item) > MAX_TEXT_CHARS:
                raise ValueError(f"variable {key!r} exceeds {MAX_TEXT_CHARS} characters")
        return value


class ImportDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["csv", "jsonl"]
    content: str = Field(min_length=1, max_length=MAX_IMPORT_BYTES)
    default_needs_review: bool = False


class ImportDatasetResponse(BaseModel):
    dataset: DatasetSummaryResponse
    imported_count: int


class ImportStarterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_version: str = Field(default="v3", pattern=r"^[A-Za-z0-9_-]{1,32}$")


class EvalPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_name: str = Field(pattern=DATASET_NAME_PATTERN)
    gate_enabled: bool = True
    evaluation_schedule: Literal["off", "daily", "weekly"] = "off"
    model: str | None = Field(default=None, max_length=128)


class EvalPolicyResponse(BaseModel):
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
    updated_by: str = ""
    updated_at: datetime


class EvalDatasetOptionsResponse(BaseModel):
    schedules: list[str]
    models: list[str]
    default_model: str
    max_import_bytes: int
    max_import_rows: int
    starter_versions: list[str]
    judge_configured: bool


class OnboardingResponse(BaseModel):
    workspace: str
    review_queue_name: str | None
    review_queue_id: str | None


def _policy_response(policy: TenantEvalPolicy) -> EvalPolicyResponse:
    return EvalPolicyResponse(
        **{
            name: getattr(policy, name)
            for name in EvalPolicyResponse.model_fields
            if hasattr(policy, name)
        }
    )


def _starter_versions(settings: Settings) -> list[str]:
    folder = settings.data_dir / "eval_sets"
    if not folder.exists():
        return []
    found = []
    for path in sorted(folder.glob("qa_dataset_*.jsonl")):
        suffix = path.stem.removeprefix("qa_dataset_")
        if suffix:
            found.append(suffix)
    return found


# Static routes are declared before /{dataset_name} so FastAPI never treats them as dataset names.


@router.get("/options", response_model=EvalDatasetOptionsResponse)
def eval_dataset_options(_: AdminUser, settings: Cfg) -> EvalDatasetOptionsResponse:
    return EvalDatasetOptionsResponse(
        schedules=list(SCHEDULES),
        models=list(settings.llm_endpoints),
        default_model=settings.llm_model,
        max_import_bytes=MAX_IMPORT_BYTES,
        max_import_rows=MAX_IMPORT_ROWS,
        starter_versions=_starter_versions(settings),
        judge_configured=bool(settings.prompt_drift_judge_model.strip()),
    )


@router.post("/onboarding", response_model=OnboardingResponse)
def eval_dataset_onboarding(_: AdminUser, tenant_id: TenantId, settings: Cfg) -> OnboardingResponse:
    """Idempotently provision the tenant's MLflow workspace and production failure review queue."""
    result = ensure_eval_onboarding(settings, tenant_id)
    return OnboardingResponse(**result)


@router.get("/policies", response_model=list[EvalPolicyResponse])
def list_eval_policies(_: AdminUser, store: PolicyStore) -> list[EvalPolicyResponse]:
    return [_policy_response(p) for p in store.list_policies()]


@router.put("/policies/{prompt_name}", response_model=EvalPolicyResponse)
def upsert_eval_policy(
    prompt_name: PromptName,
    body: EvalPolicyRequest,
    user: AdminUser,
    tenant_id: TenantId,
    store: PolicyStore,
    settings: ModelCfg,
) -> EvalPolicyResponse:
    try:
        summary, _ = get_tenant_dataset(settings, tenant_id, body.dataset_name)
    except DatasetError as exc:
        raise _refuse(exc) from None
    model: str | None = None
    if body.model is not None and body.model.strip():
        try:
            model = resolve_llm_model(body.model.strip(), settings)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
    policy = store.upsert(
        prompt_name=prompt_name,
        dataset_id=summary.dataset_id,
        dataset_name=summary.name,
        gate_enabled=body.gate_enabled,
        evaluation_schedule=body.evaluation_schedule,
        model=model,
        updated_by=user.email or user.user_id,
    )
    return _policy_response(policy)


@router.delete("/policies/{prompt_name}", status_code=204)
def delete_eval_policy(prompt_name: PromptName, _: AdminUser, store: PolicyStore) -> None:
    if not store.delete(prompt_name):
        raise HTTPException(status_code=404, detail="No evaluation policy found for that prompt.")


@router.get("", response_model=list[DatasetSummaryResponse])
def list_datasets(_: AdminUser, tenant_id: TenantId, settings: Cfg) -> list[DatasetSummaryResponse]:
    return [DatasetSummaryResponse(**asdict(item)) for item in list_tenant_datasets(settings, tenant_id)]


@router.post("", response_model=DatasetSummaryResponse, status_code=201)
def create_dataset_route(
    body: CreateDatasetRequest,
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> DatasetSummaryResponse:
    try:
        summary = create_tenant_dataset(
            settings,
            tenant_id,
            name=body.name,
            prompt_name=body.prompt_name,
            purpose=body.purpose,
        )
    except DatasetError as exc:
        raise _refuse(exc) from None
    return DatasetSummaryResponse(**asdict(summary))


@router.get("/{dataset_name}", response_model=DatasetDetailResponse)
def get_dataset_route(
    dataset_name: DatasetName,
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> DatasetDetailResponse:
    try:
        summary, records = get_tenant_dataset(settings, tenant_id, dataset_name)
    except DatasetError as exc:
        raise _refuse(exc) from None
    return DatasetDetailResponse(
        dataset=DatasetSummaryResponse(**asdict(summary)),
        records=[DatasetRecordResponse(**asdict(r)) for r in records],
    )


@router.post("/{dataset_name}/records", response_model=DatasetRecordResponse, status_code=201)
def add_record_route(
    dataset_name: DatasetName,
    body: RecordRequest,
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> DatasetRecordResponse:
    try:
        record = add_or_update_record(
            settings,
            tenant_id,
            dataset_name,
            question=body.question,
            expected_answer=body.expected_answer,
            needs_review=body.needs_review,
            variables=body.variables,
            source_id=body.source_id,
        )
    except DatasetError as exc:
        raise _refuse(exc) from None
    return DatasetRecordResponse(**asdict(record))


@router.put("/{dataset_name}/records/{record_id}", response_model=DatasetRecordResponse)
def update_record_route(
    dataset_name: DatasetName,
    record_id: Annotated[str, Path(min_length=1, max_length=128)],
    body: RecordRequest,
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> DatasetRecordResponse:
    try:
        record = add_or_update_record(
            settings,
            tenant_id,
            dataset_name,
            question=body.question,
            expected_answer=body.expected_answer,
            needs_review=body.needs_review,
            variables=body.variables,
            source_id=body.source_id,
            replacing_record_id=record_id,
        )
    except DatasetError as exc:
        raise _refuse(exc) from None
    return DatasetRecordResponse(**asdict(record))


@router.delete("/{dataset_name}/records/{record_id}", status_code=204)
def delete_record_route(
    dataset_name: DatasetName,
    record_id: Annotated[str, Path(min_length=1, max_length=128)],
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> None:
    try:
        delete_record(settings, tenant_id, dataset_name, record_id)
    except DatasetError as exc:
        raise _refuse(exc) from None


@router.post("/{dataset_name}/import", response_model=ImportDatasetResponse)
def import_records_route(
    dataset_name: DatasetName,
    body: ImportDatasetRequest,
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> ImportDatasetResponse:
    try:
        summary, count = import_cases(
            settings,
            tenant_id,
            dataset_name,
            fmt=body.format,
            content=body.content,
            default_needs_review=body.default_needs_review,
        )
    except DatasetError as exc:
        raise _refuse(exc) from None
    return ImportDatasetResponse(dataset=DatasetSummaryResponse(**asdict(summary)), imported_count=count)


@router.post("/{dataset_name}/import-starter", response_model=ImportDatasetResponse)
def import_starter_route(
    dataset_name: DatasetName,
    body: ImportStarterRequest,
    _: AdminUser,
    tenant_id: TenantId,
    settings: Cfg,
) -> ImportDatasetResponse:
    """Import starter questions ONLY (marked ``needs_review: true``) without copying platform ground-truth answers."""
    try:
        summary, count = import_starter_draft_questions(
            settings,
            tenant_id,
            dataset_name,
            dataset_version=body.dataset_version,
        )
    except DatasetError as exc:
        raise _refuse(exc) from None
    return ImportDatasetResponse(dataset=DatasetSummaryResponse(**asdict(summary)), imported_count=count)
